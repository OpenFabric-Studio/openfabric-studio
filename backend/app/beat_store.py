"""CAS beat documents and immutable revisions in the existing SQLite library."""
from __future__ import annotations

from datetime import datetime, timezone
import sqlite3
import uuid

from pydantic import TypeAdapter, ValidationError

from . import db
from .beat_compile import event_fraction
from .beat_contracts import (BeatCreateRequest, BeatDocument, BeatDocumentSummary, BeatEasyRequest, BeatError,
    BeatHumanizeRequest, BeatId, BeatLane, BeatMeter, BeatPattern, BeatRevisionInfo, BeatStep,
    BeatVariationRequest, PatternPlacement, canonical_json, document_sha256, manifest_sha256)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def migrate(connection: sqlite3.Connection) -> None:
    """Atomic additive migration; never commit a caller's surrounding transaction."""
    exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='beat_schema_version'").fetchone()
    if exists is not None:
        row = connection.execute('SELECT version FROM beat_schema_version WHERE id=1').fetchone()
        if row is not None and row[0] > 1:
            raise BeatError('beat_storage_unavailable')
    connection.execute('SAVEPOINT beat_migration')
    try:
        connection.execute('CREATE TABLE IF NOT EXISTS beat_schema_version (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL CHECK(version>=1))')
        connection.execute("CREATE TABLE IF NOT EXISTS beat_documents (id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>=0), body_json TEXT NOT NULL CHECK(json_valid(body_json)), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN(0,1)))")
        connection.execute('CREATE TABLE IF NOT EXISTS beat_revisions (beat_id TEXT NOT NULL REFERENCES beat_documents(id), revision INTEGER NOT NULL CHECK(revision>=0), body_json TEXT NOT NULL CHECK(json_valid(body_json)), body_sha256 TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(beat_id,revision))')
        connection.execute('CREATE TABLE IF NOT EXISTS beat_render_jobs (id TEXT PRIMARY KEY, beat_id TEXT NOT NULL REFERENCES beat_documents(id), beat_revision INTEGER NOT NULL, request_hash TEXT NOT NULL, payload_json TEXT NOT NULL CHECK(json_valid(payload_json)), document_json TEXT NOT NULL CHECK(json_valid(document_json)), kit_json TEXT NOT NULL CHECK(json_valid(kit_json)), worker_identity_json TEXT CHECK(worker_identity_json IS NULL OR json_valid(worker_identity_json)), created_at TEXT NOT NULL, track_id INTEGER UNIQUE REFERENCES tracks(id) ON DELETE SET NULL, FOREIGN KEY(beat_id,beat_revision) REFERENCES beat_revisions(beat_id,revision))')
        connection.execute('CREATE INDEX IF NOT EXISTS beat_render_jobs_beat ON beat_render_jobs(beat_id,created_at)')
        connection.execute('CREATE TABLE IF NOT EXISTS beat_submissions (submission_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES beat_render_jobs(id))')
        connection.execute('INSERT OR IGNORE INTO beat_schema_version(id,version) VALUES(1,1)')
        connection.execute('RELEASE beat_migration')
    except BaseException:
        connection.execute('ROLLBACK TO beat_migration')
        connection.execute('RELEASE beat_migration')
        raise


def _connection() -> sqlite3.Connection:
    return db.get_db()


def _identifier(value: str) -> str:
    try:
        return TypeAdapter(BeatId).validate_python(value)
    except ValidationError as exc:
        raise BeatError('beat_pattern_invalid') from exc


def _owned(document: BeatDocument, identifier: str, revision: int) -> BeatDocument:
    try:
        return BeatDocument.model_validate({**document.model_dump(), 'id': identifier, 'revision': revision})
    except ValidationError as exc:
        raise BeatError('beat_pattern_invalid') from exc


