"""Watch-only subscription comparison slots; ordinary Accounts export is unchanged."""
from decimal import Decimal

from src.display import quota_usage
from src.domain import QuotaComponent
from .contracts import ObjectValue, record
from .projection import account, comparison, fields, quota_record
from .quota_capacity import quota_capacity_key


def _used_fraction(quota):
    return quota_usage(used=quota.used, limit=quota.limit, remaining=quota.remaining,
                       remaining_fraction=quota.remaining_fraction, unlimited=quota.unlimited)[0]


def watch_quota(quota, period=None, *, estimated=False, note="", provider_id="", availability="available",
                offer=None, last_known=False):
    period = period if period is not None and period.quota is quota else None
    fraction = _used_fraction(quota)
    percent = "—" if fraction is None else ("<100%" if fraction < 1 and fraction * 100 >= Decimal("99.95")
        else f"{fraction * 100:.1f}".removesuffix(".0") + "%")
    projected = quota_record(quota, period.cost if period is not None else None,
        pace=period.pace if period is not None else None,
        provider_id=provider_id, availability=availability, estimated=estimated, note=note, last_known=last_known)
    if offer is not None:
        projected = ObjectValue(projected.fields + (("_quota_capacity_offer",
            fields(offer, "capacity retained idle")),))
    return record(quota=projected,
        used_fraction=fraction, used_percent=percent, exhausted=fraction == 1,
        restricted=quota.status == "blocked" and fraction != 1,
        cost=comparison(period.cost) if period is not None else None,
        estimated=estimated, note=note,
        pace=fields(period.pace, "unit per_day days workdays per_workday")
            if period is not None and period.pace is not None else None)


def primary_quota(native):
    account_quotas = tuple(item for item in native.quotas if item.scope == "account" and item.model_id is None)
    if native.primary_quota_label:
        return next((item for item in account_quotas if item.label == native.primary_quota_label),
                    QuotaComponent(native.primary_quota_label))
    explicit = next((item for item in account_quotas if item.primary), None)
    if explicit is not None:
        return explicit
    return next(iter(account_quotas), QuotaComponent("Primary quota"))


def _live_quota(native, ordinary, now_ms):
    """Keep adapter order when several longer windows block the same allowance."""
    if native.availability not in {"available", "partial"}:
        return ordinary
    for quota in native.quotas:
        if (quota is ordinary or quota.scope != "account" or quota.model_id is not None
                or quota.quota_bucket != ordinary.quota_bucket or quota.window_active is False):
            continue
        if (quota.duration_seconds and ordinary.duration_seconds
                and quota.duration_seconds <= ordinary.duration_seconds):
            continue
        if quota.reset_at_ms is not None and quota.reset_at_ms <= now_ms:
            continue
        if _used_fraction(quota) == 1:
            return quota
    return ordinary


def watch_account(item, offers=None, *, now_ms=None):
    native = item.account
    ordinary = primary_quota(native)
    primary = _live_quota(native, ordinary, native.fetched_at_ms if now_ms is None else now_ms)
    base = account(item)
    def projected(quota):
        period = next((period for period in item.quota_periods if period.quota is quota), None)
        note = next((note for note in item.ccost_notes if note.startswith(f"CCost {quota.label}:")), "")
        return watch_quota(quota, period, estimated=quota.label in item.ccost_estimated_scopes, note=note,
            provider_id=native.ref.provider_id, availability=native.availability, last_known=native.quota_last_known,
            offer=offers.get(quota_capacity_key(native, quota)) if offers else None)
    allowed = {"observation", "ccost_scopes", "ccost_account_unknown"}
    chatgpt_sign_in = (native.ref.provider_id == "openai"
                       and native.observations.get("parser_reason") == "unsupported_auth_method"
                       and native.observations.get("credential_category") == "token-sharing")
    return record(**{name: value for name, value in base.fields if name in allowed},
        **({"quota_hint": "chatgpt_sign_in"} if chatgpt_sign_in else {}),
        primary=projected(primary), secondary=tuple(projected(quota) for quota in native.quotas if quota is not primary),
        **({"blocking_quota": True} if primary is not ordinary else {}),
        today_estimated="today" in item.ccost_estimated_scopes,
        today_note=next((note for note in item.ccost_notes if note.startswith("CCost today:")), ""))
