"""Per-account transient quota reconciliation, independent of source changes."""
from __future__ import annotations

from dataclasses import replace
from typing import Mapping, Sequence

from src.domain import AccountSnapshot, AccountUsageStatus

AccountKey = tuple[str, str, str]
MAX_STALE_MS = 300_000
FRESH_MS = 60_000


def age_accounts(snapshots: Sequence[AccountSnapshot], seen: Mapping[AccountKey, int], *, now_ms: int) -> tuple[AccountSnapshot, ...]:
    """Age visible observations even when no provider completes (e.g. stuck I/O)."""
    result = []
    for item in snapshots:
        age = max(0, now_ms - seen.get(item.key, now_ms))
        period_ended = (item.quota_verification_generation is not None and item.availability == "stale"
                        and any(quota.reset_at_ms is not None and quota.reset_at_ms <= now_ms for quota in item.quotas))
        if (item.quotas or item.billing) and (age > MAX_STALE_MS or period_ended):
            item = replace(item, quotas=(), billing=(), availability="unavailable",
                           reason="Last known capacity expired; refresh unavailable")
        elif (item.quotas or item.billing) and age > FRESH_MS and item.availability in {"available", "partial"}:
            item = replace(item, availability="stale", reason="Quota observation overdue; last known capacity")
        result.append(item)
    return tuple(result)


def durable_quota_failure(snapshot: AccountSnapshot | None) -> bool:
    """Provider-normalized rejection/unavailability must not be masked by Watch."""
    return snapshot is not None and (
        snapshot.availability == "unavailable"
        or (snapshot.ref.provider_id == "openai" and snapshot.availability == "error")
        or snapshot.observations.get("parser_reason") == "auth_failure"
        or snapshot.observations.get("parser_reason") == "software_failure"
        or snapshot.observations.get("parser_reason") in {"format_changed", "method_missing", "account_mismatch", "quota_unavailable"}
        or snapshot.observations.get("http_status") in (401, 403)
    )


def recovery_account_keys(
    previous: Sequence[AccountSnapshot], fresh: Sequence[AccountSnapshot],
    reconciled: Sequence[AccountSnapshot],
) -> tuple[AccountKey, ...]:
    """Accounts still needing a retry, without scheduling or provider wire fields."""
    old, incoming = {s.key: s for s in previous}, {s.key: s for s in fresh}
    pending = []
    for item in reconciled:
        current = incoming.get(item.key)
        if durable_quota_failure(current) or (current is None and durable_quota_failure(old.get(item.key))):
            continue
        if current is None or current.availability == "error" or item.availability == "stale":
            pending.append(item.key)
    return tuple(pending)


def _retain_verified_quota(prior: AccountSnapshot, current: AccountSnapshot, now_ms: int) -> AccountSnapshot:
    """Keep only applicable quota values, with current verification and restriction status."""
    if (prior.quota_verification_generation != current.quota_verification_generation
            or prior.availability not in {"available", "partial", "stale"}
            or not (prior.quotas or prior.billing)
            or (prior.plan and current.plan and prior.plan != current.plan)):
        return current
    new_reset = next((quota.reset_at_ms for quota in current.quotas if quota.reset_at_ms is not None), None)
    for quota in prior.quotas:
        if quota.reset_at_ms is not None and (quota.reset_at_ms <= now_ms
                                              or (new_reset is not None and new_reset != quota.reset_at_ms)):
            return current
        if quota.reset_at_ms is None and new_reset is not None:
            return current  # A newly identified period cannot verify the older figures.
    status_known = current.status is not AccountUsageStatus.UNKNOWN
    return replace(current, fetched_at_ms=prior.fetched_at_ms, plan=current.plan or prior.plan,
                   quotas=tuple(replace(quota, status=current.status) if status_known else quota for quota in prior.quotas),
                   billing=prior.billing, availability="stale",
                   status=current.status if status_known else prior.status,
                   warnings=current.warnings if status_known else prior.warnings)