def _revision(connection: sqlite3.Connection, document: BeatDocument, timestamp: str) -> None:
    connection.execute('INSERT INTO beat_revisions(beat_id,revision,body_json,body_sha256,created_at) VALUES(?,?,?,?,?)',
        (document.id, document.revision, canonical_json(document).decode('ascii'), document_sha256(document), timestamp))


def insert_document(connection: sqlite3.Connection, document: BeatDocument, timestamp: str) -> BeatDocument:
    """Insert owned metadata and its revision inside the caller's transaction."""
    document = _owned(document, uuid.uuid4().hex, 0)
    connection.execute('INSERT INTO beat_documents(id,revision,body_json,created_at,updated_at) VALUES(?,?,?,?,?)',
        (document.id, 0, canonical_json(document).decode('ascii'), timestamp, timestamp))
    _revision(connection, document, timestamp)
    return document


def create(document: BeatDocument) -> BeatDocument:
    connection, timestamp = _connection(), now()
    connection.execute('BEGIN IMMEDIATE')
    try:
        document = insert_document(connection, document, timestamp)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return document


def create_document(request: BeatCreateRequest) -> BeatDocument:
    from .beat_render import load_kit
    from .beat_compile import compile_events
    if request.document is not None:
        candidate = request.document
        kit = load_kit(candidate.kit_id, candidate.kit_manifest_sha256)
        compile_events(candidate, 48000, kit)
        return create(candidate)
    kit = load_kit(request.kit_id)
    lanes: list[BeatLane] = []
    for index in range(8):
        instrument = kit.instruments[index % len(kit.instruments)]
        indexes = [0, 8] if index == 0 else [4, 12] if index == 1 else list(range(0, 16, 2)) if index == 2 else []
        lanes.append(BeatLane(lane_id=f'lane-{index}', label=instrument.label, instrument_id=instrument.instrument_id,
            role=instrument.role, steps=[BeatStep(index=step, velocity=100 if index < 2 else 70) for step in indexes]))
    candidate = BeatDocument(id=uuid.uuid4().hex, revision=0, title=request.title, bpm=request.bpm, seed=request.seed,
        kit_id=kit.kit_id, kit_manifest_sha256=manifest_sha256(kit),
        patterns=[BeatPattern(id='A', meter=BeatMeter(numerator=4, denominator=4), lanes=lanes)],
        chain=[PatternPlacement(pattern_id='A')])
    compile_events(candidate, 48000, kit)
    return create(candidate)


def _summary(document: BeatDocument) -> BeatDocumentSummary:
    row = _connection().execute('SELECT updated_at FROM beat_documents WHERE id=? AND archived=0', (document.id,)).fetchone()
    if row is None:
        raise BeatError('beat_storage_unavailable')
    return BeatDocumentSummary(id=document.id, revision=document.revision, title=document.title, bpm=document.bpm, updated_at=row['updated_at'])


def _easy_title(title: str, suffix: str) -> str:
    return f'{title[:120 - len(suffix)]}{suffix}'


def _phrase_shape(total: int) -> tuple[int, int]:
    for size in (4, 2, 1):
        if total % size == 0:
            return size, total // size
    return 1, total


def _place(bucket: dict[int, tuple[int, float]], index: int, velocity: int, offset: float = 0) -> None:
    if index < 0 or velocity <= 0:
        return
    current = bucket.get(index)
    if current is None or velocity > current[0]:
        bucket[index] = (velocity, offset)


def _lane_steps(bucket: dict[int, tuple[int, float]]) -> list[BeatStep]:
    return [BeatStep(index=index, velocity=velocity, offset_steps=offset) for index, (velocity, offset) in sorted(bucket.items())]


