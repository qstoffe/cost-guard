"""One host-owned demand registry, bounded warm results and staggered due times.

Live keeps its independent protected acquisition owners. This coordinator admits
only finite default reports, never account providers, pages 2..N or detail scans.
Browser leases describe demand, not worker capacity or source identity.
"""
from collections import OrderedDict
from threading import RLock
import time

from src.analysis.cache import dependency_signature
from src.analysis.ai_stats import POLICY as STATS_POLICY
from src.analysis.timezones import calendar_periods
from src.reports import ReportKind, ReportRequest
from .jobs import MAX_PENDING, ModelsPriceRefresh
from .model_snapshots import ModelSnapshots
from .report_control import ManagedReport

FINITE = (ReportKind.NORMAL, ReportKind.AI_STATS, ReportKind.TOKEN_MIX)
DEFAULT_REQUESTS = tuple(ReportRequest(kind) for kind in FINITE)
MODELS_REQUEST = DEFAULT_REQUESTS[0]
MODELS_REVISIT_SECONDS = 15
MODELS_FOREGROUND_SECONDS = 60
MODELS_BACKGROUND_SECONDS = 2700
BACKGROUND_STAGGER = 15
RECENT_SECONDS = 1800
SECTIONS = {'models', 'watch', 'accounts', 'sessions', 'session', 'token-mix', 'ai-stats', 'settings'}
MAX_ENTRIES = 12
LEASE_SECONDS = 90
WORKER_INTERRUPTS = {'report_unavailable', 'worker_unavailable', 'cancelled'}
SOURCE_BLOCKERS = {'http_auth_failure', 'source_permission_denied', 'registration_invalid',
                   'registration_unreadable', 'unsupported_schema', 'unsupported_version'}


def source_identity(selection):
    return dependency_signature((selection.selected, getattr(selection.source, 'source_instance', None)))


def usable(result, now_ms):
    """Qualified historical data remain deliverable; cadence owns refresh age."""
    if not result or result.get('error') or not result.get('view'):
        return False
    if result['view'].get('kind') == 'ai-stats' and result['view'].get('ai_stats_policy') != STATS_POLICY:
        return False  # A prior derived schema must regenerate, never relax browser validation.
    observed = result.get('source', {}).get('observed_at_ms')
    return (type(observed) is int and 0 <= observed <= now_ms
             and result['source'].get('status') in {'acquired', 'partial'})


def current_result(request, result, now_ms):
    if not usable(result, now_ms):
        return False
    if request.kind is not ReportKind.TOKEN_MIX:
        return True
    view = result['view']
    period = view.get('token_mix_period') or {}
    if view.get('kind') != 'token-mix' or period.get('period') != request.token_mix_scope:
        return False
    if period.get('coverage') not in {None, 'partial', 'unknown'}:
        return False
    if request.token_mix_scope == 'all':
        return True
    try:
        zone = view['timezone_id']
        return isinstance(zone, str) and period.get('start_ms') == dict(
            calendar_periods(zone, now_ms))[request.token_mix_scope]
    except (KeyError, ValueError, OverflowError):
        return False


def token_mix_coverage(result):
    period = (result or {}).get('view', {}).get('token_mix_period') or {}
    return {'unknown': 0, 'partial': 1}.get(period.get('coverage'), 2)


def cadence(request, foreground):
    if request.kind is ReportKind.NORMAL:
        return MODELS_FOREGROUND_SECONDS if foreground else MODELS_BACKGROUND_SECONDS
    if request.kind is ReportKind.AI_STATS:
        return 900 if foreground else 1800
    return 300 if foreground else 1200


