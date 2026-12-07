"""Source-neutral Watch projections and observation state."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Mapping

from src.reports.models import AccountsQuotasProjection, PromptProjection
from src.analysis.token_mix import TokenMix
from src.analysis.valuation import ComparisonCost
from src.analysis.context import PriceWarningSeverity
from src.analysis.daily_usage import DailyUsage
from src.domain.models import OngoingStatus

if TYPE_CHECKING:
    from src.application.quota_ccost import CapacityOffer


@dataclass(frozen=True, slots=True)
class SkillObservation:
    """A confirmed loaded skill and directly evidenced failed physical calls."""
    skill_id: str
    failed_count: int = 0


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """Evidenced physical calls grouped by tool name and terminal outcome."""
    tool_name: str
    outcome: str
    count: int


@dataclass(frozen=True, slots=True)
class ShellTiming:
    """Running-only source anchors and qualified historical summary, never input."""
    anchor: str = ""
    timeout_ms: int | float | None = None
    estimated_duration_ms: int | None = None
    sample_count: int = 0


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    """Bounded, privacy-filtered source input; never raw tool data or output."""
    identity: str
    revision: str
    text: str
    qualification: str
    kind: str = ""
    started_at_ms: int = 0
    mode: str = "foreground"
    shell_timing: ShellTiming | None = None
    visibility_start_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ToolFailure:
    """One physical failed call; reason is fixed safe vocabulary, not native prose."""
    tool_name: str
    invocation: ToolInvocation
    reason: str = "Failure reason unavailable"


@dataclass(frozen=True, slots=True)
class ToolObservation:
    tool_count: int = 0
    todo_completed: int = 0
    todo_total: int = 0
    active_todo: str = ""
    tool_counts: tuple[tuple[str, int], ...] = ()
    failed_count: int = 0
    running_tool: str = ""
    running_ms: int = 0
    background_kinds: tuple[str, ...] = ()
    background_ms: int = 0
    skills: tuple[SkillObservation, ...] = ()
    tool_outcomes: tuple[ToolOutcome, ...] = ()
    running_invocation: ToolInvocation | None = None
    background_invocation: ToolInvocation | None = None
    running_invocations: tuple[ToolInvocation, ...] = ()
    background_invocations: tuple[ToolInvocation, ...] = ()
    running_invocation_count: int = 0
    background_invocation_count: int = 0
    failed_invocations: tuple[ToolFailure, ...] = ()
    # Pending means only prior UI membership may survive, never prior input.
    detail_state: str = "observed"
    running_starts: tuple[int, ...] = ()

    @property
    def cancelled_count(self) -> int:
        return sum(item.count for item in self.tool_outcomes if item.outcome == "cancelled")

    @property
    def failed_or_cancelled_count(self) -> int:
        return self.failed_count + self.cancelled_count

    @property
    def has_open_todo(self) -> bool:
        return self.todo_total > 0 and self.todo_completed < self.todo_total

    @property
    def has_status_row(self) -> bool:
        return bool(self.running_tool) or bool(self.background_kinds) or self.has_open_todo


@dataclass(frozen=True, slots=True)
class WatchRow:
    session_id: str
    session_title: str
    prompt: PromptProjection
    marker: str = ""
    tool: ToolObservation | None = None
    is_latest_session_event: bool = True
    # Header/order time: latest start when active/scoped, latest end in global history.
    session_latest_ms: int = 0
    # A startup historical representative of a session completed before Watch.
    earlier: bool = False
    # Global grouping only: running or the tracker's existing finite recent window.
    session_active: bool = False

    @property
    def next_context_warning(self) -> str:
        """Return the Watch-active warning for this session event only.

        Watch warnings are current session guidance, not historical annotations.
        A newer prompt/compaction therefore suppresses warnings on older rows.
        When Watch has a concrete live context value, its warning state is
        authoritative even when that state is empty after context shrinks.
        """
        if not self.is_latest_session_event:
            return ""
        if self.prompt.watch_next_context_tokens is not None:
            return self.prompt.watch_next_context_warning
        return self.prompt.watch_next_context_warning or self.prompt.next_context_warning

    @property
    def next_context_warning_severity(self) -> PriceWarningSeverity:
        """Select structured severity with the same live/expiry rules as text."""
        if not self.is_latest_session_event:
            return PriceWarningSeverity.NONE
        if self.prompt.watch_next_context_tokens is not None or self.prompt.watch_next_context_warning:
            return self.prompt.watch_next_context_warning_severity
        return self.prompt.next_context_warning_severity


@dataclass(frozen=True, slots=True)
class WatchSessionSubtotal:
    """CCost of the selected Watch rows in one displayed session block."""
    ccost: Decimal = Decimal(0)
    unresolved_cost: bool = False


@dataclass(frozen=True, slots=True)
class WatchCard:
    session_id: str
    title: str
    focal_id: str
    rows: tuple[WatchRow, ...]
    state: str = "loading"
    session_context: object = None
    session_cost: object = None
    session_cost_state: str = "loading"
    observed_at_ms: int | None = None
    context_handoff: tuple[str, int] | None = None
    activity_scope: str = ""
    invocation_verified: bool | None = None
    session_duration_ms: int | None = None
    ongoing: OngoingStatus | None = None
    terminal_status: str | None = None
    terminal_until_ms: int | None = None
    activity_order_ms: int | None = None
    activity_order_origin: str | None = None
    pending_capture: bool = False


@dataclass(frozen=True, slots=True)
class SessionPreview:
    """Catalog facts only; no prompt identity, lifecycle or next-context claim."""
    session_id: str
    title: str
    activity_ms: int | None = None
    activity_origin: str = "catalog"
    total_ccost: Decimal | None = None
    complete: bool = False
    hydration_state: str = "queued"
    hydration_reason: str = ""
    total_state: str = "pending"
    empty_history: bool = False


@dataclass(frozen=True, slots=True)
class RunningPrompts:
    """One coherent canonical running population, never visible-card totals."""
    count: int | None = None
    ccost: Decimal | None = None
    duration_ms: int | None = None
    complete: bool = False
    unresolved_cost: bool = True
    cost_estimated: bool = False
    state: str = "loading"


@dataclass(frozen=True, slots=True)
class WatchProjection:
    title: str
    source_label: str
    rows: tuple[WatchRow, ...]
    source_warnings: tuple[str, ...] = ()
    quota: AccountsQuotasProjection | None = None
    quota_stale: bool = False
    active_count: int = 0
    status: str = ""
    status_active: bool = False
    now_ms: int = 0
    watch_started_at_ms: int = 0
    session_warnings: Mapping[str, str] | None = None
    recent_model_notice: str = ""
    quota_recovering_accounts: tuple[tuple[str, str, str], ...] = ()
    token_mix: TokenMix = field(default_factory=TokenMix)  # priceable requests only
    run_total: TokenMix = field(default_factory=TokenMix)  # every observed run request
    today_total: ComparisonCost = field(default_factory=ComparisonCost)
    today_label: str = "Today"  # local `YYYY-MM-DD` from midnight until 03:00
    today_pending: bool = False
    recent_promotion_notices: tuple[str, ...] = ()
    session_subtotals: Mapping[str, WatchSessionSubtotal] = field(default_factory=dict)
    recent_model_notice_highlight_spans: tuple[tuple[int, int], ...] = ()
    active_cards: tuple[WatchCard, ...] = ()
    history_cards: tuple[WatchCard, ...] = ()
    recent_finished_cards: tuple[WatchCard, ...] = ()
    earlier_previews: tuple[SessionPreview, ...] = ()
    earlier_cards: tuple[WatchCard, ...] = ()
    cards_state: str | None = None
    history_state: str = "loading"
    history_scope: str = ""
    history_epoch: int = 0
    history_catalog_revision: int = 0
    history_verified_at_ms: int | None = None
    history_checked: int = 0
    history_total: int = 0
    history_cause: str = ""
    daily_usage: DailyUsage | None = None
    daily_state: str = "loading"
    running: RunningPrompts = field(default_factory=RunningPrompts)
    quota_capacity_offers: Mapping[str, CapacityOffer] = field(default_factory=dict)
    model_quota_comparisons: Mapping[str, dict] = field(default_factory=dict)