def _hiphop_drums(seed: int, index: int, phrase_bars: int, trap: bool) -> dict[str, list[BeatStep]]:
    """Boom-bap or a straighter pocket. Space is left for a vocal."""
    lanes: dict[str, dict[int, tuple[int, float]]] = {name: {} for name in ('kick', 'snare', 'closed-hat', 'open-hat', 'clap', 'rim', 'tom', 'shaker')}
    for bar in range(phrase_bars):
        origin = bar * 16
        last = bar == phrase_bars - 1 and phrase_bars > 1
        pocket = seed % 4
        if trap:
            kicks = (
                [(0, 122), (6, 96), (10, 104)],
                [(0, 124), (7, 88), (8, 112)],
                [(0, 120), (3, 74), (10, 108), (14, 92)],
                [(0, 118), (4, 64), (11, 100), (14, 84)],
            )[pocket]
        else:
            kicks = (
                [(0, 120), (10, 100)],
                [(0, 118), (6, 92), (10, 108)],
                [(0, 122), (3, 70), (8, 104), (14, 80)],
                [(0, 116), (7, 96), (12, 90)],
            )[pocket]
        if not trap and bar == 2 and pocket == 0:
            kicks.append((14, 78))
        if last:
            kicks = [(0, 116), (8, 90), (14, 120)]
        for step, velocity in kicks:
            _place(lanes['kick'], origin + step, velocity)
        if last:
            for step, velocity in ((4, 90), (12, 70), (13, 84), (14, 98), (15, 112)):
                _place(lanes['snare'], origin + step, velocity)
            for step, velocity in ((8, 70), (10, 84), (12, 98), (14, 112)):
                _place(lanes['tom'], origin + step, velocity)
        else:
            for step, velocity in ((4, 112), (12, 108)):
                _place(lanes['snare'], origin + step, velocity)
                _place(lanes['clap'], origin + step, 64)
            if bar == 1:
                _place(lanes['snare'], origin + 7, 40)
                _place(lanes['snare'], origin + 15, 44)
        hat_steps = range(16) if trap and pocket % 2 == 0 else range(0, 16, 2)
        for step in hat_steps:
            if last and step > 8:
                continue
            velocity = 74 if step % 4 == 0 else 48 if trap else 60
            _place(lanes['closed-hat'], origin + step, velocity, ((seed + step + bar) % 5 - 2) * 0.012)
        if not trap and not last and bar % 2 == pocket % 2:
            _place(lanes['open-hat'], origin + (10 if pocket > 1 else 14), 78)
            lanes['closed-hat'].pop(origin + (10 if pocket > 1 else 14), None)
        if not trap:
            for step in range(1, 16, 4):
                _place(lanes['shaker'], origin + step, 36)
    return {name: _lane_steps(bucket) for name, bucket in lanes.items()}


