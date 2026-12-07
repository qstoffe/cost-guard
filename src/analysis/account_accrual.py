"""Reconcile account evidence acquired before and after a root settles."""
from dataclasses import replace

from .period_ccost import reconcile_usage
from .valuation import physical_usage_key


def has_accrued_usage(entry):
    return entry.completed_at_ms > 0 and (
        entry.tokens.total > 0 or entry.reported_cost_currency == 'USD' and entry.reported_cost > 0)


def request_message(entry):
    return entry.source_instance, entry.session_id, entry.message_id


def reconcile_accrual(previous, current, *, settled=False):
    """Keep observed usage through telemetry gaps; prefer the current request clock."""
    earlier = {key: entry for entry in previous if (key := physical_usage_key(entry)) is not None}
    stepped = {request_message(entry) for entries in (previous, current) for entry in entries
               if entry.message_id and entry.step_part_id is not None}
    result = []
    for entry in current:
        old = earlier.pop(physical_usage_key(entry), None)
        if old is not None and (old.model, old.account_ref) == (entry.model, entry.account_ref):
            entry = reconcile_usage(old, entry)
            if not settled and entry.request_in_progress and not old.request_in_progress:
                entry = replace(entry, completed_at_ms=old.completed_at_ms, request_in_progress=False)
            if entry.reported_cost_currency is None and old.reported_cost_currency is not None:
                entry = replace(entry, reported_cost=old.reported_cost,
                                reported_cost_currency=old.reported_cost_currency,
                                cost_disposition=old.cost_disposition)
        result.append(entry)
    if settled:
        # A complete capture is authoritative for membership and clocks.
        return tuple(result)
    result.extend(entry for entry in previous if physical_usage_key(entry) is None)
    result.extend(earlier.values())
    return tuple(entry for entry in result if entry.step_part_id is not None or request_message(entry) not in stepped)
