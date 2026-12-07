"""Accounts-only evidence layered over the settled history indexes."""
from dataclasses import dataclass
from decimal import InvalidOperation

from src.analysis.account_accrual import reconcile_accrual, request_message
from src.analysis.billing import billing_request_fingerprint
from src.analysis.cache import decode_trace_entry
from src.analysis.period_ccost import PeriodCCostIndex, combined_cost
from src.analysis.valuation import physical_usage_key
from src.cache.web_archive import ACCOUNT_ACCRUAL
from src.domain import CostDisposition
from src.reports.web_history_evidence import DOMAIN


def _shared_request(entry):
    key = physical_usage_key(entry)
    return key[1:] if key is not None else None


def _cost_evidence(entry):
    return (entry.completed_at_ms, entry.model, entry.account_ref, entry.tokens, entry.reported_cost,
            entry.reported_cost_currency, entry.cost_disposition is CostDisposition.BILLED, entry.request_in_progress)


@dataclass(frozen=True)
class _CombinedIndex:
    settled: PeriodCCostIndex
    accrued: PeriodCCostIndex

    def cost(self, *args):
        return combined_cost((self.settled.cost(*args), self.accrued.cost(*args)))


class AccountTimelineAccrual:
    def __init__(self, archive):
        self.archive = archive
        self.generation = None
        self.live = {}
        self.previous = {}
        self.handoff_cursor = 0
        self.history_key = self.projection_key = None
        self.indexes = None

    def refresh(self):
        generation = self.archive.generation(ACCOUNT_ACCRUAL)
        if self.generation != generation:
            live = {}
            for root, fact in self.archive.history_rows(ACCOUNT_ACCRUAL):
                try:
                    entries = tuple(decode_trace_entry(entry) for entry in fact.value['account_usage'])
                except (KeyError, TypeError, ValueError, InvalidOperation):
                    continue
                live[root, fact.partition] = fact.history_rank, entries
            retired = self.live.keys() - live.keys()
            if retired:
                self.previous.update((key, self.live[key]) for key in retired)
                self.handoff_cursor = self.archive.history_cursor(DOMAIN)
            self.live = live
            self.generation = generation

    def snapshot(self, settled, history_cursor):
        # A ready transaction removes the live fact. If we have seen it before,
        # keep it until the bounded history cursor has actually read the replacement.
        if history_cursor >= self.handoff_cursor:
            self.previous.clear()
        return tuple(sorted((key, (rank, entries)) for key, (rank, entries) in
                            (self.previous | self.live).items()
                            if key[0] not in settled or settled[key[0]].account_rank < rank))

    def project(self, captured, history_key, settled, base, valuation, candidates):
        if not captured:
            self.projection_key = self.indexes = None
            return base, ()
        if self.history_key != history_key:
            self.requests = {}
            self.messages = set()
            self.fingerprints = set()
            for fact in settled.values():
                for entry in fact.accounts or ():
                    if (key := _shared_request(entry)) is not None:
                        self.requests[key] = entry
                    if entry.message_id:
                        self.messages.add((request_message(entry), entry.step_part_id is not None))
                    if fingerprint := billing_request_fingerprint(entry):
                        self.fingerprints.add(fingerprint)
            self.history_key = history_key
        key = history_key, self.generation, tuple((root, rank) for root, (rank, _) in captured)
        if self.projection_key == key:
            return self.indexes

        additions = []
        requires_merge = False
        for _, (_, entries) in captured:
            for entry in entries:
                saved = self.requests.get(_shared_request(entry))
                if saved is not None:
                    if _cost_evidence(saved) == _cost_evidence(entry):
                        continue
                    requires_merge = True
                elif (billing_request_fingerprint(entry) in self.fingerprints or
                      entry.message_id and (request_message(entry), entry.step_part_id is None) in self.messages):
                    requires_merge = True
                additions.append(entry)

        if requires_merge:
            # A correction or fork can replace existing history. Use the same
            # canonical deduplication as settled data rather than summing copies.
            live = {}
            for (root, _), (_, entries) in captured:
                live[root] = reconcile_accrual(live.get(root, ()), entries)
            merged = tuple(entry for root, fact in settled.items()
                           for entry in reconcile_accrual(fact.accounts or (), live.pop(root, ())))
            merged += tuple(entry for entries in live.values() for entry in entries)
            indexes = PeriodCCostIndex.archived_timeline(merged, valuation, timeline_accounts=candidates)
        elif additions:
            overlay = PeriodCCostIndex.archived_timeline(additions, valuation, timeline_accounts=candidates,
                                                        value_entries=valuation.overlay)
            indexes = tuple(_CombinedIndex(before, extra) for before, extra in zip(base, overlay))
        else:
            indexes = base
        self.projection_key, self.indexes = key, (indexes, tuple(additions))
        return self.indexes