def _style_drums(style: str, seed: int, index: int, phrase_bars: int, straight: bool) -> dict[str, list[BeatStep]]:
    """A drum phrase whose pocket matches the style. The last bar answers with a fill."""
    if style == 'hiphop':
        return _hiphop_drums(seed, index, phrase_bars, straight)
    lanes: dict[str, dict[int, tuple[int, float]]] = {name: {} for name in ('kick', 'snare', 'closed-hat', 'open-hat', 'clap', 'rim', 'tom', 'shaker')}
    variant = seed % 4
    for bar in range(phrase_bars):
        origin = bar * 16
        last = bar == phrase_bars - 1 and phrase_bars > 1
        if style == 'house':
            kicks = [(step, 118) for step in (0, 4, 8, 12)]
            if variant == 1:
                kicks.append((14, 84))
            snares: list[tuple[int, int]] = []
            claps = [(4, 100), (12, 100)] if variant != 2 else [(4, 108), (12, 90), (14, 72)]
            hats = [(step, 64) for step in ((2, 6, 10, 14) if variant != 3 else (2, 6, 10))]
        elif style == 'disco':
            kicks = [(step, 120) for step in (0, 4, 8, 12)]
            if variant == 1:
                kicks.append((14, 90))
            elif variant == 2:
                kicks.append((6, 78))
            snares = []
            claps = [(4, 108), (12, 112)] if variant != 2 else [(4, 110), (10, 84), (12, 104)]
            hats = [(0, 58), (8, 58)] if variant == 3 else []
            for step in ((2, 6, 10, 14), (2, 6, 14), (6, 14), (2, 6, 10, 14))[variant]:
                _place(lanes['open-hat'], origin + step, 88)
        elif style == 'techno':
            kicks = [(step, 124) for step in (0, 4, 8, 12)]
            if variant == 1:
                kicks.append((10, 80))
            snares = []
            claps = [(4, 102), (12, 106)] if variant != 3 else [(4, 70), (12, 114)]
            if variant == 1:
                hats = [(step, 80) for step in (2, 6, 10, 14)]
            elif variant == 2:
                hats = [(step, 70 if step % 4 == 0 else 50) for step in range(0, 16, 2)]
            elif variant == 3:
                hats = [(step, 64) for step in range(16) if step % 4]
            else:
                hats = [(step, 74 if step % 4 == 0 else 46) for step in range(16)]
        elif style == 'reggae':
            kicks = [(8, 116)]
            snares = [(8, 108)]
            claps = []
            hats = [(step, 70) for step in (2, 6, 10, 14)]
            _place(lanes['rim'], origin + 4, 72)
            _place(lanes['rim'], origin + 12, 72)
        elif style == 'latin':
            kicks = [(0, 114), (6, 96), (10, 104)]
            snares = [(4, 80)]
            claps = []
            hats = [(step, 58) for step in range(0, 16, 2)]
            for step, velocity in ((3, 90), (6, 76), (10, 96), (12, 84)):
                _place(lanes['rim'], origin + step, velocity)
            for step, velocity in ((2, 70), (7, 84), (11, 78), (15, 66)):
                _place(lanes['tom'], origin + step, velocity)
        elif style == 'rock':
            kicks = ([(0, 120), (8, 114)], [(0, 120), (8, 116), (10, 88)], [(0, 122), (6, 80), (8, 112)], [(0, 118), (8, 110), (14, 92)])[variant]
            snares = [(4, 118), (12, 116)]
            claps = []
            hats = [(step, 86 if step % 4 == 0 else 64) for step in range(0, 16, 2 if variant != 3 else 1)]
        elif style == 'rnb':
            kicks = [(0, 104), (8, 96), (11, 78)]
            snares = [(4, 100), (12, 98), (7, 42), (15, 40)]
            claps = []
            hats = [(step, 52 if step % 2 else 36) for step in range(16)]
            _place(lanes['rim'], origin + 4, 48)
        else:
            kicks = [(0, 116), (8, 112)]
            snares = [(4, 110), (12, 108)]
            claps = [(4, 96), (12, 96)]
            hats = [(step, 80 if step % 4 == 0 else 58) for step in range(0, 16, 2)]
            _place(lanes['open-hat'], origin + 10, 74)
        if last and style not in ('reggae', 'disco', 'techno'):
            kicks = [(0, 112), (8, 90)]
            snares = [(12, 72), (13, 84), (14, 98), (15, 112)]
            for step, velocity in ((8, 72), (10, 88), (12, 100), (14, 114)):
                _place(lanes['tom'], origin + step, velocity)
        for step, velocity in kicks:
            _place(lanes['kick'], origin + step, velocity)
        for step, velocity in snares:
            _place(lanes['snare'], origin + step, velocity)
        for step, velocity in claps:
            _place(lanes['clap'], origin + step, velocity)
        for step, velocity in hats:
            if origin + step not in lanes['open-hat']:
                _place(lanes['closed-hat'], origin + step, velocity, ((seed + step + bar) % 5 - 2) * 0.01)
        if style == 'house' and not last:
            _place(lanes['open-hat'], origin + 14, 80)
            lanes['closed-hat'].pop(origin + 14, None)
    return {name: _lane_steps(bucket) for name, bucket in lanes.items()}


