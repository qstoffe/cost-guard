"""Fit relative rates within native meters before combining them across windows."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import accumulate, combinations
from math import exp, log
from statistics import median

from .model_quota_usage import ModelUsage


DAY_MS = 86_400_000
STALE_MS = 14 * DAY_MS
EVIDENCE_HALF_LIFE_MS = 14 * DAY_MS


@dataclass(frozen=True)
class Interval:
    window: str
    label: str
    start: int
    end: int
    points: float
    usage: tuple[ModelUsage, ...]
    ambiguous: bool

    @property
    def weight(self):
        requests = sum(model.requests for model in self.usage)
        inferred = sum(model.inferred for model in self.usage) / requests
        partial = sum(model.partial for model in self.usage) / requests
        fallback = sum(model.fallback for model in self.usage) / requests
        return (min(1.0, self.points / 3) * (1 - 0.45 * inferred) * (1 - 0.6 * partial)
                * (1 - 0.5 * fallback) * (0.5 if self.ambiguous else 1))


@dataclass(frozen=True)
class _Sample:
    log_rate: float
    weight: float
    interval: Interval


@dataclass(frozen=True)
class _Rate:
    log_rate: float
    strength: float
    representative_at: int
    observations: tuple[Interval, ...]


def _rate(samples):
    ordered = sorted(samples, key=lambda sample: sample.interval.end, reverse=True)
    latest = ordered[0].interval.end
    weights = [sample.weight * (0.9 ** rank)
               * max(0.1, 0.5 ** ((latest - sample.interval.end) / EVIDENCE_HALF_LIFE_MS))
               for rank, sample in enumerate(ordered)]
    strength = sum(weights)
    representative_at = next(sample.interval.end for sample, cumulative in zip(ordered, accumulate(weights))
                             if cumulative >= strength / 2)
    # Winsorize isolated large shocks; the center itself moves with new evidence.
    center = median(sample.log_rate for sample in ordered[:9])
    log_rate = sum(weight * max(center - log(5), min(center + log(5), sample.log_rate))
                   for weight, sample in zip(weights, ordered)) / strength
    return _Rate(log_rate, strength, representative_at, tuple(sample.interval for sample in ordered))


def _sample(points, usage, interval, strength=1):
    return _Sample(log(points / usage.equivalent), interval.weight * strength, interval)


def _mixed_pair(first, second):
    """Two independent workload mixes can identify two positive rates."""
    left, right = sorted(first.usage, key=lambda usage: usage.model)
    other_left, other_right = sorted(second.usage, key=lambda usage: usage.model)
    first_total = left.equivalent + right.equivalent
    second_total = other_left.equivalent + other_right.equivalent
    share = left.equivalent / first_total
    other_share = other_left.equivalent / second_total
    if abs(share - other_share) < 0.15:
        return ()
    first_rate, second_rate = first.points / first_total, second.points / second_total
    slope = (first_rate - second_rate) / (share - other_share)
    right_rate = first_rate - slope * share
    left_rate = right_rate + slope
    if min(left_rate, right_rate) <= 0:
        return ()
    return ((left.model, left_rate), (right.model, right_rate))


def _window_rates(intervals):
    samples = defaultdict(list)
    pairs = defaultdict(list)
    for interval in intervals:
        if len(interval.usage) == 1:
            usage, = interval.usage
            samples[usage.model].append(_sample(interval.points, usage, interval))
        elif len(interval.usage) == 2:
            pairs[tuple(sorted(usage.model for usage in interval.usage))].append(interval)
    isolated = {model: _rate(values) for model, values in samples.items()}
    for interval in intervals:
        if len(interval.usage) < 2:
            continue
        # A mixed interval can refine an existing rate or identify one new model
        # when the other workloads have independent isolated evidence.
        for usage in interval.usage:
            others = [other for other in interval.usage if other.model != usage.model]
            if not all(other.model in isolated for other in others):
                continue
            remaining = interval.points - sum(other.equivalent * exp(isolated[other.model].log_rate)
                                              for other in others)
            if remaining > 0.25:
                strength = 0.35 * min(1, remaining / interval.points)
                samples[usage.model].append(_sample(remaining, usage, interval, strength))
    for models, observations in pairs.items():
        if any(model in isolated for model in models):
            continue
        # Use each observation at most once in the mixed-only fit.
        pending = None
        for interval in sorted(observations, key=lambda value: value.end, reverse=True):
            if pending is None:
                pending = interval
                continue
            rates = _mixed_pair(interval, pending)
            if rates:
                for model, rate in rates:
                    for evidence in (interval, pending):
                        samples[model].append(_Sample(log(rate), 0.12 * evidence.weight, evidence))
                pending = None
    return {model: _rate(values) for model, values in samples.items()}


def _episodes(intervals):
    """Overlapping windows can describe the same requests, once."""
    count, end = 0, 0
    for interval in sorted(intervals, key=lambda item: (item.start, item.end)):
        if interval.start >= end:
            count += 1
        end = max(end, interval.end)
    return count


def _overlap_discount(interval, intervals):
    windows = {other.window for other in intervals if other.start < interval.end and interval.start < other.end}
    return 1 / max(1, len(windows))


def _relative_logs(rates, reference, intervals):
    contrasts = defaultdict(list)
    discounts = {item: _overlap_discount(item, intervals) for item in intervals}
    for values in rates.values():
        strengths = {model: rate.strength * sum(discounts[item] for item in rate.observations) / len(rate.observations)
                     for model, rate in values.items()}
        for left, right in combinations(sorted(values), 2):
            first, second = values[left], values[right]
            weight = min(strengths[left], strengths[right]) / (len(values) - 1)
            difference = first.log_rate - second.log_rate
            contrasts[left, right].append((difference, weight, min(first.representative_at, second.representative_at)))
    edges = defaultdict(list)
    for (left, right), evidence in contrasts.items():
        latest = max(at for _, _, at in evidence)
        # Compare equally scoped contrasts. One freshly sampled model doesn't
        # turn a contrast against a dormant peer into equally fresh evidence.
        for difference, weight, at in evidence:
            weight *= max(0.15, 0.5 ** ((latest - at) / EVIDENCE_HALF_LIFE_MS))
            edges[left].append((right, difference, weight))
            edges[right].append((left, -difference, weight))
    positions = {reference: 0.0}
    frontier = [reference]
    for model in frontier:
        for other, difference, _ in edges[model]:
            if other not in positions:
                positions[other] = positions[model] - difference
                frontier.append(other)
    # Average within-window contrasts on the log scale. Relaxation also allows
    # a shared model to connect windows with different or missing references.
    for _ in range(24):
        for model in frontier[1:]:
            links = edges[model]
            positions[model] = (sum((positions[other] + delta) * weight for other, delta, weight in links)
                                / sum(weight for _, _, weight in links))
    return positions, edges


def estimate(intervals, previous):
    windows, most_recent = defaultdict(list), {}
    for interval in sorted(intervals, key=lambda item: item.end):
        windows[interval.window].append(interval)
        for usage in interval.usage:
            most_recent[usage.model] = usage.label, interval.end
    rates = {window: _window_rates(values) for window, values in windows.items()}
    comparable = {model for values in rates.values() if len(values) > 1 for model in values}
    reference = previous.get("reference")
    if reference is None and comparable:
        reference = next(model for model in most_recent if model in comparable)
    positions, edges = _relative_logs(rates, reference, intervals) if reference else ({}, {})
    old_rows = {row["model"]: row for row in previous.get("rows", ())}
    rows = {}
    latest = max((interval.end for interval in intervals), default=0)
    for model, (label, _) in list(most_recent.items())[-40:]:
        supported = [(values[model], windows[window][-1].label)
                     for window, values in rates.items() if model in values and len(values) > 1]
        if model not in positions or not supported:
            rows[model] = old_rows.get(model) or dict(model=model, label=label, allowance=None)
            continue
        evidence = [item for rate, _ in supported for item in rate.observations]
        evidence_count = _episodes(evidence)
        observed_at = max(item.end for item in evidence)
        old = old_rows.get(model)
        if old is not None and old.get("observed_at_ms") == observed_at and latest - observed_at >= STALE_MS:
            rows[model] = old
            continue
        disagreement = any(abs(positions[model] - positions[other] - delta) > log(2)
                           for other, delta, _ in edges[model])
        rows[model] = dict(model=model, label=label, allowance=exp(-positions[model]),
            observed_at_ms=observed_at, windows=sorted({name for _, name in supported}),
            episodes=evidence_count, disagreement=disagreement,
            strength="limited" if disagreement or evidence_count < 4 or max(rate.strength for rate, _ in supported) < 1
            else "more supporting observations",
            inferred=any(usage.inferred for item in evidence for usage in item.usage),
            limited=any(item.ambiguous or any(usage.partial or usage.fallback for usage in item.usage)
                        for item in evidence))
    for model, row in old_rows.items():
        if model not in rows and row["allowance"] is not None:
            rows[model] = row
    rows = sorted(rows.values(), key=lambda row: (row["model"] != reference, row["label"].casefold()))[:40]
    return dict(reference=reference, rows=rows)
