"""Observed subscription meters, account isolation and comparable token allowances."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from development.tests.fixtures.account_periods import HOUR, NOW, request, subscription
from development.tests.fixtures.report_runtime import FakePricingProvider
from src.accounts.claude_code import normalize_claude_usage
from src.analysis.model_quota_comparison import Interval, estimate
from src.analysis.model_quota_usage import ModelUsage, RecentModelUsage
from src.analysis.period_ccost import PeriodCCostIndex
from src.cache.web_archive import WebArchive
from src.domain import CostDisposition, TokenUsage
from src.reports.accounts import AccountPeriodHistory
from src.watch.model_quota_history import ModelQuotaHistory, account_comparison_key

MINUTE = 60_000
DAY = 24 * HOUR


def reading(minute, short, weekly, restricted, *, reset=NOW + HOUR):
    end = datetime.fromtimestamp(reset / 1000, timezone.utc).isoformat()
    rates = {name: {"utilization": value, "resets_at": end} for name, value in (
        ("five_hour", short), ("seven_day", weekly), ("seven_day_sonnet", restricted),
        ("seven_day_oauth_apps", restricted))}
    return normalize_claude_usage(replace(subscription(), fetched_at_ms=NOW + minute * MINUTE),
                                 {"subscription_type": "max", "rate_limits_available": True, "rate_limits": rates})


def publish(owner, minute, accounts, entries=(), *, stale=False):
    now = NOW + minute * MINUTE
    catalog = FakePricingProvider().catalog
    history = AccountPeriodHistory(PeriodCCostIndex(entries, catalog.reference_valuation), catalog, NOW - HOUR,
                                  now, RecentModelUsage(entries, catalog, now))
    args = accounts, (history,), "fixture", now
    owner.project(*args, stale=stale)
    owner.pool.submit(lambda: None).result(timeout=5)
    return owner.project(*args, stale=stale)


def rows(comparison):
    return {row["model"]: row for row in comparison["rows"]}


def subscription_call(name, when, **kwargs):
    return replace(request(name, when, **kwargs), reported_cost=0, cost_disposition=CostDisposition.UNKNOWN)


def usage(model, tokens):
    return ModelUsage(model, model, (tokens, 0, 0, 0), tokens, 1, 0, 0, 0)


def sample(window, start, points, *workloads):
    return Interval(window, window, start, start + 2 * MINUTE, points, workloads, False)


class ModelQuotaTests(unittest.TestCase):
    def test_native_changes_join_concurrent_calls_survive_reopen_and_never_cross_plan(self):
        baseline = reading(0, 7, 2, 5)
        key = account_comparison_key(baseline)
        other = subscription(identity="other")
        # Two simultaneous calls in the same tree are distinct; a repeat capture is not.
        first = subscription_call("first", NOW + MINUTE, model="alpha")
        sibling = replace(first, session_id="child", message_id="sibling", invocation_id="sibling",
                          root_session_id="root", parent_session_id="root")
        common_mix = TokenUsage(30, 950, 10, 6, 4)
        entries = [replace(call, tokens=common_mix) for call in (first, sibling, first)]
        entries += [replace(subscription_call("second", NOW + 3 * MINUTE, model="beta", ref=baseline.ref),
                            tokens=TokenUsage(60, 1900, 20, 12, 8)),
                    subscription_call("historical", NOW - MINUTE, model="past"),
                    subscription_call("unrelated", NOW + MINUTE, model="other-account", ref=other.ref),
                    request("api", NOW + MINUTE, model="api-model")]
        with TemporaryDirectory() as directory:
            with ThreadPoolExecutor(1) as lane:
                owner = ModelQuotaHistory(lane, WebArchive(Path(directory)))
                self.assertFalse(publish(owner, 0, [baseline], entries)[key].get("rows"))
                for minute, short, weekly, restricted in ((2, 23, 6, 8), (4, 27, 7, 33)):
                    active = reading(minute, short, weekly, restricted)
                    publish(owner, minute, [active], entries)
                    comparison = publish(owner, minute + 1, [active], entries)[key]
                result = rows(comparison)
                self.assertEqual({"alpha", "beta"}, set(result))
                self.assertAlmostEqual(1, result[comparison["reference"]]["allowance"])
                self.assertAlmostEqual(4, result["beta"]["allowance"] / result["alpha"]["allowance"])
                self.assertTrue(result["alpha"]["inferred"])
                self.assertFalse(result["beta"]["inferred"])
                self.assertEqual({"weekly", "5-hour"}, set(result["beta"]["windows"]))
                self.assertEqual(1, result["beta"]["episodes"])

                # Positive movement across changed reset epochs cannot be a debit.
                new_epoch = reading(6, 31, 8, 36, reset=NOW + 2 * HOUR)
                entries.append(subscription_call("reset", NOW + 5 * MINUTE, model="reset-model"))
                publish(owner, 6, [new_epoch], entries)
                self.assertEqual(comparison, publish(owner, 7, [new_epoch], entries)[key])

            with ThreadPoolExecutor(1) as lane:
                reopened = ModelQuotaHistory(lane, WebArchive(Path(directory)))
                missing = replace(baseline, quotas=(), availability="unavailable")
                self.assertEqual(comparison, publish(reopened, 10, [missing], stale=True)[key])
                self.assertFalse(publish(reopened, 12, [replace(new_epoch, plan="Pro")])[key].get("rows"))

    def test_restricted_or_balance_only_accounts_do_not_gain_eligibility(self):
        account = reading(0, 0, 0, 12)
        shared, _, family, surface = account.quotas
        variants = ((family, surface), (replace(shared, scope="unknown"),), (replace(shared, unlimited=True),),
                    (replace(shared, shared_usage_percent=False, unit="credits"),))
        with ThreadPoolExecutor(1) as lane:
            owner = ModelQuotaHistory(lane)
            for index, quotas in enumerate(variants):
                account = replace(account, ref=subscription(identity=str(index)).ref, quotas=quotas)
                with self.subTest(quotas=quotas):
                    self.assertFalse(publish(owner, index, [account]))

    def test_differing_mixed_workloads_identify_rates_but_repeated_mix_does_not(self):
        # 2 points per unit of A, 1 per unit of B. No isolated observations.
        first = sample("weekly", NOW, 7, usage("A", 3), usage("B", 1))
        repeat = sample("weekly", NOW + DAY, 14, usage("A", 6), usage("B", 2))
        different = sample("weekly", NOW + DAY, 5, usage("B", 3), usage("A", 1))
        indistinct = rows(estimate((first, repeat), {}))
        self.assertIsNone(indistinct["A"]["allowance"])
        self.assertIsNone(indistinct["B"]["allowance"])
        distinct = rows(estimate((first, different), {}))
        self.assertAlmostEqual(2, distinct["B"]["allowance"] / distinct["A"]["allowance"])

    def test_consistent_recent_change_outweighs_history_without_one_call_replacing_it(self):
        history = []
        for day in range(32):
            start = NOW + day * DAY
            history += [sample("shared", start, 8, usage("ref", 100)),
                        sample("shared", start + HOUR, 4, usage("other", 100))]
        baseline = estimate(history, {})
        def relative(comparison):
            rates = rows(comparison)
            return rates["other"]["allowance"] / rates["ref"]["allowance"]

        self.assertAlmostEqual(2, relative(baseline))
        fresh = []
        for day in range(32, 48):
            start = NOW + day * DAY
            multiplier = 1 + day % 3
            fresh += [sample("shared", start, 8 * multiplier, usage("ref", 100 * multiplier)),
                      sample("shared", start + HOUR, multiplier, usage("other", 100 * multiplier))]
        first = relative(estimate(history + fresh[:2], baseline))
        sustained = relative(estimate(history + fresh, baseline))
        self.assertLess(first, 4)
        self.assertGreater(sustained, 4)

    def test_relative_rates_from_conflicting_windows_follow_whichever_evidence_is_recent(self):
        def period(window, start, ref_points, other_points):
            samples = []
            for day in range(12):
                t = start + day * DAY
                samples += [sample(window, t, ref_points, usage("ref", 100)),
                            sample(window, t + HOUR, other_points, usage("other", 100))]
            return samples

        def combined(short_start, week_start):
            # Splitting the same raw amounts into the two meters would be invalid.
            # Each meter instead provides its own independently supported contrast.
            history = period("5-hour", short_start, 12, 3) + period("weekly", week_start, 3, 12)
            return rows(estimate(history, {"reference": "ref"}))["other"]["allowance"]

        later = NOW + 90 * DAY
        self.assertGreater(combined(later, NOW), combined(NOW, later))
