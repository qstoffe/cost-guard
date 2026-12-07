"""Session display persistence and pagination over the ready subset."""
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, InvalidOperation
import json
import logging
import sqlite3
from uuid import uuid4

from src.analysis.account_accrual import has_accrued_usage, reconcile_accrual
from src.analysis.cache import decode_trace_entry
from src.analysis.metric_evidence import EMPTY_HISTORY
from src.cache.session_projection import HISTORICAL_QUALIFIERS, SESSIONS_DOMAIN, TERMINAL_HIGHLIGHT_MS
from src.cache.web_archive import ACCOUNT_ACCRUAL, ArchiveFact
from src.reports import web_history_evidence
from src.reports.models import ReportKind, ReportProjection, SessionUsageRow
from src.reports.session_models import backfill_efforts, needs_effort_backfill
from src.reports.session_summary import decode_summary, encode_summary

from . import detail_archive
from .projection import project
from .session_catalog_scope import PAGE_SIZE, catalog_window
from .session_row_sort import sort_values


LOG = logging.getLogger(__name__)
DOMAIN = SESSIONS_DOMAIN
SETTLED_UNAVAILABLE = 'settled_unavailable'
EFFORT_EVIDENCE = 'model_effort_evidence'
CURRENT_EFFORT_EVIDENCE = 2
REQUIRES_SOURCE_EFFORT_EVIDENCE = 1


def prepare_archive_facts(service, capture):
    """Build the usage and detail facts outside the catalog lock."""
    usage = web_history_evidence.acquired_usage(service, capture)
    detail = detail_archive.acquired_detail(service, capture) if usage is not None else None
    return (usage, detail) if detail is not None else None


