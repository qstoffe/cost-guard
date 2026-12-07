"""Durable Web display evidence, independent of disposable cache lifecycle."""
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import json
import logging
import sqlite3
from threading import Lock

from . import prompt_range, session_projection
from .legacy_report_cache import retire_cache
from .session_readers import SessionReaders
from .signature import dependency_signature


APPLICATION_ID = 0x43475231  # CGR1
SCHEMA = 7
EVIDENCE_ENVELOPE = 'web-fact-envelope/1'
REPORT_CHECKPOINTS = 'shared-history'
WEB_ARCHIVE_FILENAME = 'cost-guard-report-v1.sqlite3'
PREVIOUS_ARCHIVE_FILENAME = 'cost-guard-web-history-v1.sqlite3'
LOG = logging.getLogger(__name__)


def source_partition(generation, instance, epoch=None):
    if not isinstance(instance, str) or not instance:
        return None
    if generation == 'v1':
        return dependency_signature(('OpenCode', generation, instance))
    if generation == 'v2' and isinstance(epoch, str) and epoch:
        return dependency_signature(('OpenCode', generation, instance, epoch))
    return None


def scope_partition(scope):
    kind, instance, epoch = scope
    return source_partition({'opencode-v1': 'v1', 'opencode-v2': 'v2'}.get(kind), instance, epoch)


@dataclass(frozen=True, slots=True)
class ArchiveFact:
    revision: str
    observed_ms: int
    value: dict
    partition: str = field(default='', compare=False)

    @property
    def history_rank(self):
        return self.observed_ms, self.partition, self.revision


@dataclass(frozen=True, slots=True)
class UnreadableHistoryFact:
    history_rank: tuple[int, str, str]


ACCOUNT_ACCRUAL = 'account-accrual/1'


