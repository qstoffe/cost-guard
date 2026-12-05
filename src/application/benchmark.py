"""Prepared benchmark display, independent of canonical reference valuation."""
from decimal import Decimal

from src.analysis.timezones import DateTimeMode, format_date_time
from src.reports.semantics import model_is_recent

PUBLISHER_URLS = {
    'Anthropic': ('https://www.anthropic.com',),
    'OpenAI': ('https://openai.com',),
    'Google': ('https://google.com', 'https://about.google'),
}


def reference_key(publisher, model):
    # Harbor's Anthropic model labels omit the Claude brand (official model URLs
    # retain it). Only this exact brand-prefix equivalence is admitted; punctuation,
    # version/variant suffixes and all other labels must match, without fuzzy joins.
    if publisher == 'Anthropic' and model.startswith('Claude '):
        model = model[len('Claude '):]
    return publisher, model


def benchmark_view(snapshot, reference_rows=(), *, now_ms, timezone_id='UTC'):
    if snapshot is None:
        return dict(fetched_at_ms=None, fetched_text='Unavailable', version=None, source_url=None, efforts=[], rows=[])
    references = {}
    for row in reference_rows:
        key = reference_key(row['publisher'], row['model'])
        references.setdefault(key, []).append(row)
    positive = [row.usd_per_task for row in snapshot.rows if row.usd_per_task is not None and row.usd_per_task > 0]
    cheapest = min(positive) if positive else None
    result = []
    version = snapshot.edition.label
    for row in snapshot.rows:
        key = reference_key(row.publisher, row.model)
        matches = references.get(key, []) if row.publisher_url.rstrip('/') in PUBLISHER_URLS.get(row.publisher, ()) else []
        if len(matches) != 1:
            continue
        reference = matches[0]
        cost = row.usd_per_task
        relative = cost / cheapest if cost is not None and cost > 0 and cheapest else None
        release = reference.get('release_date')
        recent = bool(release) and model_is_recent(release, now_ms=now_ms)
        usd = 'N/A' if cost is None else '$0.00' if cost == 0 else '<$0.0001' if cost < Decimal('0.0001') else f'${cost:.4f}'.rstrip('0').rstrip('.')
        result.append(dict(id=row.id, publisher=reference['publisher'], model=reference['model'],
            selectable=reference.get('selectable', True), superseded=reference.get('superseded', False),
            superseded_selectable=reference.get('superseded_selectable', False),
            reviewed_key=reference.get('reviewed_key'), reviewed_successor_key=reference.get('reviewed_successor_key'),
            client=row.client, effort=row.effort or None,
            relative_cost=str(relative) if relative is not None else None,
            usd_per_task=str(cost) if cost is not None else None, solved=str(row.solved), recent=bool(recent),
            relative_text=f'{relative:.1f}x' if relative is not None else 'N/A', usd_text=usd,
            solved_text=f'{row.solved:.1f}%',
            task_help=f'Terminal-Bench {version} · Harbor Hub\nUSD/Task: {usd} per attempted task (failures included)',
            configuration_help=f'Coding Client: {row.client}\nSource date: {format_date_time(row.date, DateTimeMode.DATE)}'))
    efforts = sorted({row.effort or '' for row in snapshot.rows})
    return dict(fetched_at_ms=snapshot.fetched_at_ms, version=version, source_url=snapshot.edition.source_url,
        fetched_text=format_date_time(snapshot.fetched_at_ms, DateTimeMode.DATE_TIME, timezone_id), efforts=efforts, rows=result)