class SessionArchive:
    def __init__(self, storage):
        self.storage = storage
        self.partition = None
        self.rows = {}
        self.authorities = {}
        self.effort_backfill = set()
        self.effort_refresh = set()
        self.prompt_backfill = True
        self.prompt_backfill_due = 0
        self.live_first_prompt = None
        self.loaded = False
        self.storage_ready = False
        self.run = uuid4().hex

    def needs_capture(self, key, revision, target, activity, changed):
        old = self.authorities.get(key)
        if old is None or changed and (old[0] != revision or old[3] != target) or activity > old[4]:
            return True
        # A new database can use a different revision encoding for the very
        # same roots. Existing history is not replayed solely for that reason.
        return old[3] == target and (old[0] != revision or key in self.effort_refresh)

    def compatible_row(self, key):
        authority = self.authorities.get(key)
        return self.rows.get(key) if authority is not None and authority[3] == self.partition else None

    def refresh_roots(self, pending, target):
        """Previously acquired roots that need refresh, not historical membership."""
        return {key for key in pending
                if (saved := self.authorities.get(key)) is not None and saved[3] == target
                and (row := self.rows.get(key)) is not None and row.activity_qualified}

    def load(self):
        try:
            self.storage.initialize()
            self.storage_ready = True
            self.restore_ready_index()
            return self.read_rows()
        except (sqlite3.Error, OSError):
            LOG.warning('session_archive_read_unavailable')
            return None

    def restore_ready_index(self):
        restored = set()
        for key, fact in self.storage.unindexed_session_facts():
            if key in restored:
                continue
            row = historical_row(key, fact.value.get('row'))
            if row is not None and self.storage.restore_ready_session(
                    key, fact, sort_values(row), row.last_activity_ms, row.activity_latest_ms,
                    evidence_domains=(web_history_evidence.DOMAIN, detail_archive.DOMAIN)):
                restored.add(key)

    def read_rows(self):
        decoded, authorities, ranks = {}, {}, {}
        backfill, refresh = set(), set()
        indexed = self.storage.indexed_session_ids()
        for key, fact in self.storage.history_rows(DOMAIN):
            if key not in indexed:
                continue
            row = historical_row(key, fact.value.get('row'))
            if row is None:
                continue
            upgrade = needs_effort_backfill(row)
            prior = decoded.get(key)
            if prior is not None and ranks[key] >= fact.history_rank:
                decoded[key] = retain_readable_fields(prior, row)
            else:
                ranks[key] = fact.history_rank
                decoded[key] = retain_readable_fields(row, prior)
                authorities[key] = (fact.revision, fact.value.get('dependencies'), fact.value.get('models', ()),
                                     fact.partition, fact.observed_ms)
                backfill.discard(key)
                refresh.discard(key)
                if upgrade:
                    marker = fact.value.get(EFFORT_EVIDENCE)
                    if marker == REQUIRES_SOURCE_EFFORT_EVIDENCE:
                        refresh.add(key)
                    elif marker is None:
                        backfill.add(key)
        self.effort_backfill, self.effort_refresh = backfill, refresh
        return decoded, authorities

    def upgrade_efforts(self, candidates):
        """Bounded writer maintenance; committed display never enters this lane."""
        results = {}
        for key, authority in candidates:
            revision, _, _, partition, observed = authority
            try:
                _, facts = self.storage.history_item(DOMAIN, key, 0)
                before = next((fact for _, fact in facts if
                    (fact.partition, fact.revision, fact.observed_ms) == (partition, revision, observed)), None)
                if before is None or before.value.get(EFFORT_EVIDENCE) is not None:
                    results[key] = authority, None, False
                    continue
                row = decode_summary(before.value['row'])
                _, usage = self.storage.history_item(web_history_evidence.DOMAIN, key, 0)
                retained = next((fact for _, fact in usage if fact.partition == partition and fact.revision == revision), None)
                upgraded = None
                if retained is not None:
                    try:
                        entries = tuple(decode_trace_entry(item) for item in retained.value['account_usage'])
                        upgraded = backfill_efforts(row, entries)
                        if upgraded is not None:
                            decode_summary(encode_summary(upgraded))
                    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
                        upgraded = None
                value = {**before.value, EFFORT_EVIDENCE: CURRENT_EFFORT_EVIDENCE if upgraded is not None
                         else REQUIRES_SOURCE_EFFORT_EVIDENCE}
                if upgraded is not None:
                    value['row'] = encode_summary(upgraded)
                times = tuple(at for at in (row.last_activity_ms, row.activity_latest_ms) if at is not None)
                if self.storage.rewrite_session_fact(key, before, value, times=times or None):
                    results[key] = authority, upgraded, upgraded is None
            except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, InvalidOperation):
                LOG.warning('session_model_effort_backfill_unavailable')
        return results

    def backfill_prompt_range(self):
        try:
            return self.storage.backfill_prompt_range()
        except (OSError, sqlite3.Error):
            LOG.warning('prompt_range_backfill_unavailable')
            return None

    def record_live_prompt(self, partition, key, at):
        # The store's global minimum can only improve while history is retained.
        if self.live_first_prompt is not None and self.live_first_prompt <= at:
            return
        try:
            self.storage.record_first_prompt(partition, key, at)
            self.live_first_prompt = at
        except (OSError, sqlite3.Error):
            LOG.warning('live_prompt_range_write_unavailable')

    def save_accrued(self, partition, key, revision, observed_ms, entries):
        entries = tuple(map(web_history_evidence.account_entry, entries))

        def reconcile(raw):
            try:
                previous = tuple(map(decode_trace_entry, json.loads(raw)['account_usage'])) if raw is not None else ()
            except (KeyError, TypeError, ValueError, InvalidOperation):
                previous = ()
            accrued = tuple(entry for entry in reconcile_accrual(previous, entries)
                            if 0 < entry.completed_at_ms <= observed_ms)
            if previous or any(map(has_accrued_usage, accrued)):
                return dict(account_usage=web_history_evidence.encode_account_entries(accrued))
            return None

        try:
            self.storage.publish_account_accrual(partition, key, revision, observed_ms, reconcile)
        except (sqlite3.Error, OSError, ValueError):
            LOG.warning('account_accrual_write_unavailable')

    def reconcile_ready_accrual(self, partition, key, observed_ms, usage):
        # The catalog's single capture lane is the only accrual writer. Prepare
        # this before reacquiring the catalog lock for the ready transaction.
        _, facts = self.storage.history_item(ACCOUNT_ACCRUAL, key, 0)
        previous = next((fact for _, fact in facts
                         if fact.partition == partition and fact.observed_ms <= observed_ms), None)
        if previous is None:
            return usage
        try:
            old = tuple(map(decode_trace_entry, previous.value['account_usage']))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return usage
        entries = tuple(map(decode_trace_entry, usage.value['account_usage']))
        accounts = reconcile_accrual(old, entries, settled=True)
        return replace(usage, value={**usage.value, 'account_usage': web_history_evidence.encode_account_entries(accounts)})

    def save(self, partition, key, revision, row, observed_ms, dependencies, models, usage, detail):
        try:
            usage = replace(usage, observed_ms=observed_ms)
            return self.storage.publish_session(partition, {
                DOMAIN: {key: ArchiveFact(revision, observed_ms, dict(
                    row=encode_summary(row), dependencies=dependencies, models=models,
                    model_effort_evidence=CURRENT_EFFORT_EVIDENCE))},
                web_history_evidence.DOMAIN: {key: usage},
                detail_archive.DOMAIN: {key: detail},
            }, key, sort_values(row),
                row.last_activity_ms, row.activity_latest_ms, run=self.run, settle_account_accrual=True)
        except (sqlite3.Error, OSError, ValueError):
            LOG.warning('session_archive_write_unavailable')
            return False

    def retire_accrual(self, partition, roots, observed_ms, cutoff):
        try:
            self.storage.retire_account_accrual(partition, roots, observed_ms, cutoff)
            return True
        except (sqlite3.Error, OSError):
            LOG.warning('account_accrual_retirement_unavailable')
            return False

    def update_runtime(self, *, state, terminal, reset_pending, pending, live):
        values = {key: _encode_live(entry) if entry is not None else None for key, entry in live.items()}
        try:
            self.storage.update_sessions_runtime(self.run, state=state, terminal=terminal,
                reset_pending=reset_pending, pending=pending, live=values)
            return True
        except (sqlite3.Error, OSError):
            LOG.warning('session_runtime_write_unavailable')
            return False

    def close_runtime(self):
        if self.storage_ready:
            try:
                self.storage.close_sessions_runtime(self.run)
            except (sqlite3.Error, OSError):
                LOG.warning('session_runtime_close_unavailable')


