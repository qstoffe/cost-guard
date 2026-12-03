"""Web history membership and prompt-card lifecycle; no CLI retention changes."""
from bisect import bisect_right
from dataclasses import dataclass, field, replace

from .invocation import invocation_scope
from .models import WatchCard, WatchRow
from .source_status import SourceStatus
from .session_costs import SessionCostState
from .history_publication import HistoryPublication
from .recent_finished import RecentFinished
from .card_workers import CardRequest
from src.cache.session_projection import TERMINAL_HIGHLIGHT_MS
from src.domain.models import ONGOING_EVIDENCE_GRACE_MS
from src.sources.errors import SourceConcurrentChangeError, SourceDataError, SourceError
from src.reports.session_history import retain_unverified_row, unverified_refresh
from src.reports.watch_context import retain_session_context
from src.reports.watch_capture import running_context_rows
from .tools import RUNNING_VISIBLE_AFTER_MS, without_live_activity
from src.analysis.duration import accumulated_duration
from src.analysis.metric_evidence import empty_history

PREVIEW_SLOW_MS = 30_000


@dataclass(slots=True)
class CardSession:
    root: object
    revision: object
    generation: int
    capture: object = None
    snapshot: object = None
    tools: dict = field(default_factory=dict)
    terminals: dict = field(default_factory=dict)
    live_prompt: tuple[str, int] | None = None
    live_observed_ms: int = 0
    terminal_highlight: tuple[str, int, str] | None = None
    admission_order: int = 0
    state: str = "loading"
    latest_ms: int | None = None
    finished_ms: int = 0
    refresh_requested: bool = True
    source_status: SourceStatus = field(default_factory=SourceStatus)
    cost: SessionCostState = field(default_factory=SessionCostState)
    verified_generation: int = 0
    failure_code: str = ""
    history_status: SourceStatus = field(default_factory=SourceStatus)
    batchable: bool = True
    retry_on_tick: bool = False
    last_context: object = None
    inspect_recent: bool = False
    invocation_generation: int = 0
    failures: int = 0
    retry_at_ms: int = 0
    admitted_at_ms: int | None = None
    terminal_failure: bool = False
    admitted_generation: int = 0
    awaiting_invocation_revision: bool = False


