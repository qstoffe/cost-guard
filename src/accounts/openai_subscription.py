"""Fail-soft ChatGPT/Codex subscription quota reader.

OpenAI's open-source Codex client reads the same HTTPS usage surface. The REST
shape is not a public compatibility contract, so every parse failure remains an
unavailable account panel and credentials are never refreshed or written here.
"""
from __future__ import annotations

import base64
import json
import re
import socket
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Literal, Mapping

from src.version import VERSION
from src.domain import (
    AccountUsageStatus,
    BillingComponent,
    IntegrationHealth,
    ProviderCapabilities,
    QuotaSnapshot,
    QuotaWindow,
    QuotaWindowKind,
)
from .base import normalize_quota
from .credentials import CredentialRecord, provider_credentials, resolve_auth_path
from .openai_tls import usage_ssl_context

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
# OpenCode renews the OAuth token when it next calls OpenAI; Cost Guard never does.
EXPIRED_REASON = "OpenAI token expired; it renews automatically on your next OpenAI prompt in OpenCode."
TOKEN_SHARING_REASON = (
    "Codex quota unavailable with Sign in with ChatGPT (token sharing). "
    "Model access and Codex quota access use different authentication. "
    "For now, try Codex browser (legacy) or Codex device code (legacy) in OpenCode for quota lookup; "
    "quota availability is not guaranteed. API keys also do not provide Codex subscription quota."
)
UNKNOWN_METHOD_REASON = "OpenAI quota unavailable for this sign-in method; no compatible quota source is known."
TransportCategory = Literal["", "tls_certificate_failure", "tls_failure", "dns_failure",
                            "connection_failure", "timeout", "network_failure"]


@dataclass(frozen=True, slots=True)
class OpenAICredential:
    available: bool
    access_token: str = field(default="", repr=False)
    account_id: str = field(default="", repr=False)
    reason: str = ""
    method_class: str = "legacy"


@dataclass(frozen=True, slots=True)
class UsageResponse:
    succeeded: bool
    status_code: int = 0
    payload: object | None = field(default=None, repr=False)
    network_error: bool = False
    transport_category: TransportCategory = ""
    tls_verify_code: int | None = None
    tls_verify_category: str = ""


UsageGet = Callable[[str, str, str, int], UsageResponse]


def _auth_path(override: str | None, *, home: Path | None = None) -> Path:
    return resolve_auth_path(override, home=home)


def _jwt_payload(token: str) -> Mapping[str, object]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        value = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (ValueError, IndexError, UnicodeError):
        return {}
    return value if isinstance(value, Mapping) else {}


def _jwt_account_id(token: str) -> str:
    value = _jwt_payload(token)
    auth = value.get("https://api.openai.com/auth")
    if isinstance(auth, Mapping):
        candidate = auth.get("chatgpt_account_id") or auth.get("account_id")
        if candidate:
            return str(candidate)
    candidate = value.get("chatgpt_account_id") or value.get("account_id")
    return str(candidate) if candidate else ""


def _quota_method(item: Mapping[str, object], token: str) -> str:
    """Classify locally, never export raw methods, audiences, scopes or claims.

    Token-sharing metadata can accompany migrated browser credentials. It must
    win over the old method name and must never authorize a legacy WHAM probe.
    Methodless auth.json remains compatible with historical Codex storage.
    """
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    claims = _jwt_payload(token)
    for raw in (metadata.get("scopes"), claims.get("scope"), claims.get("scp")):
        scopes = raw.split() if isinstance(raw, str) else raw if isinstance(raw, list) else ()
        if "chatgpt.tokens.use.direct" in scopes:
            return "token-sharing"
    method = item.get("methodID")
    if method == "chatgpt-token-sharing":
        return "token-sharing"
    if method in (None, "", "chatgpt-browser", "chatgpt-headless"):
        return "legacy"
    return "unknown"


def credential_from_auth_object(value: object) -> OpenAICredential:
    if not isinstance(value, Mapping):
        return OpenAICredential(False, reason="OpenCode auth.json is empty or invalid")
    candidates: list[Mapping[str, object]] = []
    for provider in ("openai", "openai-codex", "codex"):
        item = value.get(provider)
        if isinstance(item, Mapping) and str(item.get("type") or "").lower() == "oauth":
            candidates.append(item)
    for item in candidates:
        nested = item.get("tokens") if isinstance(item.get("tokens"), Mapping) else item
        assert isinstance(nested, Mapping)
        access = nested.get("access_token") or nested.get("access") or item.get("access")
        if not isinstance(access, str) or not access.strip():
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
        account = (
            nested.get("account_id") or nested.get("accountId")
            or item.get("account_id") or item.get("accountId")
            or metadata.get("accountID")
            or _jwt_account_id(access)
        )
        return OpenAICredential(True, access.strip(), str(account or ""),
                                method_class=_quota_method(item, access))
    return OpenAICredential(False, reason="OpenAI ChatGPT OAuth credential not found in OpenCode auth.json")