@dataclass(frozen=True, slots=True)
class TerminalOverlay:
    identity: tuple[int, str]
    observed_ms: int
    outcome: str | None
    finalization: str | None
    activity_ms: int | None
    activity_origin: str | None


def _encode_live(entry):
    row, start, terminal = entry
    payload = encode_summary(row)
    if start is not None and row.ongoing is not None:
        payload['ongoing'] = asdict(row.ongoing)
    observed, activity, finalization = None, None, None
    if terminal is not None:
        observed, activity, finalization = terminal.observed_ms, terminal.activity_ms, terminal.finalization
        if terminal.outcome is not None:
            payload['terminal_outcome'] = terminal.outcome
        if finalization is not None:
            payload['finalization'] = finalization
    return (start, observed, row.last_activity_ms, row.activity_latest_ms,
            json.dumps(payload, separators=(',', ':')), finalization is not None, activity)


def historical_amount(value):
    try:
        amount = Decimal(value)
        return amount if amount.is_finite() and amount >= 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def historical_int(value, minimum=0):
    return value if type(value) is int and minimum <= value <= 2**53 - 1 else None


def historical_metrics_settled(row):
    return all(getattr(row, name) is expected for name, expected in HISTORICAL_QUALIFIERS.items())


def historical_row(key, data):
    if (not isinstance(data, dict) or data.get('session_id') != key
            or any(data.get(name) is not expected for name, expected in HISTORICAL_QUALIFIERS.items())):
        return None
    try:
        row = decode_summary({'empty_history': False, **data, 'running': False})
        if not isinstance(row.title, str):
            return None
        return replace(row, prompt_count=historical_int(row.prompt_count),
                       duration_ms=historical_int(row.duration_ms), context_tokens=historical_int(row.context_tokens))
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        # An older wire shape can lack derived grouping/help fields. The
        # stored acquisition qualifiers still establish that metrics settled;
        # preserve supported scalars and mark only unavailable values absent.
        row = recover_summary(key, data)
        if row is None:
            return None
        return replace(row, **HISTORICAL_QUALIFIERS, complete=data.get('complete') is True and row.ccost is not None,
                       selected_display_model=data['selected_display_model']
                       if isinstance(data.get('selected_display_model'), str) else '')


