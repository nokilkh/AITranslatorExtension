"""Bounded in-memory jobs. Cancellation and result publication share one lock."""
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
import subprocess
import threading
import time
import uuid

if __package__:
    from .runtime_config import BridgeError, SECRET, normalize_error
    from .cli_runtime import remaining
else:
    from runtime_config import BridgeError, SECRET, normalize_error
    from cli_runtime import remaining


def identity(job_id, key):
    if (not isinstance(job_id, str) or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", job_id, re.I)
            or not key or not SECRET.fullmatch(key.encode())):
        raise BridgeError()
    return job_id.lower(), hashlib.sha256(key.encode()).digest()


def digest(payload):
    data = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).digest()


@dataclass(eq=False)
class Ticket:
    created: float
    deadline: float
    cancelled: bool = False
    execution_started: bool = False
    pending_cache: tuple | None = None
    origin: str | None = None

    def check(self):
        if self.cancelled:
            raise BridgeError("job_expired")
        remaining(self.deadline)


@dataclass
class Record:
    owner: bytes
    request: bytes | None
    ticket: Ticket
    meta: dict
    expires: float = 0
    data: dict = field(default_factory=dict)


@dataclass
class Flight:
    waiters: set = field(default_factory=set)
    done: threading.Event = field(default_factory=threading.Event)
    executing: bool = False
    cacheable: bool = False
    result: str | None = None
    error: tuple | None = None