def reconcile_accounts(
    previous: Sequence[AccountSnapshot], fresh: Sequence[AccountSnapshot],
    seen: Mapping[AccountKey, int], *, now_ms: int, recovering: bool = False, update_seen: bool = True,
    observed_keys: Sequence[AccountKey] | None = None,
) -> tuple[tuple[AccountSnapshot, ...], dict[AccountKey, int], bool]:
    old = {item.key: item for item in previous}
    incoming = {item.key: item for item in fresh}
    timestamps = dict(seen)
    observed = set(observed_keys) if observed_keys is not None else None
    result = []
    for key in dict.fromkeys((*old, *incoming)):
        prior = old.get(key)
        current = incoming.get(key)
        if current is None and observed is not None and key in observed:
            timestamps.pop(key, None)
            continue  # Explicit inventory removal, not a transient missing result.
        if current is not None and observed is not None and key not in observed:
            result.append(prior or current)
            continue  # Unrelated completion cannot erase this account's stale state.
        if (prior is not None and current is not None and current.availability in {"available", "partial"}
                and current.fetched_at_ms < prior.fetched_at_ms):
            result.append(prior)
            continue  # A delayed old observation cannot restore a previous window.
        recent = prior is not None and 0 <= now_ms - timestamps.get(key, 0) <= MAX_STALE_MS
        retain = prior is not None and not durable_quota_failure(prior) and recent
        if (prior and current and prior.primary_quota_label and current.availability in {"partial", "error"}
                and not any(item.primary and item.scope == "account" and item.model_id is None for item in current.quotas)):
            # Retain the established slot, not its usage, when acquisition omits it.
            current = replace(current, primary_quota_label=prior.primary_quota_label)
        if durable_quota_failure(current):
            result.append(current)
            continue
        if current is None or current.availability == "error":
            managed = current is not None and (current.quota_verification_generation is not None
                                               or (prior and prior.quota_verification_generation is not None))
            if managed:
                result.append(_retain_verified_quota(prior, current, now_ms) if retain else current)
            elif retain and prior and (prior.quotas or prior.billing):
                result.append(replace(prior, availability="stale", reason="Transient quota refresh failed; last known capacity",
                                      observations={**prior.observations, "parser_status": "stale"}))
            elif current:
                result.append(current)
            elif prior:
                result.append(replace(prior, quotas=(), billing=(), availability="unavailable",
                                      reason="Last known capacity expired; refresh unavailable"))
            continue
        if current.availability == "partial" and retain and prior and current.ref.provider_id != "openai":
            older = {component.label: component for component in prior.quotas}
            components = []
            retained = False
            for component in current.quotas:
                before = older.pop(component.label, None)
                fields = {}
                if (before and component.window_active == before.window_active
                        and component.limit == before.limit and component.used == before.used):
                    # Missing percentages/reset fields can be transient; changed
                    # native counters/limits must not inherit an unrelated share.
                    for name in ("remaining_fraction", "remaining", "reset_at_ms", "remaining_money", "limit_money"):
                        if getattr(component, name) is None and getattr(before, name) is not None:
                            fields[name] = getattr(before, name)
                retained |= bool(fields)
                components.append(replace(component, **fields))
            if older:
                components.extend(older.values())
                retained = True
            if not current.billing and prior.billing:
                current = replace(current, billing=prior.billing)
                retained = True
            if retained:
                status = current.status if current.status is not AccountUsageStatus.UNKNOWN else prior.status
                current = replace(current, quotas=tuple(components), availability="stale",
                                  plan=current.plan or prior.plan, status=status,
                                  warnings=current.warnings or (prior.warnings if current.status is AccountUsageStatus.UNKNOWN else ()))
        if prior and current.plan is None and current.ref.provider_id != "openai":
            current = replace(current, plan=prior.plan)
        if update_seen and (observed is None or key in observed) and current.availability in {"available", "partial"}:
            timestamps[key] = now_ms
        result.append(current)
    return tuple(result), timestamps, any(item.availability == "stale" for item in result)
