"""One optional finite lane, owned/ticked/closed by the existing Web host."""
import json
from threading import RLock
import time

from src.benchmarks import fetch_snapshot, parse_payload
from src.cache.benchmark import BenchmarkCache
from src.application.projection import benchmark_view
from src.reports import ReportRequest
from .jobs import ReportJobs


def run_benchmark(sender, request):
    try:
        result = dict(error=None, source=dict(status='acquired'), benchmark=fetch_snapshot())
        sender.send(('result', json.dumps(result, allow_nan=False).encode('ascii')))
    except Exception:
        sender.send(('error', 'benchmark_unavailable'))
    finally:
        sender.close()


class BenchmarkLane:
    def __init__(self, root, *, jobs=None, clock=time.monotonic, wall_clock=time.time, notify=None):
        self.jobs = jobs or ReportJobs(target=run_benchmark)
        self.cache = BenchmarkCache(root)
        self.clock, self.wall_clock = clock, wall_clock
        self.notify = notify
        self.lock = RLock()
        self.snapshot = None
        self.job = None
        self.requested = False
        self.forced = False
        self.next_due = 0
        self.started = 0
        self.failures = 0
        self.error = None
        for value, legacy in self.cache.candidates():
            try:
                self.snapshot = self._parse(value, legacy=legacy)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            break
        self._publish()

    def _publish(self):
        # Parsed snapshots are immutable. Swap only after the file commit (or
        # when control state changes), and never make readers join writer work.
        prior = getattr(self, 'published', None)
        self.published = self.snapshot, self.error is not None, self.forced or self.job is not None
        if self.notify and self.published != prior:
            self.notify(('models',), ('benchmark',))

    def _parse(self, value, *, legacy=False):
        if value['fetched_at_ms'] > int(self.wall_clock() * 1000):
            raise ValueError('benchmark_cache_identity')
        return parse_payload(value, legacy=legacy)

    def view(self, references=(), *, timezone_id='UTC'):
        self.requested = True
        snapshot, unavailable, refreshing = self.published
        value = benchmark_view(snapshot, references, now_ms=int(self.wall_clock() * 1000), timezone_id=timezone_id)
        return dict(**value, unavailable=unavailable, refreshing=refreshing)

    def refresh(self):
        """Coalesce manual demand, bypassing only automatic freshness/backoff."""
        with self.lock:
            self.requested = True
            if self.job is None:
                self.forced = True
            self._publish()

    def tick(self):
        with self.lock:
            now = self.clock()
            self.jobs.tick()  # Reap terminal children even during the 24-hour quiet period.
            if self.job:
                state = self.jobs.snapshot(self.job)
                if state and state['status'] in {'queued', 'running'} and now - self.started < 25:
                    return
                try:
                    if not state or state['status'] != 'complete':
                        raise ValueError('benchmark_unavailable')
                    value = state['result']['benchmark']
                    snapshot = self._parse(value)
                    if self.snapshot and snapshot.edition.version < self.snapshot.edition.version:
                        raise ValueError('benchmark_edition_rollback')
                    self.cache.put(value)
                    self.snapshot = snapshot
                    self.failures, self.error = 0, None
                    self.next_due = now + 86400
                except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
                    self.failures = min(6, self.failures + 1)
                    self.error = 'benchmark_unavailable'
                    self.next_due = now + min(21600, 300 * 2 ** self.failures)
                finally:
                    self.jobs.cancel(self.job)
                    self.job = None
            fresh = self.snapshot and 0 <= int(self.wall_clock() * 1000) - self.snapshot.fetched_at_ms < 86400000
            if self.forced or self.requested and not fresh and now >= self.next_due:
                self.job = self.jobs.submit(ReportRequest())
                self.forced = False
                self.started = now
                self.jobs.tick()
            self._publish()

    def close(self):
        self.jobs.close()
