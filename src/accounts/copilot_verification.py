"""Corroborate monthly Copilot quota changes before continuous publication."""
from dataclasses import dataclass, field, replace

from src.domain import AccountSnapshot

from .github_copilot import QUOTA_UNVERIFIED, UNLIMITED_CORROBORATED

_VERIFICATION_ATTEMPTS = 3
_DURABLE_REASONS = {"software_failure", "format_changed", "method_missing", "account_mismatch", "quota_unavailable"}


@dataclass
class CopilotQuotaVerification:
    """One credential's verification history, independent of display lifetime."""

    generation: object = field(default_factory=object)
    finite: bool | None = None
    has_usage: bool = False
    plan: str | None = None
    reset_at_ms: int | None = None
    unresolved: int = 0
    corroborated_unlimited: int = 0
    unlimited_scope: tuple[str | None, int | None] | None = None

    def observe(self, account: AccountSnapshot) -> AccountSnapshot:
        account = replace(account, quota_verification_generation=self.generation, quota_verification=None)
        reason = account.observations.get("parser_reason")
        if reason in _DURABLE_REASONS:
            self.unresolved = self.corroborated_unlimited = 0
            return account

        quota = next(iter(account.quotas), None)
        plan = account.plan
        reset = quota.reset_at_ms if quota else None
        changed_scope = ((plan is not None and plan != self.plan)
                         or (reset is not None and reset != self.reset_at_ms))
        if account.availability in {"available", "partial"} and quota is not None:
            if quota.unlimited:
                # An explicit, internally consistent first observation suffices.
                # A change away from finite needs repeated cross-endpoint evidence.
                corroborated = account.observations.get(UNLIMITED_CORROBORATED) is True
                scope = (plan, reset)
                if scope != self.unlimited_scope:
                    self.corroborated_unlimited = 0
                self.unlimited_scope = scope
                self.corroborated_unlimited = self.corroborated_unlimited + 1 if corroborated else 0
                if self.finite is not True or self.corroborated_unlimited >= _VERIFICATION_ATTEMPTS:
                    return self._verified(account, finite=False, has_usage=False, reset=reset, changed_scope=changed_scope)
                return self._unverified(account, reset)

            if quota.limit is not None and quota.limit > 0:
                has_usage = quota.remaining_fraction is not None
                if has_usage or not self.has_usage or changed_scope:
                    return self._verified(account, finite=True, has_usage=has_usage, reset=reset, changed_scope=changed_scope)

        self.corroborated_unlimited = 0
        return self._unverified(account, reset)

    def _verified(self, account: AccountSnapshot, *, finite: bool, has_usage: bool, reset: int | None,
                  changed_scope: bool) -> AccountSnapshot:
        if changed_scope or (self.finite is not None and self.finite != finite):
            self.generation = object()
            self.plan = self.reset_at_ms = None
        self.finite = finite
        self.has_usage = has_usage
        self.plan = account.plan or self.plan
        self.reset_at_ms = reset if reset is not None else self.reset_at_ms
        self.unresolved = self.corroborated_unlimited = 0
        self.unlimited_scope = None
        return replace(account, quota_verification_generation=self.generation)

    def _unverified(self, account: AccountSnapshot, reset: int | None) -> AccountSnapshot:
        self.unresolved = min(self.unresolved + 1, _VERIFICATION_ATTEMPTS)
        quota = next(iter(account.quotas), None)
        if quota is not None:
            quota = replace(quota, limit=None, used=None, remaining=None, remaining_fraction=None,
                            remaining_money=None, limit_money=None, unlimited=False, reset_at_ms=reset)
        return replace(account, availability="error", quotas=(quota,) if quota else (), billing=(),
                       reason="GitHub Copilot quota could not be verified",
                       quota_verification="unverified" if self.unresolved == _VERIFICATION_ATTEMPTS else "retrying",
                       observations={**account.observations, "parser_reason": QUOTA_UNVERIFIED})
