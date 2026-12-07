"""Coalesced Web Watch learning over already acquired quota and request evidence."""
from dataclasses import asdict, dataclass, field
import logging
import sqlite3

from src.analysis.model_quota_comparison import Interval, estimate
from src.analysis.model_quota_usage import MAX_INTERVAL_MS, SETTLE_MS, ModelUsage, route_counts
from src.analysis.period_ccost import account_usage_routes
from src.application.projection import identity
from src.cache.web_archive import ArchiveFact


LOG = logging.getLogger(__name__)
DOMAIN = "model-quota-learning/1"
PARTITION = "subscription-model-comparison"
MAX_ACCOUNTS = 16
MAX_INTERVALS = 96
MIN_INTERVAL_MS = 90_000
RESET_TOLERANCE_MS = 2_000


def account_comparison_key(account):
    return identity(account.key)


def _shared_meter(account, quota):
    return (account.capacity_kind == "usage_limit" and quota.shared_usage_percent
            and quota.origin == "provider_native" and quota.scope == "account"
            and not quota.model_id and not quota.unlimited)


def _plan_key(account):
    return identity(account.plan.casefold()) if account.plan else None


@dataclass(frozen=True)
class _Reading:
    time: int
    used_percent: float
    reset: int | None
    idle: bool


@dataclass
class _Meter:
    anchor: _Reading
    latest: _Reading
    pending: _Reading | None = None

    def observe(self, reading):
        if reading.time <= self.latest.time:
            return
        self.latest = reading
        anchor = self.anchor
        if not _same_window(anchor, reading) or reading.used_percent < anchor.used_percent:
            self.anchor, self.pending = reading, None
        elif reading.time - anchor.time > MAX_INTERVAL_MS:
            self.anchor, self.pending = reading, None
        elif (self.pending is None and reading.time - anchor.time >= MIN_INTERVAL_MS
              and reading.used_percent - anchor.used_percent >= 0.5):
            self.pending = reading


def _same_window(anchor, reading):
    if reading.reset is None or reading.time >= reading.reset:
        return False
    if anchor.idle:
        return anchor.used_percent == 0
    return (anchor.reset is not None and reading.time < anchor.reset
            and abs(reading.reset - anchor.reset) <= RESET_TOLERANCE_MS)


@dataclass
class _Account:
    plan: str | None = None
    eligible: bool = False
    touched: int = 0
    intervals: list[Interval] = field(default_factory=list)
    comparison: dict = field(default_factory=dict)
    meters: dict[str, _Meter] = field(default_factory=dict)
    routes: tuple = ()

    def saved(self):
        return dict(plan=self.plan, eligible=self.eligible, touched=self.touched, comparison=self.comparison,
                    intervals=[asdict(item) for item in self.intervals])


def _load(archive):
    if archive is None:
        return {}
    try:
        archive.initialize()
        for key, fact in archive.history_rows(DOMAIN):
            if key != "accounts" or fact.partition != PARTITION:
                continue
            accounts = {}
            for account_key, saved in list(fact.value.items())[:MAX_ACCOUNTS]:
                try:
                    intervals = [Interval(**{**item, "usage": tuple(
                        ModelUsage(**{**value, "categories": tuple(value["categories"])}) for value in item["usage"])})
                        for item in saved["intervals"][-MAX_INTERVALS:]]
                    accounts[account_key] = _Account(saved["plan"], saved["eligible"], saved["touched"],
                                                     intervals, saved["comparison"])
                except (KeyError, TypeError, ValueError):
                    continue
            return accounts
        return {}
    except (sqlite3.Error, OSError):
        LOG.warning("model_quota_archive_read_unavailable")
        return None


def _save(archive, accounts, now_ms):
    if archive is None:
        return True
    value = {key: account.saved() for key, account in accounts.items()}
    try:
        return archive.publish(PARTITION, DOMAIN, {"accounts": ArchiveFact(identity(value), now_ms, value)})
    except (sqlite3.Error, OSError):
        LOG.warning("model_quota_archive_write_unavailable")
        return False


def _learn_meter(state, account, quota, histories, unique_routes):
    window = identity((quota.label, quota.period, quota.duration_seconds, str(quota.limit)))
    reading = _Reading(account.fetched_at_ms, float(100 * (1 - quota.remaining_fraction)),
                       quota.reset_at_ms, quota.window_active is False)
    meter = state.meters.setdefault(window, _Meter(reading, reading))
    meter.observe(reading)
    pending = meter.pending
    if pending is None:
        return None
    anchor = meter.anchor
    history = next((item for item in histories if item.model_usage is not None and item.covers(anchor.time)
                    and item.model_usage.covers(anchor.time, pending.time)
                    and item.observed_at_ms is not None and item.observed_at_ms >= pending.time + SETTLE_MS), None)
    if history is None:
        return None
    usage, ambiguous = history.model_usage.between(account, unique_routes, anchor.time, pending.time)
    meter.anchor, meter.pending = pending, None
    # At exhaustion the observed percentage can be clipped below actual use.
    if not usage or len(usage) > 12 or pending.used_percent >= 100:
        return None
    points = pending.used_percent - anchor.used_percent
    return Interval(window, quota.label, anchor.time, pending.time, points, usage,
                    ambiguous or not account.ref.account_id or not account.plan)


