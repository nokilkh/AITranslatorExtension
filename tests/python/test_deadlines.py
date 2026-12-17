import subprocess
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from unittest.mock import patch

from bridge.runtime_config import BridgeError
from support import Local, s, until


class Timing(Local):
    def test_M16_queue_vs_total_and_late_return(self):
        for total, expected in ((3, 504), (120, 503)):
            with patch("time.monotonic", return_value=0) as clock:
                def acquire(timeout):
                    clock.return_value += timeout
                    return False
                with patch.object(s.RUNTIME.slots, "acquire", side_effect=acquire), self.assertRaises(BridgeError) as err:
                    s.RUNTIME.execute("gpt", "fake-gpt", "m", "low", False, "abc", total)
                self.assertEqual(err.exception.status, expected)
        self.listen()
        with patch("time.monotonic", return_value=100) as clock:
            def late():
                clock.return_value = 220.02
                return "expired"
            self.answer = late
            self.assertEqual(self.request("POST", "/chat/completions", self.body)[0], 504)
            self.assertFalse(self.jobs.cache)

    def test_M03_cancel_immediately_after_acquire(self):
        cancel = threading.Event()
        def check():
            if cancel.is_set():
                raise BridgeError("job_expired")
        original = s.RUNTIME.slots.acquire
        def acquire(**kw):
            ok = original(**kw)
            cancel.set()
            return ok
        with patch.object(s.RUNTIME.slots, "acquire", side_effect=acquire), self.assertRaises(BridgeError):
            s.RUNTIME.execute("gpt", "fake-gpt", "m", "low", False, "x", time.monotonic()+2, check=check)
        self.assertFalse(self.calls)

    def test_M16_expired_hit_and_single_flight_takeover(self):
        self.listen()
        gate = threading.Event()
        def slow():
            if len(self.calls) == 1:
                gate.wait(1)
                raise subprocess.TimeoutExpired([], .02)
            return "fresh"
        self.answer = slow
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.request, "POST", "/chat/completions", self.body)
            until(lambda: self.calls)
            second = pool.submit(self.request, "POST", "/chat/completions", self.body)
            until(lambda: len(next(iter(self.jobs.flights.values())).waiters) == 2)
            gate.set()
            self.assertEqual(first.result()[0], 504)
            self.assertEqual(second.result()[0], 200)
        self.assertEqual(len(self.calls), 2)
        with patch("time.monotonic", return_value=200) as clock:
            def lookup(*args, **kw):
                clock.return_value += 121
                return "cached"
            with patch.object(self.jobs.cache, "get", side_effect=lookup):
                self.assertEqual(self.request("POST", "/chat/completions", self.body)[0], 504)

    def test_M17_probe_and_translation_shared_limit(self):
        gate = threading.Event()
        lock = threading.Lock()
        peak = active = probes = max_probes = 0
        def runner(args, **kw):
            nonlocal active, peak, probes, max_probes
            with lock:
                active += 1
                probes += args[1] == "models"
                peak = max(peak, active)
                max_probes = max(max_probes, probes)
            gate.wait(1)
            with lock:
                active -= 1
                probes -= args[1] == "models"
            return self.fake(args, **kw)
        self.runner.side_effect = runner
        deadline = time.monotonic() + 4
        with ThreadPoolExecutor(10) as pool:
            futures = [pool.submit(s.RUNTIME.probe, "fake-grok", "models", deadline) for _ in range(4)]
            futures += [pool.submit(s.RUNTIME.execute, "gpt", "fake-gpt", "m", "low", False, "test", deadline)
                        for _ in range(6)]
            until(lambda: active >= 6)
            gate.set()
            for future in futures:
                self.assertTrue(future.result())
        self.assertEqual((peak, max_probes), (6, 2))