def _phrase_hits(seed: int, index: int, phrase_bars: int, style: str = 'drums', trap: bool = False) -> dict[str, list[BeatStep]]:
    """A short drum phrase with a fill, not one bar copied until the beat ends."""
    if style != 'drums':
        return _style_drums(style, seed, index, phrase_bars, trap)
    choice = (seed + index * 17) % 5
    lanes: dict[str, dict[int, tuple[int, float]]] = {name: {} for name in ('kick', 'snare', 'closed-hat', 'open-hat', 'clap', 'rim', 'tom', 'shaker')}
    for bar in range(phrase_bars):
        origin = bar * 16
        last = bar == phrase_bars - 1 and phrase_bars > 1
        answer = bar == 1 and phrase_bars > 2
        if choice == 0:
            kicks = [(0, 116), (4, 88), (8, 114), (12, 86)]
        elif choice == 1:
            kicks = [(0, 118), (6, 102), (10, 108)]
        elif choice == 2:
            kicks = [(0, 120), (10, 94)]
        elif choice == 3:
            kicks = [(0, 116), (3, 84), (8, 112), (11, 90)]
        else:
            kicks = [(0, 114), (7, 82), (8, 110), (14, 78)]
        if last:
            kicks = [(0, 112), (8, 100), (14, 118)]
        for step, velocity in kicks:
            _place(lanes['kick'], origin + step, velocity)
        if choice == 2 and not last:
            snares = [(8, 116)]
        elif last:
            snares = [(4, 96), (12, 72), (13, 82), (14, 96), (15, 110)]
        else:
            snares = [(4, 112), (12, 110)]
            if answer:
                snares.extend(((3, 42), (11, 46)))
        for step, velocity in snares:
            _place(lanes['snare'], origin + step, velocity)
        if last:
            hats = [(0, 76), (2, 52), (4, 70), (6, 48)]
            _place(lanes['open-hat'], origin + 10, 88)
            for step, velocity in ((8, 74), (10, 86), (12, 98), (14, 112)):
                _place(lanes['tom'], origin + step, velocity)
        elif choice == 1:
            hats = [(step, 78 if step % 4 == 0 else 46) for step in range(16)]
        else:
            hats = [(step, 82 if step % 4 == 0 else 58) for step in range(0, 16, 2)]
            _place(lanes['open-hat'], origin + (14 if bar % 2 else 10), 76)
        for step, velocity in hats:
            if (origin + step) not in lanes['open-hat']:
                nudge = ((seed + step + bar) % 5 - 2) * 0.01
                _place(lanes['closed-hat'], origin + step, velocity, nudge)
        if choice in (0, 3) and not last:
            for step in (4, 12):
                _place(lanes['clap'], origin + step, 86)
        if choice == 2:
            _place(lanes['rim'], origin + 8, 64)
        if choice in (1, 4) and not last:
            for step in range(1, 16, 4):
                _place(lanes['shaker'], origin + step, 44)
    return {name: _lane_steps(bucket) for name, bucket in lanes.items()}


def _groove_variations(request: BeatEasyRequest) -> list[BeatDocumentSummary]:
    """Eight-bar drum grooves on the starter kit. A region does not add regional instruments."""
    from .beat_render import load_kit
    kit = load_kit('procedural-core')
    drums = [item for item in kit.instruments if not item.pitched][:8]
    if len(drums) < 8:
        raise BeatError('beat_instrument_missing')
    created: list[BeatDocumentSummary] = []
    for index in range(request.count):
        seed = (request.seed + index * 104729) % 2147483647
        phrase_bars, repeats = _phrase_shape(request.bars)
        hits = _phrase_hits(seed, index, phrase_bars, request.style, trap=request.style == 'hiphop' and request.swing <= 0.5)
        lanes = [BeatLane(lane_id=f'lane-{lane_index}', label=instrument.label, instrument_id=instrument.instrument_id,
            role='drum', steps=hits.get(instrument.instrument_id, [])) for lane_index, instrument in enumerate(drums)]
        suffix = '' if request.count == 1 else f' {index + 1}'
        document = BeatDocument(id='a' * 32, revision=0, title=_easy_title(request.title, suffix), bpm=request.bpm, seed=seed,
            kit_id=kit.kit_id, kit_manifest_sha256=manifest_sha256(kit),
            global_swing=0.62 if request.style in ('hiphop', 'rnb', 'reggae', 'latin') and request.swing > 0.5 else request.swing,
            renderer_version='beat-render-v1' if request.style == 'drums' else f'beat-{request.style}-v1',
            patterns=[BeatPattern(id='A', bars=phrase_bars, meter=BeatMeter(numerator=4, denominator=4), steps_per_quarter=4, lanes=lanes)],
            chain=[PatternPlacement(pattern_id='A', repeats=repeats)])
        created.append(_summary(create_document(BeatCreateRequest(document=document))))
    return created