def _remember(state, intervals):
    recent = sorted((*state.intervals, *intervals), key=lambda item: item.end, reverse=True)
    # Keep a last isolated observation per model/window even under heavy use of
    # another model. The saved comparison also retains older connected results.
    last_isolated = {}
    for interval in recent:
        if len(interval.usage) == 1:
            last_isolated.setdefault((interval.window, interval.usage[0].model), interval)
    retained = set(recent[:MAX_INTERVALS // 2])
    for interval in (*last_isolated.values(), *recent):
        if len(retained) == MAX_INTERVALS:
            break
        retained.add(interval)
    state.intervals = sorted(retained, key=lambda item: (item.end, item.window))
    state.comparison = estimate(state.intervals, state.comparison)


class ModelQuotaHistory:
    """Runs fitting and archive I/O on the existing history executor only."""

    def __init__(self, pool, archive=None):
        self.pool = pool
        self.archive = archive
        self.job = None
        self.views = {}
        self.due = 0
        self.evidence = None
        self._accounts = None
        self._changed = False
        self._source = None

    def project(self, accounts, histories, source, now_ms, *, stale):
        if self.job is not None and self.job.done():
            try:
                self.views, retry = self.job.result()
            except Exception:
                LOG.warning("model_quota_learning_unavailable", exc_info=True)
                retry = True
            if retry:
                self.evidence = None
            self.job = None
        evidence = (source, stale, tuple((item.key, item.fetched_at_ms, item.availability) for item in accounts),
                    tuple((value.observed_at_ms, value.observed_start_ms) for value in histories))
        if self.job is None and now_ms >= self.due and self.evidence != evidence:
            self.evidence = evidence
            self.due = now_ms + 15_000
            self.job = self.pool.submit(self._update, accounts, histories, source, now_ms, stale)
        compatible = {}
        for account in accounts:
            key = account_comparison_key(account)
            saved = self.views.get(key)
            if saved is not None and (_plan_key(account) is None or saved[0] == _plan_key(account)):
                compatible[key] = saved[1]
        return compatible

    def _update(self, accounts, histories, source, now_ms, stale):
        if self._accounts is None:
            self._accounts = _load(self.archive)
            if self._accounts is None:
                return {}, True
        if self._source != source:
            for state in self._accounts.values():
                state.meters.clear()
            self._source = source

        counts = route_counts(accounts)
        present = {account_comparison_key(account) for account in accounts}
        if not stale:
            for key, state in self._accounts.items():
                if key not in present:
                    state.meters.clear()
        views = {}
        for account in accounts:
            key = account_comparison_key(account)
            state = self._accounts.get(key)
            fresh = not stale and account.availability in {"available", "partial"} and not account.quota_verification
            meters = tuple(quota for quota in account.quotas if _shared_meter(account, quota)) if fresh else ()
            shared = tuple(quota for quota in meters if quota.remaining_fraction is not None)
            if not shared and state is None:
                continue
            if state is None:
                state = self._accounts[key] = _Account()
            plan = _plan_key(account)
            if fresh and plan and state.plan and plan != state.plan:
                state = self._accounts[key] = _Account(plan=plan)
                self._changed = True
            if fresh and plan and state.plan is None:
                state.plan = plan
                self._changed = True
            excluded = fresh and account.availability == "available" and bool(account.quotas) and not meters
            eligible = bool(shared) or state.eligible and not excluded
            if eligible != state.eligible:
                state.eligible, self._changed = eligible, True
            routes = tuple((route, counts[route]) for route in account_usage_routes(account))
            if routes != state.routes or excluded:
                state.meters.clear()
                state.routes = routes
            unique_routes = {route for route, count in routes if count == 1}
            new_intervals = tuple(interval for quota in shared
                                  if (interval := _learn_meter(state, account, quota, histories, unique_routes)) is not None)
            if new_intervals:
                _remember(state, new_intervals)
                self._changed = True
            if eligible:
                state.touched = now_ms
                views[key] = state.plan, state.comparison

        if len(self._accounts) > MAX_ACCOUNTS:
            self._accounts = dict(sorted(self._accounts.items(), key=lambda item: item[1].touched,
                                         reverse=True)[:MAX_ACCOUNTS])
            self._changed = True
        if self._changed:
            self._changed = not _save(self.archive, self._accounts, now_ms)
        return views, self._changed