class DataDispatcher:
    def __init__(self, jobs, *, clock=time.monotonic, wall_clock=time.time, owner_kinds=FINITE, archive=None,
                 notify=None):
        self.jobs, self.clock, self.wall_clock = jobs, clock, wall_clock
        self.lock = RLock()
        self.entries = OrderedDict()
        self.tabs = OrderedDict()
        self.initialized = False
        self.identity = ''
        self.projection_epoch = 0
        self.next_background = 0
        self.source_error = None
        self.source_terminal = False
        self.price_actions = set()
        self.ready = False
        self.warm_allowed = False
        self.owner_kinds = frozenset(owner_kinds)
        self.models = ModelSnapshots(archive, notify=notify) if archive is not None else None

    def submit_price_refresh(self):
        with self.lock:
            key = self.jobs.submit(ModelsPriceRefresh(source_identity=self.identity))
            self.price_actions.add(key)
            return key

    def invalidate(self, *, pricing_signature=None):
        """Known projection dependency changed; no stale completed-job reuse."""
        with self.lock:
            self.projection_epoch += 1
            for request, entry in self.entries.items():
                if entry['job']:
                    self.jobs.cancel(entry['job'])
                entry.update(job=None, terminal=False, error=None, failures=0)
                if request == MODELS_REQUEST and entry['result']:
                    if not pricing_signature or entry['result']['source'].get('pricing_signature') != pricing_signature:
                        entry['due'] = 0  # Recompute without clearing the warm table.
                else:
                    entry.update(result=None, result_id=None, due=0)
            self._publish_models()

    def _prices(self):
        for key in tuple(self.price_actions):
            snapshot = self.jobs.snapshot(key)
            if not snapshot or snapshot['status'] in {'complete', 'failed', 'cancelled'}:
                self.price_actions.discard(key)
                if not snapshot or snapshot['status'] != 'complete':
                    continue
                result = snapshot.get('result')
                if not usable(result, int(self.wall_clock() * 1000)):
                    continue
                source = result['source']
                if self.identity and source.get('identity') == self.identity:
                    entry = self._entry(MODELS_REQUEST)
                    now = self.clock()
                    entry.update(result=result, result_id=key, finished=now, requested=False,
                        due=now + cadence(MODELS_REQUEST, MODELS_REQUEST in self._foreground()))
                self.invalidate(pricing_signature=source.get('pricing_signature'))

    def _entry(self, request):
        if request not in self.entries:
            while len(self.entries) >= MAX_ENTRIES:
                victim = next((key for key, value in self.entries.items() if not value['job']
                               and key not in DEFAULT_REQUESTS and key not in self._foreground()), None)
                if victim is None:
                    raise RuntimeError('busy')
                del self.entries[victim]
            self.entries[request] = dict(job=None, result=None, result_id=None, due=0,
                failures=0, terminal=False, requested=False, error=None, finished=0, visited=None)
        self.entries.move_to_end(request)
        return self.entries[request]

    def interest(self, tab, section, visible, request=None, *, history=False, account_period=None):
        with self.lock:
            archive_request = None
            if request and request.kind not in self.owner_kinds:
                archive_request, request = request, None
            elif request and self.models and request.kind is ReportKind.NORMAL:
                request = MODELS_REQUEST
            self._expire()
            if tab not in self.tabs and len(self.tabs) >= 16:
                raise RuntimeError('busy')
            previous = self.tabs.get(tab, {})
            self.tabs[tab] = dict(section=section, visible=visible, request=request, history=history,
                                   archive_request=archive_request, account_period=account_period, touched=self.clock())
            if request:
                entry = self._entry(request)
                entry['requested'] = not bool(entry['result'])
                if visible:
                    entry['visited'] = self.clock()
                if visible and entry['job'] and request.kind is ReportKind.AI_STATS and hasattr(self.jobs, 'select_scope'):
                    self.jobs.select_scope(entry['job'], request.stats_scope)
                if entry['result'] and not entry['failures']:
                    delay = cadence(request, True)
                    if (request == MODELS_REQUEST and visible
                            and (not previous.get('visible') or previous.get('request') != request)):
                        delay = MODELS_REVISIT_SECONDS
                    entry['due'] = min(entry['due'], entry['finished'] + delay)
            return {'lease_seconds': LEASE_SECONDS}

    def account_timeline_foreground(self):
        with self.lock:
            self._expire()
            return frozenset(tab['account_period'] for tab in self.tabs.values()
                             if tab['visible'] and tab['account_period'])

    def history_foreground(self):
        with self.lock:
            self._expire()
            return frozenset(
                request.stats_scope if request.kind is ReportKind.AI_STATS else request.token_mix_scope
                for tab in self.tabs.values() if tab['visible']
                and (request := tab.get('archive_request')) is not None)

    def watch_foreground(self):
        with self.lock:
            self._expire()
            return any(tab['visible'] and tab['section'] == 'watch' for tab in self.tabs.values())

    def _expire(self):
        for tab, value in tuple(self.tabs.items()):
            if self.clock() - value['touched'] >= LEASE_SECONDS:
                del self.tabs[tab]

    def _foreground(self):
        return {tab['request'] for tab in self.tabs.values() if tab['visible'] and tab['request']}

    def lookup(self, request, *, retry=False):
        if self.models is not None and request.kind is ReportKind.NORMAL:
            frame = self.models.read() or self._empty_models_frame()
            if retry or not frame['id'] and not frame['terminal']:
                self.models.request(retry=retry)
            return {**frame, 'terminal': False, 'error': None, 'refresh': 'scheduled'} if retry else frame
        with self.lock:
            entry = self._entry(request)
            self._collect()
            entry['requested'] = not bool(entry['result'])
            valid = current_result(request, entry['result'], int(self.wall_clock() * 1000))
            if entry['result'] and not valid and not entry['failures']:
                entry['due'] = 0
            if retry and not entry['job']:
                entry.update(terminal=False, due=0, failures=0, error=None)
            if (self.ready and not entry['job'] and not entry['terminal'] and self.clock() >= entry['due']
                    and (not valid or retry)):
                self._submit(request, entry)
            return self._admission(entry, valid)

    def lookup_models_cache(self):
        return {**(self.models.read() or self._empty_models_frame()), 'cache_first': True}

    @staticmethod
    def _empty_models_frame():
        return dict(id=None, result=None, result_id=None, refresh='waiting', stale=False,
                    error='source_starting', terminal=False, source_identity='', projection_epoch=0)

    def _admission(self, entry, valid):
        result = entry.get('result')
        job = entry.get('job')
        terminal = self.source_terminal or entry.get('terminal', False)
        active = self.jobs.snapshot(job) if job else None
        refresh = ('stopped' if terminal else 'waiting' if not self.ready else
                   active['status'] if active else 'delayed' if entry.get('failures') else 'scheduled')
        return dict(id=job or (entry['result_id'] if valid else None), result=result if valid else None,
                    result_id=entry['result_id'] if valid else None, refresh=refresh, stale=bool(result and not valid),
                    error=self.source_error or entry.get('error'), terminal=terminal,
                    source_identity=self.identity, projection_epoch=self.projection_epoch)

    def _publish_models(self):
        if self.models is None:
            return
        now = int(self.wall_clock() * 1000)
        entry = self.entries.get(MODELS_REQUEST, {})
        self.models.publish(self._admission(entry, current_result(MODELS_REQUEST, entry.get('result'), now)), now)

    def _admit_models_demand(self):
        if self.models is None:
            return
        retry = self.models.take_demand()
        if retry is None:
            return
        entry = self._entry(MODELS_REQUEST)
        valid = current_result(MODELS_REQUEST, entry['result'], int(self.wall_clock() * 1000))
        entry['requested'] = not bool(entry['result'])
        if not entry['job'] and (retry or entry['result'] and not valid and not entry['failures']):
            entry['due'] = 0
        if retry and not entry['job']:
            entry.update(terminal=False, failures=0, error=None)
        if not entry['job'] and not entry['terminal'] and self.clock() >= entry['due'] and (not valid or retry):
            try:
                self._submit(MODELS_REQUEST, entry)
            except RuntimeError:
                pass  # Another tick or lookup can admit the same request.

    def _submit(self, request, entry):
        managed = ManagedReport(**{name: getattr(request, name) for name in ReportRequest.__dataclass_fields__},
                                source_identity=self.identity)
        entry['job'] = self.jobs.submit(managed)
        if (request in self._foreground() and request.kind is ReportKind.AI_STATS
                and hasattr(self.jobs, 'select_scope')):
            self.jobs.select_scope(entry['job'], request.stats_scope)

    def _collect(self):
        for request, entry in self.entries.items():
            key = entry['job']
            if not key:
                continue
            snapshot = self.jobs.snapshot(key)
            if snapshot is None:
                entry['job'] = None
                continue
            result = snapshot.get('result')
            ready = (result and not result.get('error') and result.get('view') and
                (request.kind is not ReportKind.AI_STATS or any(
                    row['period'] == request.stats_scope for row in result['view'].get('ai_stats', ()))))
            work = ((result or {}).get('view') or {}).get('ai_stats_work') or {}
            scoped = work.get('scopes', {})
            old_schema = (request.kind is ReportKind.AI_STATS and result and result.get('view') and
                result['view'].get('kind') == 'ai-stats' and result['view'].get('ai_stats_policy') != STATS_POLICY)
            if request.kind is ReportKind.AI_STATS and scoped:
                ready = ready and scoped.get(request.stats_scope, {}).get('ready') is True
            ready = ready and not old_schema
            if request == MODELS_REQUEST and ready:
                ready = snapshot['status'] == 'complete' and usable(result, int(self.wall_clock() * 1000))
            replace_result, degraded = ready, False
            if request == MODELS_REQUEST and ready and entry['result']:
                replace_result = result['source']['observed_at_ms'] >= entry['result']['source']['observed_at_ms']
            token_mix = request.kind is ReportKind.TOKEN_MIX
            if token_mix and ready:
                now = int(self.wall_clock() * 1000)
                ready = snapshot['status'] == 'complete' and current_result(request, result, now)
                coverage = token_mix_coverage(result)
                degraded = coverage < 2
                replace_result = ready and (not current_result(request, entry['result'], now)
                    or coverage == 2 or coverage > token_mix_coverage(entry['result']))
            if replace_result:
                entry.update(result=result, result_id=key, failures=0, error=None)
            if snapshot['status'] in {'queued', 'running'}:
                continue
            entry['job'] = None
            if snapshot['status'] == 'complete' and ready:
                delay = cadence(request, request in self._foreground())
                # Stable per-product spread; missed periods coalesce to one turn.
                spread = int(dependency_signature(str(request))[:4], 16) % (15 if request == MODELS_REQUEST else 90)
                if degraded:
                    delay, spread = 30, spread % 15  # Reconcile coverage sooner on the low-priority lane.
                entry.update(due=self.clock() + delay + spread, terminal=False, finished=self.clock(), requested=False)
            elif token_mix and snapshot['status'] == 'complete' and result and not result.get('error'):
                period = (result.get('view') or {}).get('token_mix_period') or {}
                observed = result.get('source', {}).get('observed_at_ms')
                if period.get('period') == request.token_mix_scope and type(observed) is int and current_result(request, result, observed):
                    # An overnight slice may finish its original observation.
                    # Do not display it under today's controls; admit a new one.
                    entry.update(due=self.clock() + 2, terminal=False, error=None)
                else:
                    entry.update(terminal=True, error='report_invalid_result')
            else:
                error = (result or {}).get('error') or {}
                entry['error'] = error.get('code') or snapshot.get('error') or (
                    'ai_stats_schema_changed' if old_schema else 'ai_stats_no_progress'
                    if request.kind is ReportKind.AI_STATS and snapshot['status'] == 'complete' else 'report_unavailable')
                if entry['error'] == 'source_identity_changed':
                    entry['result'] = None
                entry['failures'] = min(12, entry['failures'] + 1)
                retryable = (error.get('retryable') is True or entry['error'] in {'ai_stats_no_progress', 'ai_stats_schema_changed'} or
                    not error and entry['error'] in WORKER_INTERRUPTS)
                entry['terminal'] = not retryable
                pending = entry['error'] in {'concurrent_source_change', 'history_revision_churn',
                    'ai_stats_revision_churn', 'ai_stats_checkpoint_busy', 'history_checkpoint_busy',
                    'report_cache_busy', 'session_catalog_changed', 'ai_stats_schema_changed'}
                entry['due'] = self.clock() + (min(60, 2 ** entry['failures']) if pending else
                    min(3600, 60 * 2 ** entry['failures']))

    def tick(self, *, identity=None, ready=True, error=None, terminal=False):
        with self.lock:
            identity = self.identity if identity is None else identity
            ready = ready and bool(identity)
            recovered_source = ready and not self.ready
            self.ready = ready
            self._expire()
            if self.identity and identity and self.identity != identity:
                for entry in self.entries.values():
                    if entry['job']:
                        self.jobs.cancel(entry['job'])
                self.entries.clear()
                self.projection_epoch += 1
                self.initialized = False
            self.identity = identity
            self._prices()
            self._collect()
            if not ready:
                self.source_terminal = terminal
                # A selected source can still be waiting for its first healthy
                # Live observation. Identity alone is not report readiness.
                self.source_error = error or 'source_starting'
                if self.source_terminal:
                    for entry in self.entries.values():
                        if entry['job']:
                            self.jobs.cancel(entry['job'])
                            entry['job'] = None
            else:
                self.source_error = None
                self.source_terminal = False
                if recovered_source:
                    self.next_background = self.clock() + BACKGROUND_STAGGER
                    for entry in self.entries.values():
                        if entry['terminal'] and entry['error'] in SOURCE_BLOCKERS:
                            entry.update(terminal=False, due=0, error=None, failures=0)
            foreground = self._foreground()
            if not ready:
                self.warm_allowed = False
                self._prioritize(foreground)
                self._publish_models()
                return
            if not self.initialized:
                self.initialized = True
                self.next_background = self.clock() + BACKGROUND_STAGGER
                for request in DEFAULT_REQUESTS:
                    if request.kind in self.owner_kinds:
                        self._entry(request)
            self.warm_allowed = True
            self._admit_models_demand()
            for request in foreground:
                entry = self._entry(request)
                if entry['result'] and not current_result(request, entry['result'], int(self.wall_clock() * 1000)) and not entry['failures']:
                    entry['due'] = 0
                if not entry['job'] and not entry['terminal'] and self.clock() >= entry['due']:
                    try:
                        self._submit(request, entry)
                    except RuntimeError:
                        break
            self._warm(foreground)
            self._prioritize(foreground)
            self._publish_models()

    def _warm(self, foreground):
        now = self.clock()
        if now < self.next_background:
            return
        active = {entry['job'] for request, entry in self.entries.items() if request in foreground}
        background = {entry['job'] for request, entry in self.entries.items()
                      if request not in foreground and entry['job']} - active
        if len(background) >= MAX_PENDING - 1:
            return  # Keep room for newly visible work (coalesced scopes count once).
        due = []
        for request, entry in self.entries.items():
            default = request in DEFAULT_REQUESTS
            recent = entry['visited'] is not None and now - entry['visited'] < RECENT_SECONDS
            optional = recent and ((request.kind is ReportKind.AI_STATS and request.stats_scope != 'all')
                                   or (request.kind is ReportKind.TOKEN_MIX and request.token_mix_scope != 'all'))
            if (request not in foreground and not entry['job'] and not entry['terminal']
                    and now >= entry['due'] and (default or optional)):
                due.append((not default, entry['due'], request, entry))
        if not due:
            return
        _, _, request, entry = min(due, key=lambda item: item[:2])
        try:
            self._submit(request, entry)
            self.next_background = now + BACKGROUND_STAGGER
        except RuntimeError:
            pass  # Do not displace admitted work.

    def _prioritize(self, foreground):
        priorities = {}
        chart_visible = any(tab['visible'] and tab['account_period'] for tab in self.tabs.values())
        for request, entry in self.entries.items():
            key = entry['job']
            if key:
                ready_mix = request.kind is ReportKind.TOKEN_MIX and current_result(
                    request, entry['result'], int(self.wall_clock() * 1000))
                priority = 2 if ready_mix else 0 if request in foreground else 1 if entry['requested'] and not chart_visible else 2
                priorities[key] = min(priorities.get(key, 3), priority) if self.ready else 3
        self.jobs.prioritize(priorities)