def create_easy_variations(request: BeatEasyRequest) -> list[BeatDocumentSummary]:
    """Save independent drum-machine grooves. Recorded regional instruments are not used."""
    return _groove_variations(request)


def get(identifier: str) -> BeatDocument:
    row = _connection().execute('SELECT body_json FROM beat_documents WHERE id=? AND archived=0', (_identifier(identifier),)).fetchone()
    if row is None:
        raise BeatError('beat_not_found')
    return BeatDocument.model_validate_json(row['body_json'])


def get_revision(identifier: str, revision: int) -> BeatDocument:
    row = _connection().execute('SELECT body_json,body_sha256 FROM beat_revisions WHERE beat_id=? AND revision=?',
        (_identifier(identifier), revision)).fetchone()
    if row is None:
        raise BeatError('beat_not_found')
    document = BeatDocument.model_validate_json(row['body_json'])
    if document_sha256(document) != row['body_sha256'] or document.id != identifier or document.revision != revision:
        raise BeatError('beat_storage_unavailable')
    return document


def list_documents() -> list[BeatDocumentSummary]:
    rows = _connection().execute('SELECT id,revision,body_json,updated_at FROM beat_documents WHERE archived=0 ORDER BY updated_at DESC,rowid DESC LIMIT 1000').fetchall()
    result: list[BeatDocumentSummary] = []
    for row in rows:
        document = BeatDocument.model_validate_json(row['body_json'])
        result.append(BeatDocumentSummary(id=document.id, revision=document.revision, title=document.title,
            bpm=document.bpm, updated_at=row['updated_at']))
    return result


def revisions(identifier: str) -> list[BeatRevisionInfo]:
    rows = _connection().execute('SELECT revision,body_json,body_sha256,created_at FROM beat_revisions WHERE beat_id=? ORDER BY revision DESC LIMIT 1000', (_identifier(identifier),)).fetchall()
    return [BeatRevisionInfo(revision=row['revision'], document_sha256=row['body_sha256'],
        title=BeatDocument.model_validate_json(row['body_json']).title, created_at=row['created_at']) for row in rows]


def update(identifier: str, expected_revision: int, document: BeatDocument) -> BeatDocument:
    identifier = _identifier(identifier)
    document = _owned(document, identifier, expected_revision + 1)
    connection, timestamp = _connection(), now()
    connection.execute('BEGIN IMMEDIATE')
    try:
        changed = connection.execute('UPDATE beat_documents SET revision=revision+1,body_json=?,updated_at=? WHERE id=? AND revision=? AND archived=0',
            (canonical_json(document).decode('ascii'), timestamp, identifier, expected_revision))
        if changed.rowcount != 1:
            raise BeatError('beat_revision_conflict')
        _revision(connection, document, timestamp)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return document


def restore(identifier: str, expected_revision: int, revision: int) -> BeatDocument:
    return update(identifier, expected_revision, get_revision(identifier, revision))


