"""Controlled account clock, real provider/retry/mailbox and Watch publication."""
import json

from development.tests.fixtures.account_workers import wait_for
from src.accounts.github_copilot import ENTITLEMENT_URL, INTERNAL_USER_URL, GitHubCopilotAccountProvider, JsonResponse
from src.accounts.refresh_loop import AccountRefreshLoop
from src.watch.account_refresh import WatchAccountRefresh


class MailboxWork:
    def __init__(self, loop):
        self.loop = loop

    def set_now_ms(self, now): self.now = now
    def begin_account_refresh(self): pass  # The test drives the account clock.
    def poll_account_refresh(self): return self.loop.poll(self.now)
    @property
    def accounts_pending(self): return self.loop.pending
    def close_accounts(self): self.loop.close()


class CopilotRefresh:
    """Only the HTTP replies, local credential and passage of time are synthetic."""
    def __init__(self, root, *, epoch=100_000):
        self.epoch, self.seconds = epoch, 0
        self.auth = root / "auth.json"
        self.credential("fixture")
        self.primary = {"copilot_plan": "business", "quota_reset_date": "2026-11-01",
                        "quotas": {"premiumInteractionsQuota": {"total": 30000, "creditsUsed": 6000}}}
        self.fallback = {"copilot_plan": "business", "quota_reset_date": "2026-11-01",
                         "quota_snapshots": {"premium_interactions": {"unlimited": True}}}
        provider = GitHubCopilotAccountProvider(auth_json_path=str(self.auth), now_ms=self.wall_ms, json_get=self.reply)
        self.loop = AccountRefreshLoop((provider,), "fixture", clock=lambda: self.seconds, wall_ms=self.wall_ms)
        self.watch = WatchAccountRefresh(MailboxWork(self.loop), clock_ms=self.wall_ms, monotonic=lambda: self.seconds)

    def reply(self, url, *_):
        data = {ENTITLEMENT_URL: self.primary, INTERNAL_USER_URL: self.fallback}[url]
        return data if isinstance(data, JsonResponse) else JsonResponse(True, 200, data)

    def credential(self, refresh):
        self.auth.write_text(json.dumps({"github-copilot": {"type": "oauth", "refresh": refresh}}))

    def wall_ms(self):
        return self.epoch + self.seconds * 1000

    def observe(self, second):
        self.seconds = second
        prior_jobs = self.loop.engine.checks_started
        self.loop.tick()
        if self.loop.engine.checks_started != prior_jobs + 1:
            raise AssertionError(f"No new provider request at {second}s")
        wait_for(lambda: (self.loop.tick(), not self.loop.pending)[1])
        return self.display(second)

    def display(self, second):
        self.seconds = second
        self.watch.refresh(now_ms=self.wall_ms())
        account, = self.watch.snapshots
        return account