class WatchCards:
    def __init__(self, workers, recent_seconds=30, on_duration=None, monotonic=None, costs=None, guidance=None,
                 started_at_ms=0):
        self.workers = workers
        self.costs = costs
        self.guidance = guidance
        self.recent_ms = int(recent_seconds * 1000)
        self.sessions = {}
        self.active_candidates = frozenset()
        self.generation = 0
        self.turn = 0
        self.on_duration = on_duration
        self.monotonic = monotonic
        self.history = HistoryPublication()
        self.recent = RecentFinished()
        self.started_at_ms = started_at_ms
        self.catalogued = False
        self.source_identity = frozenset()
        self.source_epoch = None
        self.catalog_revision = 0
        self.evidence_revision = 0
        self.completion_paused = False
        self.preview_ids = None  # None preserves the independent certified-history consumer.

    def catalog(self, observation):
        identity = frozenset((root.provenance.source_type, root.provenance.source_generation,
            root.provenance.source_instance) for root in observation.roots)
        if (identity and self.source_identity and identity != self.source_identity or
                self.catalogued and self.source_epoch != observation.source_epoch):
            self.sessions.clear()
            self.history = HistoryPublication()
            self.recent = RecentFinished()
        if identity:
            self.source_identity = identity
        self.source_epoch = observation.source_epoch
        previous = (self.active_candidates, {key: entry.revision for key, entry in self.sessions.items()})
        self.active_candidates = observation.active_candidates | observation.live_candidates
        roots = {root.session_id: root for root in observation.roots}
        if previous != (self.active_candidates, {key: observation.revisions.get(key) for key in roots}):
            self.catalog_revision += 1
        for key in set(self.sessions) - roots.keys():
            del self.sessions[key]
        for key, root in roots.items():
            revision = observation.revisions.get(key)
            entry = self.sessions.get(key)
            if entry is None or entry.root.provenance != root.provenance:
                self.generation += 1
                self.sessions[key] = CardSession(root, revision, self.generation)
                self.sessions[key].inspect_recent = self.catalogued
                if self.monotonic is not None:
                    self.sessions[key].source_status = SourceStatus(self.monotonic)
                    self.sessions[key].history_status = SourceStatus(self.monotonic)
            else:
                entry.root = root
                if entry.revision != revision or (key in previous[0]) != (key in self.active_candidates):
                    self.generation += 1
                    entry.revision, entry.generation = revision, self.generation
                    # The worker can bracket a newer source revision before the
                    # Live catalog sees it. The next catalog change may confirm
                    # that exact invocation evidence before the next card read.
                    if (entry.awaiting_invocation_revision and revision == entry.snapshot.source_revision
                            and entry.source_status.failed_at is None):
                        entry.invocation_generation = entry.generation
                    entry.awaiting_invocation_revision = False
                    # Keep visible history and its coherent metrics during refresh.
                    # Evicted captures still need fresh ranking before selection.
                    if entry.capture is None:
                        entry.latest_ms = None
                    entry.refresh_requested = True
                    entry.inspect_recent = True
                    if entry.terminal_failure:
                        entry.source_status.clear()
                    entry.terminal_failure = False
                    entry.retry_at_ms = entry.failures = 0
                elif (entry.live_prompt is not None
                      or entry.capture is not None and any(
                          row.in_progress or row.execution_unverified for row in entry.capture.rows)
                      or entry.source_status.failed_at is not None or entry.history_status.failed_at is not None):
                    entry.refresh_requested = True
        self.catalogued = True

    def accept(self, result, now_ms):
        entry = self.sessions.get(result.session_id)
        if entry is None:
            return
        late = entry.generation != result.generation
        if late and (result.phase != "rows" or result.generation != entry.admitted_generation):
            return
        if (entry.capture is not None and result.captured_at_ms is not None
                and result.captured_at_ms < entry.capture.observed_at_ms):
            return
        if result.phase == 'replay':
            entry.batchable = entry.batchable and not result.value
            entry.refresh_requested = True
            entry.retry_on_tick = True
            return  # An acquisition scheduling cancellation is not a source failure.
        if result.phase == "rows":
            capture, tools, snapshot = result.value
            source_rows = capture.rows
            if (capture.session_id != entry.root.session_id or (snapshot is not None and
                    (snapshot.root.session_id != entry.root.session_id
                     or snapshot.root.provenance != entry.root.provenance
                     or capture.source_epoch != self.source_epoch))):
                entry.refresh_requested = entry.retry_on_tick = True
                return
            revision_matches = snapshot is None or snapshot.source_revision == entry.revision
            if late and (snapshot is None or not capture.authoritative or not revision_matches):
                return
            if entry.capture is not None and capture.observed_at_ms < entry.capture.observed_at_ms:
                return
            previous = {row.event_id: row for row in entry.capture.rows} if entry.capture else {}
            if unverified_refresh(entry.snapshot, snapshot):
                capture = replace(capture, rows=tuple(retain_unverified_row(previous.get(row.event_id), row)
                    for row in capture.rows))
            if capture.retained and not capture.authoritative:
                current_rows = {row.event_id: row for row in capture.rows}
                current_rows.update((key, row) for key, row in previous.items() if key not in capture.observed_ids)
                capture = replace(capture, rows=tuple(sorted(current_rows.values(), key=lambda row: (row.at_ms, row.event_id))))
            elif capture.authoritative:
                current_rows = {row.event_id: row for row in capture.rows}
                for key, old in previous.items():
                    row = current_rows.get(key)
                    if row is None and (old.in_progress or key in entry.terminals or not capture.rows):
                        # Complete analysis reclassified the prompt; retain its
                        # observed history, not a made-up successful outcome.
                        current_rows[key] = (replace(old, in_progress=False,
                            duration_ms=max(old.duration_ms or 0, now_ms - old.at_ms),
                            completed_at_ms=None, completed_successfully=False,
                            aborted=False, watch_error=False, abort_reason="",
                            abort_at_ms=0, ended_after_tool_calls=False, running_cost_warning=False,
                            background_kinds=(), background_started_ms=0, background_only=False)
                            if old.in_progress else old)
                    elif row is not None and not row.in_progress and not row.execution_unverified and row.completed_at_ms is None and not old.in_progress:
                        current_rows[key] = replace(row, duration_ms=old.duration_ms)
                capture = replace(capture, rows=tuple(sorted(current_rows.values(), key=lambda row: (row.at_ms, row.event_id))),
                    latest_ms=capture.latest_ms or entry.latest_ms or 0)
            current = {row.event_id: row for row in capture.rows}
            for key, old in previous.items():
                row = current.get(key)
                # Internal retention includes errors and unverified endings.
                if old.in_progress and row is not None and not row.in_progress:
                    entry.terminals[key] = now_ms
                if row is not None and row.in_progress:
                    entry.terminals.pop(key, None)
            self._observe_lifecycle(entry, capture, snapshot)
            newly_running = [row for key, row in current.items() if row.in_progress and key not in previous]
            for row in newly_running:
                for key in tuple(entry.terminals):
                    old = current.get(key)
                    if old is not None and ((key in previous and not previous[key].in_progress)
                            or (old.completed_at_ms is not None and old.completed_at_ms <= row.at_ms)):
                        entry.terminals.pop(key, None)
            entry.cost.observe(capture.cost_snapshot)
            context = retain_session_context(capture.context, entry.last_context,
                snapshot if capture.authoritative else None)
            if context is not None:
                entry.last_context = context
            if (not capture.authoritative and entry.capture is not None
                    and revision_matches and entry.verified_generation == entry.generation):
                capture = replace(capture, duration_intervals=entry.capture.duration_intervals)
            capture = replace(capture, context=context,
                rows=running_context_rows(capture.rows, context, capture.context_comparable_ids))
            entry.capture, entry.tools, entry.snapshot = replace(capture, cost_snapshot=None), dict(tools), snapshot
            # Tools are sanitized from the fresh snapshot, independently of the
            # union used for historical accounting. Missing old history is not a
            # reason to hide a currently verified physical call's safe input.
            entry.invocation_generation = entry.generation if capture.authoritative and revision_matches else 0
            entry.awaiting_invocation_revision = capture.authoritative and not revision_matches
            entry.latest_ms = capture.latest_ms
            representative = capture.history_row
            entry.finished_ms = (representative.completed_at_ms or 0) if representative else 0
            entry.state = "partial" if capture.retained else "observed"
            if capture.authoritative and revision_matches:
                entry.source_status.clear()
                entry.verified_generation = entry.generation
                if late:
                    entry.refresh_requested = False
                entry.retry_on_tick = False
                entry.retry_at_ms = entry.failures = 0
                entry.terminal_failure = False
                self.evidence_revision += 1
                entry.history_status.clear()
                entry.failure_code = ""
                entry.inspect_recent = False
                self.recent.observe(self, entry, source_rows, now_ms)
            else:
                entry.verified_generation = 0
                entry.refresh_requested = True
                entry.retry_on_tick = True
                error = (SourceDataError("History tree is incomplete") if revision_matches else
                    SourceConcurrentChangeError("History revision changed during capture"))
                entry.history_status.fail(error)
                entry.failure_code = str(error.code)
                self._backoff(entry, now_ms)
        else:
            entry.source_status.fail(result.value)
            entry.awaiting_invocation_revision = False
            entry.failure_code = str(getattr(result.value, "code", "unknown_source_failure"))
            entry.refresh_requested = True
            entry.retry_on_tick = True
            entry.terminal_failure = isinstance(result.value, SourceError) and result.value.terminal
            self._backoff(entry, now_ms)

    @staticmethod
    def _backoff(entry, now_ms):
        entry.failures += 1
        entry.retry_at_ms = now_ms + min(120_000, 5_000 * 2 ** min(5, entry.failures - 1))

    @staticmethod
    def _observe_lifecycle(entry, capture, snapshot):
        if not capture.authoritative:
            return
        if capture.catalog_prompt is not None:
            entry.live_prompt = capture.catalog_prompt
            entry.live_observed_ms = capture.observed_at_ms
            entry.terminal_highlight = None
        elif entry.live_prompt is not None:
            key, started = entry.live_prompt
            ended = capture.catalog_prompt_ends.get((started, key))
            if ended is not None and ended.outcome in ('completed', 'aborted'):
                entry.terminal_highlight = key, capture.observed_at_ms, ended.outcome
            elif (snapshot is not None and snapshot.continuations is None
                  and capture.observed_at_ms - entry.live_observed_ms < ONGOING_EVIDENCE_GRACE_MS):
                # The previous assignment is still under observation, but a
                # failed registry read cannot renew its badge or prove an end.
                return
            entry.live_prompt = None

    @staticmethod
    def _terminal_highlight(entry, now_ms):
        highlight = entry.terminal_highlight
        return highlight if highlight and 0 <= now_ms - highlight[1] < TERMINAL_HIGHLIGHT_MS else None

    def _focals(self, entry, now_ms):
        if entry.capture is None:
            return ()
        focal = entry.live_prompt[0] if entry.live_prompt else None
        highlight = self._terminal_highlight(entry, now_ms)
        running = [row for row in entry.capture.rows
                   if row.event_id == focal or row.in_progress or row.execution_unverified]
        recent = [row for row in entry.capture.rows if row.event_id != focal and not row.in_progress and not row.execution_unverified and
            (highlight and row.event_id == highlight[0] or row.event_id in entry.terminals and
             0 <= now_ms - entry.terminals[row.event_id] < self.recent_ms)]
        return tuple(running + recent)

    def historical_ids(self, now_ms):
        return tuple(card.session_id for card in self.history.project(self, now_ms))

    def preview_cards(self, now_ms):
        """Representatives and last-good same-source facts for the small shortlist."""
        cards = []
        for key in self.preview_ids or ():
            entry = self.sessions.get(key)
            if (entry is None or entry.capture is None or entry.capture.history_row is None
                    or self._focals(entry, now_ms)):
                continue
            card = self._card(entry, None, now_ms)
            if (card.state == "observed" and (entry.verified_generation != entry.generation
                    or entry.source_status.failed_at is not None)):
                card = replace(card, state="refreshing", observed_at_ms=None, invocation_verified=False)
            cards.append(replace(card, title=entry.root.title or key))
        return tuple(cards)

    def preview_status(self, key, now_ms):
        entry = self.sessions.get(key)
        if entry is None:
            return "unknown", "card_scope_unavailable"
        if entry.terminal_failure:
            return "unavailable", entry.failure_code
        if key in self.workers.jobs:
            slow = entry.admitted_at_ms is not None and now_ms - entry.admitted_at_ms >= PREVIEW_SLOW_MS
            return ("waiting" if slow else "reading"), "capture_in_progress"
        if entry.retry_on_tick:
            return "retrying", entry.failure_code or "capture_replay"
        if entry.verified_generation == entry.generation and entry.capture is not None:
            return ("ready", "") if entry.capture.history_row is not None else ("unknown", "no_representative_prompt")
        return "queued", "waiting_for_card_slot"

    def preview_empty_history(self, key):
        entry = self.sessions.get(key)
        return bool(entry is not None and key not in self.active_candidates
            and entry.verified_generation == entry.generation and entry.capture is not None
            and entry.capture.authoritative and not entry.capture.retained
            and entry.source_status.failed_at is None
            and entry.snapshot is not None and entry.snapshot.source_revision == entry.revision
            and empty_history(entry.snapshot))

    def _ranked_ids(self, now_ms):
        # Unknown-ended history sorts before known finishes and fills spare slots;
        # neither source receipt nor start time is passed off as a finish clock.
        eligible = [(entry.finished_ms, key) for key, entry in self.sessions.items()
            if entry.latest_ms and not self._focals(entry, now_ms)]
        return tuple(key for _, key in sorted(eligible, key=lambda pair: (-pair[0], pair[1]))[:5])

    def tick(self, now_ms, *, completed_only=False):
        previous_evidence = self.evidence_revision
        results = self.workers.drain()
        for result in results:
            if result.phase == "timing":
                if self.on_duration is not None:
                    self.on_duration(result.value)
            else:
                self.accept(result, now_ms)
        if not completed_only:
            self._tick_costs(now_ms)
            if self.guidance is not None:
                self.guidance.tick(self, now_ms)
            for entry in self.sessions.values():
                entry.terminals = {key: seen for key, seen in entry.terminals.items()
                    if 0 <= now_ms - seen < self.recent_ms}
        historical = set(self._ranked_ids(now_ms)) | set(self.preview_ids or ())
        preview_order = {key: index for index, key in enumerate(self.preview_ids or ())}
        active, history = [], []
        for key, entry in self.sessions.items():
            busy = bool(self._focals(entry, now_ms)) or (key in self.active_candidates
                and entry.verified_generation != entry.generation)
            unverified = entry.verified_generation != entry.generation or entry.source_status.failed_at is not None
            due = entry.refresh_requested or (key in historical and entry.capture is None)
            needed = busy or unverified or key in historical
            if self.preview_ids is not None:
                needed = busy or entry.inspect_recent or key in historical
            if (due and needed and not entry.terminal_failure and now_ms >= entry.retry_at_ms
                    and key not in self.workers.jobs
                    and (not completed_only or not entry.retry_on_tick)):
                (active if busy else history).append((entry.admission_order, key, entry))
        active.sort(key=lambda item: (item[0], item[1]))
        # Metadata is an admission hint only, never a finish bound/proof.
        history.sort(key=lambda item: (item[1] not in preview_order, not item[2].inspect_recent,
            item[0], preview_order.get(item[1], len(preview_order)),
            -(item[2].root.updated_at_ms or 0), item[1]))
        planned = []
        admission_turns = {}
        history_limit = getattr(self.workers, 'history_limit', self.workers.limit)
        history_slots = history_limit - len(getattr(self.workers, 'history_jobs', ()))
        # A fault/churn/replay-only completion round waits for normal cadence.
        # Healthy siblings may still refill, but failed roots never hot-retry.
        if not completed_only:
            self.completion_paused = False
        elif any(result.phase != 'timing' for result in results):
            self.completion_paused = self.evidence_revision == previous_evidence
        admit = not self.completion_paused
        while admit and (active or history or (self.guidance is not None and self.guidance.pending)) and len(self.workers.jobs) + len(planned) < self.workers.limit:
            if history_slots <= 0 and not active:
                break
            # Reserve recurring admission for history even with 100 busy roots.
            history_turn = not active or self.turn % 4 == 3
            if (history_slots > 0 and self.guidance is not None and self.guidance.pending and
                    (self.guidance.active_demand or (history_turn and
                    (not history or self.guidance.admission_order <= history[0][0])))):
                if self.guidance.admit(now_ms):
                    self.turn += 1
                    self.guidance.admission_order = self.turn
                    history_slots -= 1
                    continue
            if not active and not history:
                break
            candidates = history if history and history_slots > 0 and (not active or self.turn % 4 == 3) else active
            historical_request = candidates is history
            # Keep one deep-history turn even during sustained shortlist churn.
            # Slots remain bounded; no all-root job queue or second reader.
            index = min(range(len(history)), key=lambda i: (history[i][0], history[i][1])) if (
                historical_request and self.turn % 16 == 15) else 0
            _, _, entry = candidates.pop(index)
            planned.append(CardRequest(entry.root, entry.generation, entry.snapshot,
                tuple(row.event_id for row in self._focals(entry, now_ms)), historical_request,
                entry.batchable and entry.root.session_id not in preview_order))
            history_slots -= historical_request
            self.turn += 1
            admission_turns[entry.root.session_id] = self.turn
        submit_many = getattr(self.workers, 'submit_many', None)
        accepted = ()
        if planned:
            accepted = (submit_many(planned, now_ms) if callable(submit_many) else
                tuple(request.root.session_id for request in planned if self.workers.submit(request.root,
                    request.generation, now_ms, request.previous, request.focal_ids)))
        for request in planned:
            if request.root.session_id in accepted:
                entry = self.sessions[request.root.session_id]
                entry.refresh_requested = False
                entry.admitted_at_ms = now_ms
                entry.admitted_generation = request.generation
                # Revisions and rejected results must not reset queue position:
                # otherwise changing early IDs can starve a stopped running card.
                entry.admission_order = admission_turns[request.root.session_id]
        # Retain full source captures only for cards that can currently appear.
        historical |= self.recent.entries.keys()
        for key, entry in self.sessions.items():
            if key not in historical and not self._focals(entry, now_ms):
                entry.snapshot = None
                if key not in self.workers.jobs:
                    entry.capture = None
                    entry.cost.evidence = None
                entry.awaiting_invocation_revision = False

    def _tick_costs(self, now_ms):
        if self.costs is None:
            return
        visible = set(self._ranked_ids(now_ms)) | set(self.preview_ids or ()) | self.recent.entries.keys() | {
            key for key, entry in self.sessions.items() if self._focals(entry, now_ms)}
        self.costs.tick({key: entry.cost for key, entry in self.sessions.items()}, visible, now_ms)

    def _card(self, entry, focal, now_ms, *, representative=None):
        capture = entry.capture
        state = entry.source_status.state(retained=capture is not None) or entry.state
        if capture is None:
            return WatchCard(entry.root.session_id, entry.root.title or entry.root.session_id,
                "", (), state=state, session_context=retain_session_context(None, entry.last_context), session_cost=entry.cost.value,
                session_cost_state=entry.cost.status)
        representative = representative or (focal if focal is not None else capture.history_row)
        invocation_verified = (entry.invocation_generation == entry.generation
            and entry.source_status.failed_at is None and state != 'unavailable')
        ongoing = None
        terminal_status = terminal_until_ms = None
        if focal is not None and entry.source_status.failed_at is None:
            if capture.catalog_prompt == (focal.event_id, focal.at_ms):
                ongoing = capture.ongoing
            highlight = self._terminal_highlight(entry, now_ms)
            if ongoing is None and highlight and highlight[0] == focal.event_id and not focal.execution_unverified:
                _, seen, terminal_status = highlight
                terminal_until_ms = seen + TERMINAL_HIGHLIGHT_MS
        rows = (representative,) if representative is not None else ()
        projected = []
        for row in rows:
            observed_ms = capture.observed_at_ms if state in {"retrying", "unavailable"} else now_ms
            duration = (max(row.duration_ms or 0, observed_ms - row.at_ms)
                if row.in_progress and row.event_id in capture.observed_ids else row.duration_ms)
            row = replace(row, duration_ms=duration)
            is_focal = focal is not None and row.event_id == focal.event_id
            marker = ("?" if row.execution_unverified else "▶" if row.in_progress else "!" if row.aborted or row.watch_error else "✓") if is_focal else ""
            tool = entry.tools.get(row.event_id) if is_focal else None
            if tool is not None:
                if not row.in_progress:
                    tool = without_live_activity(tool)
                elapsed = max(0, tool.running_ms - RUNNING_VISIBLE_AFTER_MS + now_ms - capture.observed_at_ms)
                show_running = row.in_progress and elapsed >= RUNNING_VISIBLE_AFTER_MS
                cutoff = now_ms - RUNNING_VISIBLE_AFTER_MS
                details = tuple(detail for detail in tool.running_invocations
                    if (detail.visibility_start_ms or detail.started_at_ms) <= cutoff) if show_running else ()
                visible_count = (bisect_right(tool.running_starts, cutoff) if tool.running_starts
                                 else tool.running_invocation_count) if show_running else 0
                legacy_detail = tool.running_invocation if show_running and not tool.running_invocations else None
                tool = replace(tool, running_tool=tool.running_tool if show_running else "",
                    running_ms=elapsed if show_running else 0,
                    running_invocation=details[0] if details else legacy_detail,
                    running_invocations=details,
                    running_invocation_count=visible_count,
                    running_starts=(),
                    # Canonical fresh lifecycle also includes linked child work,
                    # which need not have a background-registry invocation.
                    background_kinds=row.background_kinds if row.in_progress else (),
                    background_invocation=tool.background_invocation if row.in_progress and len(row.background_kinds) == 1 else None,
                    background_invocations=tool.background_invocations if row.in_progress and row.background_kinds else (),
                    background_invocation_count=tool.background_invocation_count if row.in_progress and row.background_kinds else 0,
                    background_ms=max(0, now_ms - row.background_started_ms)
                        if row.in_progress and row.background_kinds else 0)
                if not invocation_verified or row.execution_unverified:
                    unavailable = (state == "unavailable" or entry.terminal_failure or row.execution_unverified
                        or entry.history_status.state(retained=True) == "unavailable")
                    tool = replace(tool, running_invocation=None, background_invocation=None,
                        running_invocations=(), background_invocations=(), failed_invocations=(),
                        detail_state="invalidated" if unavailable else "pending")
            projected.append(WatchRow(capture.session_id, capture.title, row, marker, tool))
        return WatchCard(capture.session_id, capture.title, focal.event_id if focal else "",
            tuple(projected), state,
            capture.context, entry.cost.value,
            "unavailable" if state == "unavailable" else entry.cost.status,
            observed_at_ms=None if capture.retained else capture.observed_at_ms,
            context_handoff=(dict(capture.context_handoffs).get(focal.event_id)
                if focal is not None and state == 'observed' and not capture.retained
                and entry.verified_generation == entry.generation else None),
            activity_scope=invocation_scope(entry.root.provenance),
            invocation_verified=invocation_verified,
            session_duration_ms=accumulated_duration((start,
                max(duration or 0, now_ms - start) if running and (state == 'observed' or invocation_verified) else duration)
                for start, duration, running in capture.duration_intervals)
                 if capture.duration_intervals and state != 'unavailable' else None,
             ongoing=ongoing, terminal_status=terminal_status, terminal_until_ms=terminal_until_ms)

    def project(self, now_ms):
        active = []
        for key, entry in self.sessions.items():
            focals = self._focals(entry, now_ms)
            for focal in focals:
                active.append((focal.at_ms, key, focal.event_id, self._card(entry, focal, now_ms)))
            if not focals and key in self.active_candidates and entry.verified_generation != entry.generation:
                placeholder = WatchCard(key, entry.root.title or key, "", (), state="loading",
                    session_context=retain_session_context(None, entry.last_context),
                    pending_capture=not entry.terminal_failure)
                active.append((entry.root.created_at_ms, key, "", placeholder))
        history = self.history.project(self, now_ms)
        pending = any(key in self.active_candidates and entry.latest_ms is None for key, entry in self.sessions.items())
        visible = [entry for key, entry in self.sessions.items()
            if key in self.active_candidates or self._focals(entry, now_ms)]
        failed = any(entry.source_status.state(retained=entry.capture is not None) == "unavailable" for entry in visible)
        partial = any(entry.state == "partial" or entry.source_status.failed_at is not None
                      or entry.live_prompt is not None and entry.snapshot is not None
                      and entry.snapshot.continuations is None for entry in visible)
        state = "unavailable" if failed else "loading" if pending else "partial" if partial else "observed"
        return tuple(item[-1] for item in sorted(active, key=lambda item: item[:3])), tuple(history), state