def select_credentials(records: tuple[CredentialRecord, ...]) -> tuple[CredentialRecord, ...]:
    """Collapse proven OAuth aliases, never distinct accounts or unknown identities.

    Canonical active V2 rows win aliases of the same true account. A token is
    request material, not an account ID; token renewal preserves display identity.
    """
    selected = {}
    ordered = sorted(records, key=lambda r: (r.ref.source_account.startswith("credential:"),
                                            r.ref.provider_id == "openai", r.active), reverse=True)
    for record in ordered:
        ref = replace(record.ref, provider_id="openai")
        if record.value.get("type") == "oauth":
            credential = credential_from_auth_object({"openai": record.value})
            if credential.account_id:
                ref = replace(ref, account_id=credential.account_id)
        # source_instance keeps genuinely independent installations distinct.
        key = ref.key
        if key not in selected:
            selected[key] = replace(record, ref=ref)
    return tuple(selected.values())


def load_credential(path: Path) -> OpenAICredential:
    if not path.is_file():
        return OpenAICredential(False, reason="OpenCode auth.json not found")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return OpenAICredential(False, reason="OpenCode auth.json could not be parsed")
    return credential_from_auth_object(value)


def load_v2_credential(path: Path, *, now_ms: int) -> OpenAICredential | None:
    """Read the active V2 OAuth account without changing OpenCode storage.

    None permits legacy auth.json fallback only when no V2 account exists.
    A present but unusable account must not switch to a different identity.
    """
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.resolve(strict=False).as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            conn.execute("PRAGMA query_only=ON")
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='credential'"
            ).fetchone() is None:
                return None
            row = conn.execute(
                "SELECT value FROM credential WHERE integration_id=? AND active=1 "
                "ORDER BY time_updated DESC LIMIT 1", ("openai",),
            ).fetchone()
    except (sqlite3.Error, OSError):
        return OpenAICredential(False, reason="OpenCode V2 account storage could not be read")
    if row is None:
        return None
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return OpenAICredential(False, reason="OpenCode V2 OpenAI OAuth credential is invalid")
    credential = credential_from_auth_object({"openai": value})
    if not credential.available:
        return OpenAICredential(False, reason="Active OpenCode V2 OpenAI account is not usable OAuth")
    expires = value.get("expires") if isinstance(value, Mapping) else None
    if isinstance(expires, (int, float)) and not isinstance(expires, bool):
        expiration_ms = expires if expires > 10_000_000_000 else expires * 1000
        if expiration_ms <= now_ms:
            return OpenAICredential(False, reason=EXPIRED_REASON)
    return credential


def _transport_failure(error: BaseException) -> UsageResponse:
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, ssl.SSLCertVerificationError):
        code = getattr(reason, "verify_code", None)
        code = code if type(code) is int and 0 <= code <= 255 else None
        category = {9: "certificate_not_yet_valid", 10: "certificate_expired", 23: "certificate_revoked",
                    18: "certificate_untrusted", 19: "certificate_untrusted", 20: "certificate_untrusted",
                    21: "certificate_untrusted", 62: "hostname_mismatch", 64: "hostname_mismatch"}.get(
                        code, "certificate_verification_failed")
        return UsageResponse(False, network_error=True, transport_category="tls_certificate_failure",
                             tls_verify_code=code, tls_verify_category=category)
    category = ("timeout" if isinstance(reason, TimeoutError) else
                "dns_failure" if isinstance(reason, socket.gaierror) else
                "tls_failure" if isinstance(reason, ssl.SSLError) else
                "connection_failure" if isinstance(reason, ConnectionError) else "network_failure")
    return UsageResponse(False, network_error=True, transport_category=category)