def recover_summary(key, value):
    """Decode independently representable scalars without manufacturing zeros."""
    if not isinstance(value, dict) or value.get('session_id', key) != key:
        return None
    title = value.get('title')
    if not isinstance(title, str):
        return None
    model = value.get('model')
    context = historical_int(value.get('context_tokens'))
    return SessionUsageRow(key, title, model if isinstance(model, str) and model else 'N/A',
        value.get('multiple_models') is True, historical_amount(value.get('ccost')),
        historical_int(value.get('prompt_count')), complete=False,
        duration_ms=historical_int(value.get('duration_ms')),
        archived=value.get('archived') is True, last_activity_ms=historical_int(value.get('last_activity_ms'), 1),
        activity_latest_ms=historical_int(value.get('activity_latest_ms'), 1),
        prompt_started_ms=historical_int(value.get('prompt_started_ms'), 1),
        context_tokens=context, context_qualified=False,
        context_detail=(value['context_detail'] if context is not None and isinstance(value.get('context_detail'), str)
                        else 'Session context unavailable.'),
        effort=value['effort'] if isinstance(value.get('effort'), str) else 'N/A',
        effort_qualified=False, model_pending=not model,
        empty_history=value.get('empty_history') is True)


def retain_pending_metrics(row, previous):
    """Display-only last-good fields; pending qualification still blocks sorting."""
    if previous is None:
        return row
    fields = {}
    if not row.context_qualified and row.context_tokens is None:
        fields.update(context_tokens=previous.context_tokens,
            context_detail="Previous same-session Ctx; source acquisition pending.")
    if row.model_pending and row.model == "N/A":
        for name in ("model", "multiple_models", "contributor_models", "main_models", "subagent_models"):
            fields[name] = getattr(previous, name)
    if not row.contributor_models_complete and previous.has_model_details:
        fields["has_model_details"] = True
        if row.linked_agent_count < previous.linked_agent_count:
            fields["linked_agent_count"] = previous.linked_agent_count
            fields["subagent_models"] = previous.subagent_models
    if (row.effort_pending or not row.effort_qualified) and row.effort_key is None:
        for name in ("effort", "effort_key", "effort_contributors", "effort_details_complete"):
            fields[name] = getattr(previous, name)
    return replace(row, **fields)


def retain_readable_fields(new, old):
    if old is None:
        return new
    retain = ('prompt_count', 'duration_ms', 'context_tokens')
    if not new.activity_qualified:
        retain += ('last_activity_ms', 'activity_latest_ms', 'prompt_started_ms')
    fields = {name: getattr(old, name) for name in retain
              if getattr(new, name) is None and getattr(old, name) is not None}
    if new.ccost is None and old.ccost is not None:
        fields.update({name: getattr(old, name) for name in (
            'ccost', 'main_ccost', 'subagent_ccost', 'cost_groups', 'ccost_unavailable')})
    if new.model == 'N/A' and old.model != 'N/A':
        fields.update({name: getattr(old, name) for name in (
            'model', 'multiple_models', 'contributor_models', 'main_models', 'subagent_models',
            'has_model_details', 'selected_display_model')})
    if new.effort == 'N/A' and old.effort != 'N/A':
        fields.update(effort=old.effort, effort_key=old.effort_key, effort_contributors=old.effort_contributors)
    if 'context_tokens' in fields:
        fields.update(context_detail=old.context_detail, context_qualified=False)
    return replace(new, **fields) if fields else new


def _display_row(key, data, *, provisional=False):
    try:
        row = decode_summary(data, provisional=provisional)
        return row if row.session_id == key else None
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        return recover_summary(key, data)


def settled_metric_states(row):
    known = dict(
        activity=historical_int(row.last_activity_ms, 1) is not None or
                 historical_int(row.prompt_started_ms, 1) is not None,
        model=bool(row.model not in (None, '', 'N/A') or row.selected_display_model),
        effort=row.effort_key is not None,
        # Preserve a positive known subtotal of a partial valuation. A zero
        # subtotal with incomplete coverage says nothing about the whole cost.
        ccost=row.ccost is not None and (row.complete or row.ccost > 0),
        prompts=row.prompt_count is not None,
        duration=row.duration_ms is not None,
        ctx=row.context_tokens is not None,
    )
    absences = {key: EMPTY_HISTORY if row.empty_history and key in ('activity', 'model', 'ctx')
                else SETTLED_UNAVAILABLE for key, present in known.items() if not present}
    return {key: 'ready' if present else 'unavailable' for key, present in known.items()}, absences


