import secrets
import threading
import time
import uuid
from unittest.mock import patch

from support import Local, s, until


class Jobs(Local):
    def setUp(self):
        super().setUp()
        self.listen()
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)
        self.new()

    def new(self):
        self.body["request_id"] = str(uuid.uuid4())
        self.url = "/v1/jobs/" + self.body["request_id"]
        return self.url

    def post(self, **overrides):
        return self.request("POST", "/v1/jobs", dict(self.body, **overrides), self.headers)[:2]

    def get(self, path=None, method="GET"):
        return self.request(method, path or self.url, headers=self.headers)[:2]

    def finish(self, path=None):
        def terminal():
            status, data = self.get(path)
            self.assertEqual(status, 200)
            if data["state"] not in ("queued", "running"):
                return data
        return until(terminal)

    def slow(self):
        self.gate.wait(2)
        return "done"

    def test_M05_idempotency_conflict_and_owner(self):
        self.answer = self.slow
        status, job = self.post()
        self.assertEqual((status, job["state"]), (202, "queued"))
        self.assertEqual(job["job_id"], self.body["request_id"])
        self.assertEqual(job["deadline_at"]-job["created_at"], 120000)
        until(lambda: self.calls)
        self.assertEqual(self.post()[0], 202)
        self.assertEqual(self.post(fast=True)[0], 409)
        bad = {"X-Job-Key": secrets.token_urlsafe(32)}
        for method in ("GET", "DELETE", "POST"):
            self.assertEqual(self.request(method, "/v1/jobs" if method == "POST" else self.url,
                                          self.body if method == "POST" else None, bad)[0], 404)
        self.gate.set()
        result = self.finish()
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["result"]["choices"][0]["message"]["content"], "done")
        self.assertEqual(set(result["timings_ms"]), {"cli", "route", "queue", "total"})
        self.assertEqual(self.post()[1]["state"], "succeeded")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.get(method="DELETE")[0], 204)
        self.assertEqual(self.get()[0], 410)
        self.assertEqual(self.post()[0], 410)

    def test_M05_validation_and_async_failure(self):
        for values in ({"request_id": "invalid"}, {"stream": True}, {"segment_count": 0},
                       {"input_format": "tagged_v1"}, {"cache_policy": "other"}):
            self.assertEqual(self.post(**values)[0], 400)
        self.assertEqual(self.request("POST", "/v1/jobs", self.body)[0], 400)
        self.assertEqual(self.post(model="no-such-model")[0], 202)
        result = self.finish()
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["error"]["http_status"], 400)
        self.assertEqual(result["error"]["code"], "invalid_model")
        self.assertNotIn("no-such-model", str(result))

    def test_M03_pre_cancel_and_repeated_cancel(self):
        self.assertEqual(self.get(method="DELETE")[0], 202)
        self.assertEqual(self.get(method="DELETE")[0], 200)
        self.assertEqual(self.post()[1]["state"], "cancelled")
        self.assertFalse(self.calls)

    def test_M03_queued_and_running_cancel(self):
        self.configure(BRIDGE_MAX_CONCURRENCY="1")
        self.answer = self.slow
        self.post()
        first = self.url
        until(lambda: self.calls)
        for i in range(5):
            self.new()
            self.post(messages=[{"role": "user", "content": str(i)}])
        self.assertEqual(self.get()[1]["state"], "queued")
        for url in list(self.jobs.records):
            target = "/v1/jobs/" + url
            if target != first:
                self.assertFalse(self.get(target, "DELETE")[1]["execution_started"])
        self.assertTrue(self.get(first, "DELETE")[1]["execution_started"])
        self.gate.set()
        until(lambda: not self.jobs.flights)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.get(first)[1]["state"], "cancelled")
        self.assertFalse(self.jobs.cache)

    def test_M03_shared_single_flight_partial_cancel(self):
        self.answer = self.slow
        paths = []
        for _ in range(5):
            paths.append(self.new())
            self.post()
        until(lambda: self.jobs.flights and len(next(iter(self.jobs.flights.values())).waiters) == 5)
        self.assertEqual(self.get(paths[0], "DELETE")[1]["state"], "cancelled")
        self.gate.set()
        for url in paths[1:]:
            self.assertEqual(self.finish(url)["state"], "succeeded")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.jobs.cache), 1)

    def test_M03_all_cancel_after_output_before_publish(self):
        entered = threading.Event()
        def validate(*args):
            entered.set()
            self.gate.wait(2)
            return True
        with patch.object(s, "validate_tagged_output", side_effect=validate):
            first = self.url
            for _ in range(2):
                self.post(input_format="tagged_v1", segment_count=1)
                second = self.url
                self.new()
            self.assertTrue(entered.wait(2))
            for path in (first, second):
                self.get(path, "DELETE")
            self.gate.set()
            until(lambda: not self.jobs.flights)
            self.assertFalse(self.jobs.cache)

    def test_M05_capacity_expiry_and_long_poll_simulation(self):
        self.configure(BRIDGE_MAX_JOBS="1")
        self.answer = self.slow
        first = self.url
        now = time.monotonic()
        with patch("time.monotonic", return_value=now) as clock:
            self.assertEqual(self.post()[0], 202)
            self.new()
            self.assertEqual(self.post()[0], 503)
            for seconds in (10, 30, 60, 90):
                clock.return_value = now + seconds
                self.assertIn(self.get(first)[1]["state"], ("queued", "running"))
            self.gate.set()
            for _ in range(100):
                if self.get(first)[1]["state"] == "succeeded":
                    break
                time.sleep(.01)
            self.assertEqual(self.get(first)[1]["state"], "succeeded")
            clock.return_value = now + 151
            self.assertEqual(self.get(first)[0], 410)
            self.assertEqual(self.post()[0], 202)

    def test_M01_M11_malformed_output_not_cached(self):
        for count in range(5, 9):
            self.answer = "broken"
            for _ in range(2):
                self.new()
                self.post(input_format="tagged_v1", segment_count=count)
                self.assertEqual(self.finish()["result"]["choices"][0]["message"]["content"], "broken")
        self.assertEqual(len(self.calls), 8)
        self.assertFalse(self.jobs.cache)
        for text in ("<<<0>>>A<<</0>>>more<<</0>>>", "<<<0>>incomplete<</0>>",
                     "<<<0>>>A<<</1>>>", "<<<00>>>A<<</00>>>", "<<<0>>>A<<<</0>>>", "<<<0>>> <<</0>>>",
                     "<<<0>>>A<<</0>>>" * 2, "<<<0>>>A<<<1>>>B<<</1>>><<</0>>>"):
            self.assertFalse(s.validate_tagged_output(text, 1))
        self.assertTrue(s.validate_tagged_output("<<<1>>>B<<</1>>>\n<<<0>>>A<<</0>>>", 2))

    def test_M01_M21_cache_policies(self):
        for policy, answer, expected, cache in (
                ("default", "one", "one", "MISS"), ("no-store", "two", "two", "BYPASS"),
                ("default", "three", "one", "HIT"), ("refresh", "four", "four", "BYPASS"),
                ("default", "five", "four", "HIT")):
            self.answer = answer
            self.new()
            self.post(cache_policy=policy)
            data = self.finish()
            self.assertEqual(data["cache"], cache)
            self.assertEqual(data["result"]["choices"][0]["message"]["content"], expected)

    def test_M03_cancel_before_worker_publication_suppresses_cache(self):
        original = self.jobs.execute
        returned = threading.Event()

        def delayed(*args):
            result = original(*args)
            returned.set()
            self.gate.wait(2)
            return result

        self.jobs.execute = delayed
        self.post()
        self.assertTrue(returned.wait(1))
        self.assertEqual(self.get(method="DELETE")[1]["state"], "cancelled")
        self.gate.set()
        self.jobs.close()
        self.assertFalse(self.jobs.cache)

    def test_M03_M05_tombstone_ownership_and_overload(self):
        self.configure(BRIDGE_MAX_JOBS="1")
        self.assertEqual(self.get(method="DELETE")[0], 202)
        self.assertEqual(self.request("POST", "/v1/jobs", self.body,
                                      {"X-Job-Key": secrets.token_urlsafe(32)})[0], 404)
        self.new()
        self.assertEqual(self.get(method="DELETE")[0], 503)
        self.assertFalse(self.calls)

    def test_M05_M16_late_active_job_cannot_succeed(self):
        self.answer = self.slow
        self.post()
        until(lambda: self.calls)
        with patch("time.monotonic", return_value=time.monotonic() + 121):
            status, data = self.get()
            self.assertEqual((status, data["state"], data["error"]["http_status"]), (200, "failed", 504))
            self.gate.set()
            for _ in range(200):
                if not self.jobs.flights:
                    break
                time.sleep(.002)
            self.assertEqual(self.get()[1]["state"], "failed")
            self.assertFalse(self.jobs.cache)
