"""Compact executed-model evidence for the experimental subscription learner."""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite

from src.domain import CostDisposition, TokenUsage
from src.pricing.catalog import FIXED_REFERENCE_MIX, canonical_model_name
from .period_ccost import account_usage_routes, usage_provider
from .token_mix import MIX_FIELDS
from .valuation import unique_usage


MAX_INTERVAL_MS = 20 * 60_000
SETTLE_MS = 60_000
COMMON_TOKENS = TokenUsage(*(int(1_000_000 * fraction) for fraction in FIXED_REFERENCE_MIX))
# A deliberately weak workload proxy when exact reference prices are unavailable.
FALLBACK_WEIGHTS = (1, 0.1, 1.25, 4)
FALLBACK_SCALE = sum(float(fraction) * weight for fraction, weight in zip(FIXED_REFERENCE_MIX, FALLBACK_WEIGHTS))


@dataclass(frozen=True)
class ModelUsage:
    model: str
    label: str
    categories: tuple[int, int, int, int]
    equivalent: float
    requests: int
    inferred: int
    partial: int
    fallback: int


@dataclass(frozen=True, slots=True)
class _Request:
    route: str
    account: tuple | None
    model: str
    label: str
    categories: tuple[int, int, int, int]
    equivalent: float
    partial: bool
    fallback: bool


def _request(entry, catalog, common_costs, labels):
    model = entry.model
    route = usage_provider(model.provider)
    name = canonical_model_name(model.model)
    if not name or not route or entry.cost_disposition is CostDisposition.BILLED or not entry.tokens.total:
        return None
    account = entry.account_ref.key if entry.account_ref else None
    categories = (entry.tokens.input, entry.tokens.cache_read, entry.tokens.cache_write,
                  entry.tokens.output + entry.tokens.reasoning)
    key = model.provider, model.model
    if key not in common_costs:
        common_costs[key] = catalog.reference_valuation(model, COMMON_TOKENS)
        labels[key] = catalog.display_name(model.model, model.provider, exact=True)
    basis = common_costs[key]
    price = catalog.reference_valuation(model, entry.tokens) if basis else None
    fallback = not price
    if fallback:
        equivalent = sum(value * weight for value, weight in zip(categories, FALLBACK_WEIGHTS)) / FALLBACK_SCALE
    else:
        equivalent = float(price / basis * 1_000_000)
    if not isfinite(equivalent) or equivalent <= 0:
        return None
    return _Request(route, account, name, labels[key], categories, equivalent,
                    not set(MIX_FIELDS).issubset(entry.tokens.known_fields), fallback)


def route_counts(accounts):
    """Include alternatives even if their meters are currently unavailable."""
    return Counter(route for account in accounts for route in account_usage_routes(account))


class RecentModelUsage:
    """Bounded by the longest admissible measurement interval, not native window length."""

    def __init__(self, entries, catalog, observed_at_ms):
        self.start = observed_at_ms - MAX_INTERVAL_MS - 4 * SETTLE_MS
        self.end = observed_at_ms
        common_costs, labels = {}, {}
        self.times, self.requests = [], []
        for entry in unique_usage(entry for entry in entries if self.start < entry.completed_at_ms <= self.end):
            request = _request(entry, catalog, common_costs, labels)
            if request is not None:
                self.times.append(entry.completed_at_ms)
                self.requests.append(request)

    def covers(self, start, end):
        return self.start <= start and end <= self.end

    def between(self, account, unique_routes, start, end):
        permitted = set(account_usage_routes(account, proven=True))
        groups = defaultdict(list)
        omitted = False
        left, right = bisect_right(self.times, start), bisect_right(self.times, end)
        for request in self.requests[left:right]:
            if request.route not in permitted:
                continue
            if request.account == account.key or request.account is None and request.route in unique_routes:
                groups[request.model].append(request)
            elif request.account is None:
                omitted = True
        return tuple(ModelUsage(model, requests[-1].label,
            tuple(map(sum, zip(*(request.categories for request in requests)))),
            sum(request.equivalent for request in requests), len(requests),
            sum(request.account is None for request in requests), sum(request.partial for request in requests),
            sum(request.fallback for request in requests))
            for model, requests in groups.items()), omitted