class WebArchive:
    def __init__(self, directory, *, previous_directory=None, retire_previous=False, notify_sessions=None,
                 schedule_session_expiries=None, retain_writer=False, retain_session_readers=False):
        self.path = (directory / WEB_ARCHIVE_FILENAME).absolute()
        self._uri = self.path.as_uri()
        self._lock = Lock()
        self._generations = {}
        self._writer_lock = Lock() if retain_writer else None
        self._writer = None
        self._writer_closed = False
        self._session_readers = SessionReaders(
            lambda: self._open(write=False, check_same_thread=False, snapshot=False)) if retain_session_readers else None
        self._runtime_owner = None
        self.notify_sessions = notify_sessions
        self.schedule_session_expiries = schedule_session_expiries
        self._retire_paths = {}
        if retire_previous:
            self._retire_paths[self.path.with_name(PREVIOUS_ARCHIVE_FILENAME)] = dict(
                application_id=0x43475732, versions=(1, 2))
            self._retire_paths[self.path.with_name('cost-guard-display-v1.sqlite3')] = dict(
                application_id=0x43474448, versions=(1,))
            self._retire_paths[self.path.with_name('cost-guard-cache-v2.sqlite3')] = dict(generation=2)
            if previous_directory is not None:
                self._retire_paths[(previous_directory / PREVIOUS_ARCHIVE_FILENAME).absolute()] = dict(
                    application_id=0x43475732, versions=(1, 2))

    def generation(self, domain):
        with self._lock:
            return self._generations.get(domain, 0)

    def generations(self, *domains):
        with self._lock:
            return tuple(self._generations.get(domain, 0) for domain in domains)

    def note_publication(self, domains, *, session_times=None):
        with self._lock:
            for domain in domains:
                self._generations[domain] = self._generations.get(domain, 0) + 1
            if self.notify_sessions is not None and session_projection.SESSIONS_DOMAIN in domains:
                self.notify_sessions(session_times)

    @staticmethod
    def _history_index(db):
        db.execute('''CREATE INDEX IF NOT EXISTS fact_history_by_cursor
                      ON fact_cursors (domain, cursor)''')
        db.execute('''CREATE INDEX IF NOT EXISTS fact_history_by_item
                      ON fact_cursors (domain, item, cursor)''')

    def _open(self, *, write, check_same_thread=True, snapshot=True):
        mode = 'rw' if write else 'ro'
        db = sqlite3.connect(f'{self._uri}?mode={mode}', uri=True, timeout=0.1,
                             check_same_thread=check_same_thread)
        try:
            if not write:
                db.execute('PRAGMA query_only=ON')
                if snapshot:
                    db.execute('BEGIN')
            if (db.execute('PRAGMA application_id').fetchone()[0],
                    db.execute('PRAGMA user_version').fetchone()[0]) != (APPLICATION_ID, SCHEMA):
                raise sqlite3.DatabaseError('unrecognized report cache')
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def _connect(self, *, write=False):
        if write and self._writer_lock is not None:
            # Only writers share this connection. Retaining it avoids paying a
            # last-close WAL checkpoint on each small, fully durable commit.
            with self._writer_lock:
                if self._writer_closed:
                    raise sqlite3.ProgrammingError('report cache writer is closed')
                if self._writer is None:
                    db = self._open(write=True, check_same_thread=False)
                    try:
                        db.execute('PRAGMA synchronous=FULL')
                    except BaseException:
                        db.close()
                        raise
                    self._writer = db
                with self._writer as db:
                    yield db
            return
        with closing(self._open(write=write)) as db, db:
            yield db

    def close_writer(self):
        if self._writer_lock is not None:
            with self._writer_lock:
                self._writer_closed = True
                if self._writer is not None:
                    self._writer.close()
                    self._writer = None

    def close_session_readers(self):
        if self._session_readers is not None:
            self._session_readers.close()

    def initialize(self):
        self._initialize_schema()
        if self._runtime_owner is not None:
            self._prune_abandoned_runtime()
        if self._retire_paths:
            self._retire_obsolete()

    def bind_exclusive_runtime(self, *, sessions, details):
        """Only a launcher holding the checkout's lifetime lock can reclaim old runs."""
        self._runtime_owner = sessions, details

    def _prune_abandoned_runtime(self):
        sessions, details = self._runtime_owner
        with self._connect(write=True) as db:
            db.execute('DELETE FROM session_runtime WHERE run<>?', (sessions,))
            db.execute('DELETE FROM session_pending WHERE run<>?', (sessions,))
            db.execute('DELETE FROM session_live WHERE run<>?', (sessions,))
            db.execute('DELETE FROM detail_runtime WHERE run<>?', (details,))
        self._runtime_owner = None

    @staticmethod
    def _create_detail_runtime(db):
        db.execute('''CREATE TABLE detail_runtime (
            run TEXT NOT NULL, item TEXT NOT NULL, status TEXT NOT NULL, projection TEXT,
            PRIMARY KEY (run, item)
        ) WITHOUT ROWID''')

    def _initialize_schema(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.1)) as db, db:
            current_id = db.execute('PRAGMA application_id').fetchone()[0]
            current_version = db.execute('PRAGMA user_version').fetchone()[0]
            if (current_id, current_version) == (APPLICATION_ID, SCHEMA):
                if db.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                    raise sqlite3.DatabaseError('report cache requires WAL')
                return
            if current_id == APPLICATION_ID and current_version in (1, 2, 3, 4, 5, 6):
                db.execute('BEGIN IMMEDIATE')
                current_version = db.execute('PRAGMA user_version').fetchone()[0]
                if current_version == 1:
                    session_projection.create_runtime_schema(db)
                if current_version in (1, 2):
                    self._create_detail_runtime(db)
                if current_version in (1, 2, 3):
                    prompt_range.create_schema(db, upgrade=True)
                if current_version in (2, 3, 4):
                    session_projection.upgrade_runtime_schema(db)
                if current_version in (2, 3, 4, 5):
                    session_projection.add_runtime_activity_order(db)
                if current_version < 7:
                    session_projection.reconcile_ready_index(db)
                if current_version < SCHEMA:
                    db.execute(f'PRAGMA user_version={SCHEMA}')
                return
            if current_id or current_version or db.execute('SELECT 1 FROM sqlite_schema LIMIT 1').fetchone():
                raise sqlite3.DatabaseError('unrecognized report cache')
            if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                raise sqlite3.DatabaseError('report cache requires WAL')
            db.execute('BEGIN IMMEDIATE')
            if (db.execute('PRAGMA application_id').fetchone()[0],
                    db.execute('PRAGMA user_version').fetchone()[0]) == (APPLICATION_ID, SCHEMA):
                return
            db.execute('''CREATE TABLE facts (
                partition TEXT NOT NULL,
                domain TEXT NOT NULL,
                item TEXT NOT NULL,
                algorithm TEXT NOT NULL,
                revision TEXT NOT NULL,
                observed_ms INTEGER NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (partition, domain, algorithm, item)
            ) WITHOUT ROWID''')
            # Keep one cursor per current item, not an unbounded mutation log.
            # Replacing a cursor moves the item forward without duplicating payloads.
            db.execute('''CREATE TABLE fact_cursors (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT,
                partition TEXT NOT NULL,
                domain TEXT NOT NULL,
                algorithm TEXT NOT NULL,
                item TEXT NOT NULL,
                UNIQUE (partition, domain, algorithm, item)
            )''')
            db.execute('''CREATE INDEX fact_cursor_range
                          ON fact_cursors (partition, domain, algorithm, cursor)''')
            self._history_index(db)
            db.execute('CREATE TABLE report_metadata (name TEXT PRIMARY KEY) WITHOUT ROWID')
            session_projection.create_schema(db)
            session_projection.create_runtime_schema(db)
            self._create_detail_runtime(db)
            prompt_range.create_schema(db)
            db.execute(f'PRAGMA application_id={APPLICATION_ID}')
            db.execute(f'PRAGMA user_version={SCHEMA}')

    def _retire_obsolete(self):
        try:
            with self._connect() as db:
                if db.execute("SELECT 1 FROM report_metadata WHERE name='pre-report-cache-retired'").fetchone():
                    return
            complete = True
            for path, identity in self._retire_paths.items():
                try:
                    retire_cache(path, **identity)
                except (OSError, sqlite3.Error):
                    LOG.warning('obsolete_report_cache_retirement_pending: %s', path.name)
                    complete = False
            if complete:
                with self._connect(write=True) as db:
                    db.execute("INSERT OR IGNORE INTO report_metadata VALUES ('pre-report-cache-retired')")
        except (OSError, sqlite3.Error):
            LOG.warning('obsolete_report_cache_retirement_pending')

    def history_rows(self, domain):
        """Iterate every readable fact; callers select a decodable logical winner."""
        if not self.path.is_file():
            return
        with self._connect() as db:
            rows = db.execute('''SELECT item, revision, observed_ms, value, partition
                FROM facts WHERE domain=?''', (domain,))
            yield from self._historical_facts(rows)

    def history_changes(self, domain, after, *, limit=64, include_unreadable=False):
        if not self.path.is_file():
            return after, (), False
        with self._connect() as db:
            rows = db.execute('''SELECT c.cursor, f.item, f.revision, f.observed_ms, f.value, f.partition
                FROM fact_cursors AS c JOIN facts AS f USING (partition, domain, algorithm, item)
                WHERE c.domain=? AND c.cursor>? ORDER BY c.cursor LIMIT ?''',
                (domain, after, limit + 1)).fetchall()
        batch = rows[:limit]
        facts = self._historical_facts((row[1:] for row in batch), include_unreadable=include_unreadable)
        return batch[-1][0] if batch else after, tuple(facts), len(rows) > limit

    def history_item(self, domain, key, after):
        if not self.path.is_file():
            return after, ()
        with self._connect() as db:
            cursor, rows = self._history_item_rows(db, domain, key, after)
            if not rows:
                return cursor, ()
        return max((row[0] for row in rows), default=cursor), tuple(self._historical_facts(row[1:] for row in rows))

    def earliest_prompt(self, run, now):
        with self._connect() as db:
            return prompt_range.read(db, run, now)

    def record_first_prompt(self, partition, item, first):
        with self._connect(write=True) as db:
            prompt_range.save(db, partition, item, first)

    def backfill_prompt_range(self):
        with self._connect() as db:
            before = prompt_range.backfill_cursor(db)
        if before is None:
            return False
        after, batch, more = self.history_changes(prompt_range.DETAIL_DOMAIN, before,
                                                  limit=prompt_range.BACKFILL_BATCH)
        prompts = [(fact.partition, key, prompt_range.first_prompt(fact.value)) for key, fact in batch]
        with self._connect(write=True) as db:
            db.execute('BEGIN IMMEDIATE')
            if prompt_range.backfill_cursor(db) != before:
                return True  # A concurrent instance advanced the durable cursor.
            for partition, key, first in prompts:
                prompt_range.save(db, partition, key, first)
            if more:
                db.execute('UPDATE prompt_range_backfill SET cursor=? WHERE slot=1', (after,))
            else:
                db.execute('DELETE FROM prompt_range_backfill WHERE slot=1')
        return more

    @staticmethod
    def _history_item_rows(db, domain, key, after):
        cursor = db.execute('SELECT MAX(cursor) FROM fact_cursors WHERE domain=? AND item=?',
                             (domain, key)).fetchone()[0] or 0
        if cursor <= after:
            return after, ()
        rows = db.execute('''SELECT c.cursor, f.item, f.revision, f.observed_ms, f.value, f.partition
             FROM fact_cursors AS c JOIN facts AS f USING (partition, domain, algorithm, item)
             WHERE c.domain=? AND c.item=?
              ORDER BY f.observed_ms DESC, c.partition DESC, f.revision DESC''', (domain, key)).fetchall()
        return cursor, rows

    def detail_snapshot(self, domain, run, key):
        with self._connect() as db:
            frame = db.execute('SELECT status, projection FROM detail_runtime WHERE run=? AND item=?',
                               (run, key)).fetchone()
            _, rows = self._history_item_rows(db, domain, key, 0)
        return (tuple(json.loads(raw) if raw is not None else None for raw in frame) if frame else (None, None),
                tuple(fact for _, fact in self._historical_facts(row[1:] for row in rows)))

    def publish_detail_runtime(self, run, key, status, *, projection=None):
        def encode(value):
            return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':'))

        value = encode(projection) if projection is not None else None
        with self._connect(write=True) as db:
            db.execute('''INSERT INTO detail_runtime VALUES (?, ?, ?, ?)
                ON CONFLICT(run, item) DO UPDATE SET status=excluded.status,
                    projection=COALESCE(excluded.projection, detail_runtime.projection)''',
                (run, key, encode(status), value))

    def clear_detail_runtime(self, run, key=None):
        with self._connect(write=True) as db:
            if key is None:
                db.execute('DELETE FROM detail_runtime WHERE run=?', (run,))
            else:
                db.execute('DELETE FROM detail_runtime WHERE run=? AND item=?', (run, key))

    def history_cursor(self, domain):
        if not self.path.is_file():
            return 0
        with self._connect() as db:
            return db.execute('SELECT MAX(cursor) FROM fact_cursors WHERE domain=?', (domain,)).fetchone()[0] or 0

    def history_item_cursors(self, domain, keys):
        if not keys or not self.path.is_file():
            return {}
        placeholders = ','.join('?' for _ in keys)
        with self._connect() as db:
            rows = db.execute(f'''SELECT item, MAX(cursor) FROM fact_cursors
                WHERE domain=? AND item IN ({placeholders}) GROUP BY item''', (domain, *keys))
            return dict(rows)

    def history_item_count(self, domain: str) -> int:
        """Count distinct retained keys across partitions without decoding any facts."""
        with self._connect() as db:
            return db.execute('SELECT COUNT(DISTINCT item) FROM fact_cursors WHERE domain=?', (domain,)).fetchone()[0]

    @staticmethod
    def _historical_facts(rows, *, include_unreadable=False):
        for key, revision, observed, raw, partition in rows:
            try:
                value = json.loads(raw)
            except (ValueError, TypeError):
                value = None
            if isinstance(value, dict):
                yield key, ArchiveFact(revision, observed, value, partition)
            elif include_unreadable:
                yield key, UnreadableHistoryFact((observed, partition, revision))

    def publish(self, partition, domain, facts):
        return self.publish_batch(partition, {domain: facts})

    def publish_checkpoint(self, domain, facts):
        """Return detached wire values of the admitted, committed report frames."""
        committed = {}
        self._publish_batch(REPORT_CHECKPOINTS, {domain: facts}, committed=committed)
        return committed

    def publish_batch(self, partition, domains):
        if not partition:
            return False
        return self._publish_batch(partition, domains)

    def publish_account_accrual(self, partition, item, revision, observed_ms, reconcile):
        key = partition, ACCOUNT_ACCRUAL, item, EVIDENCE_ENVELOPE
        with self._connect(write=True) as db:
            db.execute('BEGIN IMMEDIATE')
            ready = db.execute('''SELECT observed_ms FROM ready_sessions WHERE item=? AND partition=?''',
                               (item, partition)).fetchone()
            if ready is not None and ready[0] >= observed_ms:
                return
            previous = db.execute('''SELECT observed_ms, value FROM facts
                WHERE partition=? AND domain=? AND item=? AND algorithm=?''', key).fetchone()
            if previous is not None and previous[0] > observed_ms:
                return
            value = reconcile(previous[1] if previous is not None else None)
            if value is None:
                return
            raw = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
            changed = self._save_fact(db, (*key, revision, observed_ms, raw))
        if changed:
            self.note_publication((ACCOUNT_ACCRUAL,))

    def retire_account_accrual(self, partition, roots, observed_ms, cutoff):
        with self._connect(write=True) as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('''SELECT partition, domain, item, algorithm, observed_ms FROM facts
                WHERE domain=? AND (partition=? OR observed_ms<?)''',
                (ACCOUNT_ACCRUAL, partition, cutoff)).fetchall()
            retired = [row[:4] for row in rows if row[4] < cutoff or (
                row[0] == partition and row[2] not in roots and row[4] <= observed_ms)]
            for key in retired:
                self._delete_fact(db, key)
        if retired:
            self.note_publication((ACCOUNT_ACCRUAL,))

    @staticmethod
    def _delete_fact(db, key):
        db.execute('DELETE FROM facts WHERE partition=? AND domain=? AND item=? AND algorithm=?', key)
        db.execute('DELETE FROM fact_cursors WHERE partition=? AND domain=? AND item=? AND algorithm=?', key)

    def publish_session(self, partition, domains, item, keys, last_at, latest_at, *, run=None,
                        settle_account_accrual=False):
        if not partition:
            return False
        return self._publish_batch(partition, domains, ready_session=(item, keys, last_at, latest_at, run),
                                   settle_account_accrual=settle_account_accrual)

    def unindexed_session_facts(self):
        with self._connect() as db:
            rows = db.execute('''SELECT item, revision, observed_ms, value, partition
                FROM facts AS f WHERE domain=? AND algorithm=?
                  AND NOT EXISTS (SELECT 1 FROM ready_sessions WHERE item=f.item)
                ORDER BY observed_ms DESC, partition DESC, revision DESC''',
                (session_projection.SESSIONS_DOMAIN, EVIDENCE_ENVELOPE))
            yield from self._historical_facts(rows)

    def restore_ready_session(self, key, fact, keys, last_at, latest_at, *, evidence_domains):
        """Reindex retained, acquired history without replacing a concurrent publication."""
        scope = fact.partition, key, EVIDENCE_ENVELOPE, fact.revision
        with self._connect(write=True) as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM ready_sessions WHERE item=?', (key,)).fetchone():
                return True
            domains = {row[0] for row in db.execute('''SELECT domain FROM facts
                WHERE partition=? AND item=? AND algorithm=? AND revision=?
                  AND (domain<>? OR observed_ms=?)''',
                (*scope, session_projection.SESSIONS_DOMAIN, fact.observed_ms))}
            if not domains.issuperset((*evidence_domains, session_projection.SESSIONS_DOMAIN)):
                return False
            updated = session_projection.save_ready(
                db, key, fact.partition, EVIDENCE_ENVELOPE, fact.revision, fact.observed_ms, keys, last_at, latest_at)
        if updated:
            times = tuple(at for at in (last_at, latest_at) if at is not None)
            self.note_publication((session_projection.SESSIONS_DOMAIN,), session_times=times or None)
        return updated

    def indexed_session_ids(self):
        with self._connect() as db:
            return {item for item, in db.execute('SELECT item FROM ready_sessions')}

    def rewrite_session_fact(self, key, before, value, *, times):
        """Replace an unchanged projection only; do not move its ready index."""
        def encode(data):
            return json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(',', ':'))

        scope = before.partition, session_projection.SESSIONS_DOMAIN, key, EVIDENCE_ENVELOPE
        with self._connect(write=True) as db:
            updated = db.execute('''UPDATE facts SET value=?
                WHERE partition=? AND domain=? AND item=? AND algorithm=?
                AND revision=? AND observed_ms=? AND value=?''',
                (encode(value), *scope, before.revision, before.observed_ms, encode(before.value))).rowcount
            if updated:
                db.execute('INSERT OR REPLACE INTO fact_cursors (partition, domain, item, algorithm) VALUES (?, ?, ?, ?)',
                           scope)
        if updated:
            self.note_publication((session_projection.SESSIONS_DOMAIN,), session_times=times)
        return bool(updated)

    def ready_sessions_page(self, **page):
        with self._connect() as db:
            total, offset, values = session_projection.read_ready(db, **page)
            return total, offset, tuple(self._historical_facts(values))

    def next_ready_activity(self, now):
        with self._connect() as db:
            return session_projection.next_ready_activity(db, now)

    def sessions_page(self, **page):
        # The page is one fully consumed SELECT. There is no read transaction
        # between leases; schema setup and retirement belong to initialize().
        connection = self._session_readers.borrow() if self._session_readers is not None else self._connect()
        with connection as db:
            total, offset, values, live, cached, runtime, pending = session_projection.read_runtime_page(db, **page)
            return total, offset, tuple(self._historical_facts(values)), live, cached, runtime, pending

    def update_sessions_runtime(self, run, *, state, terminal, reset_pending, pending, live):
        times = None
        with self._connect(write=True) as db:
            db.execute('BEGIN IMMEDIATE')
            if self.notify_sessions is not None and not live and not reset_pending and len(pending) <= 64:
                previous = db.execute('SELECT state, terminal FROM session_runtime WHERE run=?', (run,)).fetchone()
                if previous == (state, terminal):
                    times = self._pending_times(db, run, pending)
            session_projection.update_runtime(db, run, state=state, terminal=terminal, reset_pending=reset_pending,
                                              pending=pending, live=live)
        if self.schedule_session_expiries is not None and live:
            self.schedule_session_expiries(
                value[1] + session_projection.TERMINAL_HIGHLIGHT_MS
                for value in live.values() if value is not None and value[1] is not None)
        self.note_publication((session_projection.SESSIONS_DOMAIN,), session_times=times)

    @staticmethod
    def _pending_times(db, run, pending):
        times = []
        for key, current in pending.items():
            previous = db.execute('SELECT activity_ms FROM session_pending WHERE run=? AND item=?',
                                  (run, key)).fetchone()
            for value in (previous, current):
                if value is None:
                    continue
                if value[0] is None:
                    return None
                times.append(value[0])
        return tuple(times)

    def close_sessions_runtime(self, run):
        with self._connect(write=True) as db:
            session_projection.close_runtime(db, run)

    @staticmethod
    def _save_fact(db, value):
        changed = db.execute('''INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(partition, domain, algorithm, item) DO UPDATE SET
                revision=excluded.revision, observed_ms=excluded.observed_ms, value=excluded.value
            WHERE facts.revision<>excluded.revision OR facts.value<>excluded.value''', value).rowcount
        if changed:
            db.execute('INSERT OR REPLACE INTO fact_cursors (partition, domain, item, algorithm) VALUES (?, ?, ?, ?)',
                       value[:4])
        else:
            db.execute('''UPDATE facts SET observed_ms=?
                WHERE partition=? AND domain=? AND item=? AND algorithm=? AND observed_ms<?''',
                (value[5], *value[:4], value[5]))
        return changed

    def _publish_batch(self, partition, domains, *, ready_session=None, committed=None,
                       settle_account_accrual=False):
        values = [(partition, domain, key, EVIDENCE_ENVELOPE, fact.revision, fact.observed_ms,
                    json.dumps(fact.value, ensure_ascii=True, allow_nan=False, separators=(',', ':')))
                   for domain, facts in domains.items() for key, fact in facts.items()]
        changed = set()
        session_times = None
        ready = ready_session is None
        with self._connect(write=True) as db:
            db.execute('BEGIN IMMEDIATE')
            admitted = []
            for value in values:
                previous = db.execute('''SELECT revision, observed_ms FROM facts
                    WHERE partition=? AND domain=? AND item=? AND algorithm=?''', value[:4]).fetchone()
                if previous is not None:
                    old_revision, old_observed = previous
                    if old_observed >= value[5] and old_revision != value[4]:
                        return False
                    if old_observed > value[5]:
                        continue  # Same revision: keep newer detail, don't lose other domains.
                admitted.append(value)
            for value in admitted:
                if self._save_fact(db, value):
                    changed.add(value[1])
                    if value[1] == prompt_range.DETAIL_DOMAIN:
                        first = prompt_range.first_prompt(domains[value[1]][value[2]].value)
                        prompt_range.save(db, partition, value[2], first)
                if ready_session is not None and value[1] == session_projection.SESSIONS_DOMAIN:
                    item, keys, last_at, latest_at, run = ready_session
                    if item == value[2]:
                        if self.notify_sessions is not None:
                            previous = db.execute('SELECT last_activity_ms, latest_activity_ms '
                                                  'FROM ready_sessions WHERE item=?', (item,)).fetchone()
                            pending = self._pending_times(db, run, {item: None}) if run is not None else ()
                            if pending is not None:
                                session_times = (*pending, *(at for at in
                                    (*previous, last_at, latest_at) if at is not None)) if previous else (
                                    *pending, *(at for at in (last_at, latest_at) if at is not None))
                        ready = session_projection.save_ready(db, item, partition, value[3], value[4], value[5],
                                                               keys, last_at, latest_at)
                        if ready and settle_account_accrual:
                            accrual = partition, ACCOUNT_ACCRUAL, item, value[3]
                            exists = db.execute('''SELECT 1 FROM facts WHERE
                                partition=? AND domain=? AND item=? AND algorithm=? AND observed_ms<=?''',
                                (*accrual, value[5])).fetchone()
                            if exists:
                                self._delete_fact(db, accrual)
                                changed.add(ACCOUNT_ACCRUAL)
                        if run is not None and ready:
                            removed = db.execute('DELETE FROM session_pending WHERE run=? AND item=?', (run, item))
                            if removed.rowcount:
                                changed.add(session_projection.SESSIONS_DOMAIN)
        if changed:
            self.note_publication(changed, session_times=session_times)
        if committed is not None:
            committed.update((key, fact) for key, fact in self._historical_facts(
                (key, revision, observed, raw, partition)
                for partition, _, key, _, revision, observed, raw in admitted))
        return ready