def cached_page(archive, *, token, offset, sort, direction, period, navigation, now, zone, unit, query=''):
    """One committed snapshot for ready rows, Live overlays and period coverage."""
    window = catalog_window(period, zone, now)
    try:
        total, offset, facts, live, cached, runtime, pending = archive.storage.sessions_page(
            offset=offset, size=PAGE_SIZE, sort=sort, direction=direction, start_ms=window.start_ms,
            end_ms=window.end_ms, run=archive.run, finish_cutoff=now - TERMINAL_HIGHLIGHT_MS + 1,
            query=query)
    except (sqlite3.Error, OSError):
        total, offset, facts, live, cached, runtime, pending = 0, 0, (), (), None, ('cache_recovering', False), (False, 0)
    shown = []
    for key, payload, running_since, terminal_at, saved in live:
        data = json.loads(payload)
        outcome = data.pop('terminal_outcome', None)
        finalization = data.pop('finalization', None)
        ongoing = data.pop('ongoing', None)
        terminal_until = terminal_at + TERMINAL_HIGHLIGHT_MS if terminal_at is not None else None
        recent = terminal_until is not None and now < terminal_until
        row = _display_row(key, data, provisional=running_since is not None or finalization is not None)
        if row is not None:
            shown.append((replace(row, running=running_since is not None), bool(saved),
                           outcome if recent else None, finalization, recent,
                            ongoing if running_since is not None else None, terminal_until))
    for key, fact in facts:
        row = historical_row(key, fact.value.get('row'))
        if row is not None:
            shown.append((row, True, None, None, False, None, None))
    view = session_view(tuple(entry[0] for entry in shown), zone, unit)
    for value, (row, saved, outcome, finalization, recent, ongoing, terminal_until) in zip(view['session_usage'], shown):
        value['indexed'] = saved
        value['has_summary'] = saved
        value['new_arrival'] = False
        value['catalog_activity_ms'] = None
        value['activity_state'] = 'ready' if row.running or row.last_activity_ms is not None else 'unavailable'
        value['metric_state'] = 'pending' if finalization or row.running and not saved else 'ready'
        value['metric_states'] = dict.fromkeys(('model', 'effort', 'ccost', 'prompts', 'duration', 'ctx'),
                                                value['metric_state'])
        if outcome:
            value['terminal_status'] = outcome
            value['terminal_until_ms'] = terminal_until
        if ongoing is not None:
            value['ongoing'] = ongoing
        if finalization and (not recent or finalization == 'unavailable'):
            value['finalization_status'] = finalization
        if row.running or finalization:
            known_state = 'retained' if finalization else 'ready'
            for key, known in (
                ('model', not row.model_pending and row.model != 'N/A'), ('effort', row.effort_key is not None),
                ('prompts', row.prompt_count is not None),
                ('duration', row.duration_ms is not None), ('ctx', row.context_tokens is not None),
            ):
                value['metric_states'][key] = known_state if known else 'pending'
            value['metric_states']['ccost'] = ('retained' if row.ccost_retained else 'ready' if row.ccost is not None else
                'unavailable' if row.ccost_unavailable else 'pending')
        elif saved:
            states, absences = settled_metric_states(row)
            value['metric_authority'] = 'settled_history'
            value['metric_states'] = states
            if absences:
                value['metric_absences'] = absences
    state, terminal = runtime or ('loading', False)
    complete, unavailable = pending
    progress = dict(cached=cached, complete=state == 'observed' and complete and not terminal,
                    remaining=None, unavailable=unavailable,
                    recovering=state in ('source_unavailable', 'cache_recovering') and not terminal,
                    terminal=bool(terminal))
    return dict(cache_first=True, cache_events=archive.storage.notify_sessions is not None,
                token=token or uuid4().hex, epoch=archive.run, offset=offset, total=total,
                size=PAGE_SIZE, page_reused=True, retained_order=False,
                membership_pending=not progress['complete'] or bool(unavailable), candidate_navigation=True,
                order_state='verified', state='observed', period=period, sort=sort, direction=direction,
                pending_sort=False, indexed=cached, navigation=navigation, history_progress=progress,
                view=view, source=dict(identity='shared-history'))


def session_view(rows, zone, unit):
    report = ReportProjection(ReportKind.SESSIONS, 'Sessions', 'OpenCode', (), session_usage=rows)
    return project(report, zone, unit).to_json()