def purge(identifier: str, expected_revision: int) -> list[str]:
    """Delete one beat and its revision and render rows. Returns the removed render ids."""
    identifier = _identifier(identifier)
    connection = _connection()
    connection.execute('BEGIN IMMEDIATE')
    try:
        row = connection.execute('SELECT revision FROM beat_documents WHERE id=? AND archived=0', (identifier,)).fetchone()
        if row is None:
            raise BeatError('beat_not_found')
        if row['revision'] != expected_revision:
            raise BeatError('beat_revision_conflict')
        render_ids = [item['id'] for item in connection.execute('SELECT id FROM beat_render_jobs WHERE beat_id=?', (identifier,))]
        if render_ids:
            connection.execute(f'DELETE FROM beat_submissions WHERE job_id IN ({",".join("?" * len(render_ids))})', render_ids)
            connection.execute('DELETE FROM beat_render_jobs WHERE beat_id=?', (identifier,))
        connection.execute('DELETE FROM beat_revisions WHERE beat_id=?', (identifier,))
        connection.execute('DELETE FROM beat_documents WHERE id=?', (identifier,))
        connection.commit()
        return render_ids
    except BaseException:
        connection.rollback()
        raise


def archive(identifier: str, expected_revision: int) -> None:
    connection = _connection()
    connection.execute('BEGIN IMMEDIATE')
    try:
        changed = connection.execute('UPDATE beat_documents SET archived=1,updated_at=? WHERE id=? AND revision=? AND archived=0',
            (now(), _identifier(identifier), expected_revision))
        if changed.rowcount != 1:
            raise BeatError('beat_revision_conflict')
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _pattern(document: BeatDocument, pattern_id: str) -> BeatPattern:
    for pattern in document.patterns:
        if pattern.id == pattern_id:
            return pattern
    raise BeatError('beat_pattern_invalid')


def humanize(identifier: str, request: BeatHumanizeRequest) -> BeatDocument:
    document = get(identifier)
    pattern = _pattern(document, request.pattern_id)
    known = {lane.lane_id for lane in pattern.lanes}
    if len(set(request.lane_ids)) != len(request.lane_ids) or not set(request.lane_ids) <= known:
        raise BeatError('beat_pattern_invalid')
    lanes: list[BeatLane] = []
    for lane in pattern.lanes:
        steps: list[BeatStep] = []
        for step in lane.steps:
            coordinate = (pattern.id, lane.lane_id, 0, step.index)
            timing = (event_fraction(document.seed, coordinate, 'timing') * 2 - 1) * request.timing_steps
            velocity = round((event_fraction(document.seed, coordinate, 'velocity') * 2 - 1) * request.velocity)
            steps.append(step.model_copy(update={'offset_steps': max(-0.5, min(0.5, step.offset_steps + timing)),
                'velocity': max(1, min(127, step.velocity + velocity))}) if lane.lane_id in request.lane_ids else step)
        lanes.append(lane.model_copy(update={'steps': steps}))
    changed = pattern.model_copy(update={'lanes': lanes})
    return update(identifier, request.expected_revision, document.model_copy(update={'patterns': [
        changed if item.id == changed.id else item for item in document.patterns]}))


def variation(identifier: str, request: BeatVariationRequest) -> BeatDocument:
    document = get(identifier)
    pattern = _pattern(document, request.pattern_id)
    lanes: list[BeatLane] = []
    count = pattern.bars * pattern.grid_size(pattern.meter, pattern.steps_per_quarter)
    for lane in pattern.lanes:
        existing = {step.index: step for step in lane.steps}
        steps = [existing.get(index, BeatStep(index=index, velocity=75)) for index in range(count)
            if index in existing or event_fraction(request.seed, (pattern.id, lane.lane_id, 0, index), 'probability') < 0.12]
        lanes.append(lane.model_copy(update={'steps': steps}))
    changed = pattern.model_copy(update={'lanes': lanes})
    return update(identifier, request.expected_revision, document.model_copy(update={'seed': request.seed,
        'patterns': [changed if item.id == changed.id else item for item in document.patterns]}))
