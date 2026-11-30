"""Accounts and Document PiP over loopback with synthetic Copilot refreshes.

Run: python -m development.tests.integration.probe_copilot_quota -v
Requires Playwright and matching headless Chromium; no provider access.
"""
from dataclasses import replace
from pathlib import Path
import shutil
import tempfile
import unittest

from playwright.sync_api import expect, sync_playwright

from development.tests.fixtures.account_loop import CopilotRefresh
from development.tests.fixtures.watch_summary import summary_watch
from development.tests.integration.serve_data_dispatch import DispatchJobs, ROOT
from src.application.live_projection import project_live
from src.pricing.catalog import PricingCatalog
from src.reports.accounts import account_projections
from src.web.host import WebHost


class CopilotPresentationTests(unittest.TestCase):
    def test_conflicting_monthly_scope_grace_warning_expiry_and_recovery(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "config").mkdir()
        shutil.copy(ROOT / "config/default-config.jsonc", root / "config")
        frame = summary_watch()
        feed = CopilotRefresh(root, epoch=frame.now_ms)
        self.addCleanup(feed.loop.close)
        host = WebHost(root, jobs=DispatchJobs())
        host.start()
        self.addCleanup(host.close)
        host.publish_ready()

        def publish(account):
            now = feed.wall_ms()
            copilot, = account_projections((account,), (), PricingCatalog(()), now_ms=now, today_start_ms=frame.now_ms,
                month_start_ms=frame.now_ms, watch=True, workday_calendar="SE")
            projection = replace(frame, now_ms=now, quota=replace(frame.quota, accounts=(copilot, *frame.quota.accounts[1:])),
                                 quota_stale=feed.watch.stale)
            host.events.publish("live", dict(state="running", view=project_live(projection).to_json(),
                                             source_observed_at_ms=now))

        publish(feed.observe(0))
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(headless=True)
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        page.goto(host.browser_url())
        page.wait_for_function("!location.hash.startsWith('#bootstrap=')")
        page.evaluate("location.hash = '#/watch'")
        with page.context.expect_page() as opened:
            page.locator("#mini-watch-toggle").click()
        mini = opened.value
        page.evaluate("location.hash = '#/accounts'")
        card = page.locator(".watch-subscription").filter(has_text="GitHub Copilot Business")
        line = mini.locator(".mini-accounts li").filter(has_text="GitHub Copilot Business")
        warning = page.get_by_role("img", name="Quota verification warning")
        help_text = mini.get_by_role("tooltip")

        expect(card).to_contain_text("$300")
        expect(line).to_contain_text("20% used")
        expect(line).to_contain_text("$60.00")
        expect(line.locator("progress")).to_be_visible()
        line.locator("span").focus()
        expect(help_text).to_contain_text("Capacity: $300")
        expect(help_text).to_contain_text("CCost Remaining/day: $40.00")
        expect(help_text).to_contain_text("CCost Remaining/workday: $48.00")
        expect(help_text).to_contain_text("00:00 Sunday")
        expect(help_text).not_to_contain_text("last known")

        # Different scope, different usable figures, same credential. The UI
        # must not show the Enterprise quota under the Business heading.
        premium = feed.primary["quotas"]["premiumInteractionsQuota"]
        del premium["creditsUsed"]
        feed.fallback.update(copilot_plan="enterprise", quota_reset_date="2026-12-01")
        feed.fallback["quota_snapshots"]["premium_interactions"] = {"entitlement": 100000, "credits_used": 75000}
        publish(feed.observe(30))
        expect(help_text).to_contain_text("last known")
        expect(help_text).to_contain_text("00:00 Sunday")
        expect(help_text).to_contain_text("Capacity: $300")
        expect(line).to_contain_text("20% used")
        expect(card).to_contain_text("$300")
        expect(warning).to_have_count(0)

        # Even matching denominators cannot qualify usage from another period.
        feed.fallback["quota_snapshots"]["premium_interactions"].update(entitlement=30000, credits_used=22500)
        publish(feed.observe(35))
        publish(feed.observe(45))
        expect(card.get_by_role("img", name="Quota verification warning")).to_be_visible()
        expect(warning).to_have_count(1)
        warning.focus()
        expect(page.get_by_role("tooltip")).to_contain_text("Showing the last known quota")
        publish(feed.display(301))
        expect(page.get_by_role("tooltip")).to_contain_text("Current quota is unavailable")
        expect(card).not_to_contain_text("$300")
        expect(line).to_contain_text("Usage unavailable")
        expect(line.locator("progress")).not_to_be_visible()
        line.locator("span").focus()
        expect(help_text).to_contain_text("Capacity: N/A")
        expect(help_text).not_to_contain_text("last known")

        premium.update(total=40000, creditsUsed=12000)
        publish(feed.observe(302))
        expect(card).to_contain_text("$400")
        expect(warning).to_have_count(0)
        expect(line).to_contain_text("30% used")
        expect(line.locator("progress")).to_be_visible()
        expect(help_text).to_contain_text("Capacity: $400")
        expect(help_text).not_to_contain_text("last known")


if __name__ == "__main__":
    unittest.main()