class Registry:
    def __init__(self, config, execute):
        self.config = config
        self.execute = execute
        self.instance = str(uuid.uuid4())
        self.records = {}
        self.pending = OrderedDict()
        self.tombstones = {}
        self.cache = OrderedDict()
        self.flights = {}
        self.lock = threading.Condition(threading.RLock())
        self.threads = []
        self.closed = False

    def publish(self, ticket):
        # The last cancellation and the first successful publication are ordered
        # by the same lock. A shared answer enters the LRU at most once.
        with self.lock:
            ticket.check()
            if ticket.pending_cache:
                key, flight = ticket.pending_cache
                ticket.pending_cache = None
                if flight.cacheable:
                    flight.cacheable = False
                    self.cache[key] = flight.result
                    self.cache.move_to_end(key)
                    while len(self.cache) > self.config.cache_size:
                        self.cache.popitem(last=False)

    def _finish(self, record, state, data):
        now = time.monotonic()
        if record.meta["state"] not in ("queued", "running"):
            return
        if now >= record.ticket.deadline:
            state = "failed"
            data = {"error": dict(BridgeError("timeout").public(), http_status=504)}
        if state == "succeeded":
            self.publish(record.ticket)
        record.ticket.pending_cache = None
        self.pending.pop(record.meta["job_id"], None)
        ttl = self.config.job_result_ttl_sec
        end = int(time.time() * 1000)
        record.meta.update(state=state, completed_at=end, expires_at=end + ttl * 1000)
        record.meta.pop("poll_after_ms", None)
        record.expires = now + ttl
        record.data = data

    def _release(self, job_id, record, now):
        self.records.pop(job_id)
        record.data = {}
        self.tombstones[job_id] = (record.owner, max(record.ticket.deadline, now) + 60)

    def _expire(self):
        now = time.monotonic()
        for key, record in list(self.records.items()):
            if record.expires and now >= record.expires:
                self._release(key, record, now)
            elif not record.expires and now >= record.ticket.deadline:
                self._finish(record, "failed", {})
        for key, (_, end) in list(self.tombstones.items()):
            if now >= end:
                self.tombstones.pop(key)

    def _lookup(self, key, owner):
        self._expire()
        if key in self.tombstones:
            saved, _ = self.tombstones[key]
            raise BridgeError("job_expired" if hmac.compare_digest(owner, saved) else "job_not_found")
        record = self.records.get(key)
        if record and not hmac.compare_digest(record.owner, owner):
            raise BridgeError("job_not_found")
        return record

    def _create(self, key, owner, request, ticket):
        # Reserve a bounded, compact tombstone for each admitted request.
        limit = self.config.max_jobs
        if (self.closed or len(self.records) >= limit
                or len(self.records) + len(self.tombstones) >= limit * 64):
            raise BridgeError("overloaded")
        ticket.check()
        created_at = int((time.time() - (time.monotonic() - ticket.created)) * 1000)
        meta = dict(job_id=key, state="queued", instance_id=self.instance,
                    created_at=created_at, deadline_at=created_at + self.config.timeout_sec * 1000,
                    poll_after_ms=500)
        record = Record(owner, request, ticket, meta)
        self.records[key] = record
        if not self.threads:
            self._start(self._reap)
        return record

    def _start(self, target):
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        self.threads.append(thread)

    def submit(self, job_id, key, body, ticket):
        job_id, owner = identity(job_id, key)
        request = digest(body)
        with self.lock:
            record = self._lookup(job_id, owner)
            if record:
                if record.request is not None and record.request != request:
                    raise BridgeError("request_id_conflict")
                return dict(record.meta)
            record = self._create(job_id, owner, request, ticket)
            self.pending[job_id] = body
            if len(self.threads) <= min(self.config.max_jobs, self.config.max_concurrency * 2):
                self._start(self._worker)
            self.lock.notify_all()
            return dict(record.meta)

    def access(self, job_id, key, cancel):
        job_id, owner = identity(job_id, key)
        with self.lock:
            record = self._lookup(job_id, owner)
            if not cancel:
                if not record:
                    raise BridgeError("job_not_found")
                return 200, {**record.meta, **record.data}
            status = 200
            if not record:
                now = time.monotonic()
                record = self._create(job_id, owner, None, Ticket(now, now + self.config.timeout_sec))
                status = 202
            if record.meta["state"] in ("succeeded", "failed"):
                self._release(job_id, record, time.monotonic())
                return 204, None
            record.ticket.cancelled = True
            self._finish(record, "cancelled", {"cancelled": True,
                                               "execution_started": record.ticket.execution_started})
            self.lock.notify_all()
            return status, {**record.meta, **record.data}

    def _reap(self):
        with self.lock:
            while not self.closed:
                self._expire()
                self.lock.wait(timeout=1)

    def _worker(self):
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                key, body = self.pending.popitem(last=False)
                record = self.records[key]
                record.meta.update(state="running", started_at=int(time.time() * 1000), poll_after_ms=1000)
            try:
                record.ticket.check()
                result, _ = self.execute(body, record.ticket)
                with self.lock:
                    self._finish(record, "succeeded", result)
                del result
            except Exception as exc:
                error = normalize_error(exc)
                with self.lock:
                    self._finish(record, "failed", {"error": dict(error.public(), http_status=error.status)})
                del error
            finally:
                del body, record

    def close(self):
        with self.lock:
            self.closed = True
            for record in self.records.values():
                record.ticket.cancelled = True
            self.pending.clear()
            self.lock.notify_all()
        for thread in self.threads:
            thread.join(1)

    def translate(self, ticket, key, policy, run, valid, timings):
        """A cancelled leader can keep serving other waiters until its own deadline."""
        flight_key = (key, policy)
        while True:
            with self.lock:
                ticket.check()
                if policy == "default" and self.config.cache_size:
                    cached = self.cache.get(key)
                    ticket.check()
                    if cached is not None:
                        self.cache.move_to_end(key)
                        return cached, "HIT"
                flight = self.flights.get(flight_key)
                leader = flight is None or not self._live(flight)
                if leader:
                    flight = self.flights[flight_key] = Flight()
                flight.waiters.add(ticket)
                ticket.execution_started = flight.executing
            try:
                if leader:
                    self._lead(flight, flight_key, run, valid)
                else:
                    start = time.monotonic()
                    while not flight.done.wait(min(.05, remaining(ticket.deadline))):
                        ticket.check()
                    timings["queue"] += (time.monotonic() - start) * 1000
                ticket.check()
                if flight.error:
                    code, status = flight.error
                    if not leader and code == "timeout" and remaining(ticket.deadline) > 1:
                        continue
                    raise BridgeError(code, status)
                with self.lock:
                    ticket.check()
                    if flight.cacheable:
                        ticket.pending_cache = (key, flight)
                return flight.result, ("MISS" if leader else "HIT") if policy == "default" else "BYPASS"
            finally:
                with self.lock:
                    flight.waiters.discard(ticket)

    @staticmethod
    def _live(flight):
        now = time.monotonic()
        return [t for t in flight.waiters if not t.cancelled and t.deadline > now]

    def _lead(self, flight, flight_key, run, valid):
        key, policy = flight_key

        def check(start=False):
            with self.lock:
                live = self._live(flight)
                if not live:
                    raise BridgeError("timeout")
                if start:
                    flight.executing = True
                    for waiter in live:
                        waiter.execution_started = True

        try:
            text = run(check, lambda: check(True))
            cacheable = policy != "no-store" and self.config.cache_size and valid(text)
            with self.lock:
                check()
                flight.cacheable = bool(cacheable)
                flight.result = text
        except Exception as exc:
            error = BridgeError("timeout") if isinstance(exc, subprocess.TimeoutExpired) else normalize_error(exc)
            flight.error = (error.code, error.status)
        finally:
            with self.lock:
                if self.flights.get(flight_key) is flight:
                    self.flights.pop(flight_key)
                flight.done.set()