def _default_usage_get(url: str, token: str, account_id: str, timeout_seconds: int) -> UsageResponse:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": f"CostGuard/{VERSION}",
    }
    if account_id:
        headers["ChatGPT-Account-ID"] = account_id
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=max(1, timeout_seconds),
                                    context=usage_ssl_context()) as response:  # noqa: S310 - fixed HTTPS URL
            status = int(getattr(response, "status", 200))
            body = response.read()
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        exc.close()
        return UsageResponse(False, status)
    except (urllib.error.URLError, OSError) as exc:
        return _transport_failure(exc)
    try:
        return UsageResponse(True, status, json.loads(body.decode("utf-8")))
    except (UnicodeError, json.JSONDecodeError):
        return UsageResponse(False, status)


def _decimal(value: object) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def _reset_ms(window: Mapping[str, object], now_ms: int) -> int | None:
    raw = window.get("reset_at", window.get("reset_time_ms"))
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        number = int(raw)
        return number if number > 10_000_000_000 else number * 1000
    if isinstance(raw, str) and raw.strip():
        try:
            return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            pass
    after = window.get("reset_after_seconds")
    if isinstance(after, (int, float)) and not isinstance(after, bool):
        return now_ms + int(after * 1000)
    return None


def _window_name(seconds: int | None, fallback: str) -> str:
    if seconds is not None:
        if 4 * 3600 <= seconds <= 6 * 3600:
            return "5-hour"
        if 6 * 86400 <= seconds <= 8 * 86400:
            return "weekly"
        if seconds % 86400 == 0:
            return f"{seconds // 86400}-day"
        if seconds % 3600 == 0:
            return f"{seconds // 3600}-hour"
    return fallback.replace("_", " ")


def _convert_window(name: str, value: object, now_ms: int) -> QuotaWindow | None:
    if not isinstance(value, Mapping):
        return None
    used = _decimal(value.get("used_percent"))
    if used is None:
        left = _decimal(value.get("percent_left"))
        used = Decimal(100) - left if left is not None else None
    used_fraction = max(Decimal(0), min(Decimal(1), used / Decimal(100))) if used is not None else None
    duration_raw = value.get("limit_window_seconds")
    duration = int(duration_raw) if isinstance(duration_raw, (int, float)) and not isinstance(duration_raw, bool) and duration_raw > 0 else None
    return QuotaWindow(
        name=_window_name(duration, name),
        kind=QuotaWindowKind.ROLLING,
        used_fraction=used_fraction,
        remaining_fraction=Decimal(1) - used_fraction if used_fraction is not None else None,
        reset_at_ms=_reset_ms(value, now_ms),
        duration_seconds=duration,
    )


def convert_usage_payload(payload: object, *, fetched_at_ms: int) -> QuotaSnapshot:
    if not isinstance(payload, Mapping):
        return replace(_unavailable("OpenAI usage returned no quota data", fetched_at_ms), availability="error",
                       observations={"parser_reason": "parser_failure"})
    rate = payload.get("rate_limit", payload.get("rate_limits"))
    rate_map = rate if isinstance(rate, Mapping) else {}
    windows: list[QuotaWindow] = []
    for name in ("primary_window", "secondary_window", "five_hour", "weekly"):
        item = _convert_window(name, rate_map.get(name), fetched_at_ms)
        if item is not None and not any(existing.name == item.name for existing in windows):
            windows.append(replace(item, primary=name == "primary_window", shared_usage_percent=True))
    additional = payload.get("additional_rate_limits")
    if isinstance(additional, list):
        for index, raw in enumerate(additional, start=1):
            if isinstance(raw, Mapping) and isinstance(raw.get("rate_limit"), Mapping):
                label = str(raw.get("limit_name") or "Model quota")
                if not re.fullmatch(r"[\w ./-]{1,80}", label):
                    label = "Model quota"
                for key in ("primary_window", "secondary_window"):
                    item = _convert_window(key, raw["rate_limit"].get(key), fetched_at_ms)
                    if item is not None:
                        model_id = raw.get("model_id")
                        windows.append(replace(item, name=label + " " + item.name,
                                               model_id=model_id if isinstance(model_id, str) else None, scope="model"))
                continue
            item = _convert_window(f"additional {index}", raw, fetched_at_ms)
            if item is not None:
                windows.append(replace(item, scope="model"))
    credits = payload.get("credits")
    credit_map = credits if isinstance(credits, Mapping) else {}
    balance = _decimal(credit_map.get("balance"))
    allowed = rate_map.get("allowed")
    reached = rate_map.get("limit_reached")
    if allowed is False or reached is True:
        status = AccountUsageStatus.BLOCKED
    elif allowed is True or windows:
        status = AccountUsageStatus.AVAILABLE
    else:
        status = AccountUsageStatus.UNKNOWN
    plan_raw = payload.get("plan_type")
    plan = plan_raw if isinstance(plan_raw, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", plan_raw) else None
    billing = ()
    if (balance is not None and balance >= 0) or credit_map.get("has_credits") is True or credit_map.get("unlimited") is True:
        currency = "USD" if credit_map.get("currency") == "USD" else "credits"
        billing = (BillingComponent("Extra credits", balance if balance is not None and balance >= 0 else None, currency, kind="balance",
                                    status="ACTIVE" if credit_map.get("has_credits") is True or credit_map.get("unlimited") is True else "unknown"),)
    elif balance is not None:
        balance = None
    if not windows and not billing and not isinstance(allowed, bool) and not isinstance(reached, bool):
        return replace(_unavailable("OpenAI usage returned no recognized quota data", fetched_at_ms),
                       availability="error", observations={"parser_reason": "parser_failure"})
    partial = (not windows or any(w.remaining_fraction is None for w in windows)
               or isinstance(rate_map.get("secondary_window"), Mapping) and not isinstance(rate_map.get("primary_window"), Mapping))
    return QuotaSnapshot(
        provider="openai",
        fetched_at_ms=fetched_at_ms,
        capabilities=ProviderCapabilities(account_quota=True, reset_windows=True),
        plan=plan,
        windows=tuple(windows),
        credit_balance=balance,
        credit_unit="credits" if balance is not None else None,
        available=True,
        usage_status=status,
        billing_components=billing,
        availability="partial" if partial else "available",
        reason="unsupported_or_partial_windows" if partial else "",
        observations={"provider": "openai", "plan": plan, "has_quota": allowed if isinstance(allowed, bool) else None,
                      "limit_reached": reached if isinstance(reached, bool) else None,
                      "parser_status": "partial" if partial else "available"},
    )


def _unavailable(reason: str, now_ms: int, *, plan: str | None = None) -> QuotaSnapshot:
    return QuotaSnapshot(
        provider="openai", fetched_at_ms=now_ms,
        capabilities=ProviderCapabilities(account_quota=True, reset_windows=True),
        plan=plan, available=False, reason=reason,
    )


def _expired(now_ms: int) -> QuotaSnapshot:
    return replace(_unavailable(EXPIRED_REASON, now_ms), observations={
        "parser_reason": "credential_expired", "user_action": "Token expired; your next prompt with this account renews it"})


class OpenAIAccountProvider:
    provider_id = "openai"
    integration_ids = ("openai", "openai-codex", "codex")
    # A usable OAuth token for quota lookup does not establish which connection
    # handled a historical model invocation (API-key traffic shares this ID).
    included_usage = False
    capabilities = ProviderCapabilities(account_quota=True, reset_windows=True)
    select_credentials = staticmethod(select_credentials)

    def __init__(
        self,
        *,
        enabled: bool = True,
        auth_json_path: str | None = None,
        credential_db_path: Path | None = None,
        home: Path | None = None,
        usage_get: UsageGet = _default_usage_get,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        self.enabled = enabled
        self.auth_json_path = _auth_path(auth_json_path, home=home)
        self.credential_db_path = credential_db_path if not auth_json_path else None
        self.usage_get = usage_get
        self.now_ms = now_ms or (lambda: int(time.time() * 1000))

    def _credential(self, now_ms: int) -> OpenAICredential:
        if self.credential_db_path is not None:
            credential = load_v2_credential(self.credential_db_path, now_ms=now_ms)
            if credential is not None:
                return credential
        return load_credential(self.auth_json_path)

    def probe(self) -> IntegrationHealth:
        if not self.enabled:
            return IntegrationHealth(True, False, "disabled in config")
        records = provider_credentials(self, self.integration_ids)
        return IntegrationHealth(bool(records), bool(records), "configured OpenAI account" if records else "OpenAI account not configured")

    def get_quota_snapshot(self) -> QuotaSnapshot:
        now = self.now_ms()
        if not self.enabled:
            return _unavailable("disabled in config", now)
        credential = self._credential(now)
        if not credential.available:
            return _expired(now) if credential.reason == EXPIRED_REASON else _unavailable(credential.reason, now)
        return self._fetch(credential, now)

    def get_account_snapshots(self):
        if not self.enabled:
            return ()
        accounts = []
        for index, record in enumerate(provider_credentials(self, self.integration_ids)):
            ref = replace(record.ref, provider_id="openai")
            now = self.now_ms()
            if record.value.get("type") == "api":
                quota = replace(_unavailable("Provider billing/quota source unavailable", now, plan="Pay as you go"),
                                availability="unavailable")
            else:
                credential = credential_from_auth_object({"openai": record.value})
                if credential.account_id and ref.account_id is None:
                    ref = replace(ref, account_id=credential.account_id)
                nested = record.value.get("tokens")
                nested = nested if isinstance(nested, Mapping) else {}
                expires = _decimal(record.value.get("expires", nested.get("expires", _jwt_payload(credential.access_token).get("exp"))))
                expiration_ms = expires * 1000 if expires is not None and expires < 10_000_000_000 else expires
                if expiration_ms is not None and expiration_ms <= now:
                    quota = _expired(now)
                elif credential.available:
                    quota = self._fetch(credential, now, f"openai-account-refresh-{index}")
                else:
                    quota = _unavailable(credential.reason, now)
            account = normalize_quota(quota, ref, "OpenAI")
            plan = account.plan.title() if account.plan in {"plus", "pro", "free", "team", "business", "enterprise", "edu"} else account.plan
            accounts.append(replace(account, plan=plan))
        return tuple(accounts)

    def _fetch(self, credential: OpenAICredential, now: int, component="openai-account-refresh") -> QuotaSnapshot:
        from src.runtime_errors import recoverable, recovered
        evidence = {"credential_category": credential.method_class,
                    "account_header_present": bool(credential.account_id),
                    "endpoint_family": "wham" if credential.method_class == "legacy" else "none",
                    "request_attempted": False}
        if credential.method_class != "legacy":
            reason = TOKEN_SHARING_REASON if credential.method_class == "token-sharing" else UNKNOWN_METHOD_REASON
            return replace(_unavailable(reason, now), observations={**evidence,
                           "parser_reason": "unsupported_auth_method", "user_action": reason})
        try:
            result = self._request_quota(credential, now)
        except Exception as exc:
            recoverable(exc, component)
            return replace(_unavailable("ERROR: OpenAI account refresh failed internally", now),
                           availability="error", observations={"parser_reason": "software_failure"})
        recovered(component)
        return replace(result, observations={**evidence, **result.observations, "request_attempted": True})

    def _request_quota(self, credential: OpenAICredential, now: int) -> QuotaSnapshot:
        token = credential.access_token
        try:
            try:
                response = self.usage_get(USAGE_URL, token, credential.account_id, 15)
            except OSError as exc:
                response = _transport_failure(exc)
            if response.succeeded and 200 <= response.status_code < 300:
                snapshot = convert_usage_payload(response.payload, fetched_at_ms=now)
                return replace(snapshot, observations={**snapshot.observations, "http_status": response.status_code})
            if response.status_code == 401:
                return replace(_unavailable("OpenAI quota request rejected; model sign-in status is not established by this endpoint.", now),
                                observations={"http_status": response.status_code, "parser_reason": "auth_failure",
                                               "user_action": "Quota request rejected; check the OpenCode connection and quota access"})
            if response.status_code == 403:
                return replace(_unavailable("OpenAI quota endpoint denied access; account or backend policy may restrict usage lookup.", now),
                               observations={"http_status": 403, "parser_reason": "access_denied",
                                             "user_action": "Check OpenAI account access in OpenCode; quota lookup was denied"})
            if response.network_error:
                category = response.transport_category
                category = category if category in {"tls_certificate_failure", "tls_failure", "dns_failure",
                    "connection_failure", "timeout", "network_failure"} else "network_failure"
                evidence = {"http_status": 0, "parser_reason": category}
                if category == "tls_certificate_failure":
                    evidence.update(tls_verify_code=response.tls_verify_code,
                                    tls_verify_category=response.tls_verify_category)
                return replace(_unavailable("OpenAI usage request failed (" + category + ")", now),
                               availability="error", observations=evidence)
            if response.status_code == 429:
                return replace(_unavailable("OpenAI quota lookup throttled; no current quota was returned.", now),
                               availability="error", observations={"http_status": 429, "parser_reason": "rate_limited"})
            return replace(_unavailable("OpenAI usage request failed", now), availability="error",
                           observations={"http_status": response.status_code,
                               "parser_reason": "parser_failure" if 200 <= response.status_code < 300 else "http_failure"})
        finally:
            token = ""
            credential = OpenAICredential(False)
