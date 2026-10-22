"""Beat revisions use isolated SQLite transactions and retain old snapshots."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from app import beat_store, db
from app.beat_contracts import BeatEasyRequest, BeatError, BeatHumanizeRequest, BeatVariationRequest
from app.beat_contracts_test import document_fixture


class BeatStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, '_db', None))
        self.enterContext(patch.object(db, 'DATA_DIR', self.root))
        self.enterContext(patch.object(db, 'FILES_DIR', self.root / 'files'))
        self.enterContext(patch.object(db, 'DB_PATH', self.root / 'catalog.db'))
        self.connection = db.get_db()
        beat_store.migrate(self.connection)

    def tearDown(self) -> None:
        self.connection.close()

    def test_server_identity_revision_cas_and_old_snapshot_survive_updates(self) -> None:
        original = document_fixture().model_copy(update={'revision': 700})
        created = beat_store.create(original)
        self.assertNotEqual(created.id, original.id)
        self.assertEqual(created.revision, 0)
        changed = beat_store.update(created.id, 0, created.model_copy(update={'title': 'Edited', 'id': 'f' * 32, 'revision': 900}))
        self.assertEqual((changed.id, changed.revision, changed.title), (created.id, 1, 'Edited'))
        self.assertEqual(beat_store.get_revision(created.id, 0).title, original.title)
        with self.assertRaises(BeatError) as stale:
            beat_store.update(created.id, 0, created)
        self.assertEqual(stale.exception.code, 'beat_revision_conflict')
        self.assertEqual(beat_store.get(created.id), changed)

    def test_future_schema_refuses_without_mutation_or_committing_callers_transaction(self) -> None:
        connection = sqlite3.connect(':memory:')
        try:
            connection.execute('CREATE TABLE beat_schema_version(id INTEGER PRIMARY KEY,version INTEGER NOT NULL)')
            connection.execute('INSERT INTO beat_schema_version VALUES(1,99)')
            before = connection.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall()
            with self.assertRaises(BeatError) as caught:
                beat_store.migrate(connection)
            self.assertEqual(caught.exception.code, 'beat_storage_unavailable')
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall(), before)
            self.assertTrue(connection.in_transaction)
            self.assertEqual(connection.execute('SELECT version FROM beat_schema_version').fetchone()[0], 99)
        finally:
            connection.close()

    def test_restore_is_a_new_revision_and_archive_retains_history(self) -> None:
        created = beat_store.create(document_fixture())
        beat_store.update(created.id, 0, created.model_copy(update={'title': 'Changed'}))
        restored = beat_store.restore(created.id, 1, 0)
        self.assertEqual((restored.title, restored.revision), (created.title, 2))
        self.assertEqual([item.revision for item in beat_store.revisions(created.id)], [2, 1, 0])
        beat_store.archive(created.id, 2)
        self.assertEqual(beat_store.list_documents(), [])
        self.assertEqual(beat_store.get_revision(created.id, 1).title, 'Changed')
        with self.assertRaises(BeatError):
            beat_store.get(created.id)

    def test_two_connections_cannot_both_update_one_expected_revision(self) -> None:
        created = beat_store.create(document_fixture())
        connections: dict[int, sqlite3.Connection] = {}
        barrier = threading.Barrier(2)
        def writer(title: str) -> str:
            connection = sqlite3.connect(db.DB_PATH, timeout=5)
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            connections[threading.get_ident()] = connection
            try:
                barrier.wait(5)
                try:
                    beat_store.update(created.id, 0, created.model_copy(update={'title': title}))
                    return 'updated'
                except BeatError as error:
                    return error.code
            finally:
                connection.close()
        with patch.object(beat_store, '_connection', side_effect=lambda: connections[threading.get_ident()]), \
             ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(writer, ('One', 'Two')))
        self.assertCountEqual(results, ['updated', 'beat_revision_conflict'])
        self.assertEqual(len(beat_store.revisions(created.id)), 2)

    def test_humanize_and_variation_write_explicit_undoable_steps(self) -> None:
        created = beat_store.create(document_fixture())
        humanized = beat_store.humanize(created.id, BeatHumanizeRequest(expected_revision=0, pattern_id='A',
            lane_ids=['lane-0'], timing_steps=0.1, velocity=12))
        before = created.patterns[0].lanes[0].steps[0]
        after = humanized.patterns[0].lanes[0].steps[0]
        self.assertLessEqual(abs(after.offset_steps - before.offset_steps), 0.1)
        self.assertLessEqual(abs(after.velocity - before.velocity), 12)
        self.assertNotEqual(after, before)
        varied = beat_store.variation(created.id, BeatVariationRequest(expected_revision=1, pattern_id='A', seed=190))
        self.assertEqual((varied.revision, varied.seed), (2, 190))
        self.assertEqual(beat_store.restore(created.id, 2, 0).patterns, created.patterns)

    def test_purge_deletes_the_beat_and_its_revisions(self) -> None:
        created = beat_store.create(document_fixture())
        self.assertEqual(beat_store.purge(created.id, 0), [])
        with self.assertRaises(BeatError) as missing:
            beat_store.get(created.id)
        self.assertEqual(missing.exception.code, 'beat_not_found')
        self.assertEqual(beat_store.list_documents(), [])
        self.assertEqual(beat_store.revisions(created.id), [])

    def test_easy_variations_are_separate_saved_beats(self) -> None:
        created = beat_store.create_easy_variations(BeatEasyRequest(title='Idea', bpm=96, seed=11, count=2, swing=0.66))
        self.assertEqual([item.title for item in created], ['Idea 1', 'Idea 2'])
        self.assertGreaterEqual(beat_store.get(created[0].id).chain[0].repeats * beat_store.get(created[0].id).patterns[0].bars, 8)
        first, second = beat_store.get(created[0].id), beat_store.get(created[1].id)
        self.assertEqual((first.global_swing, second.global_swing, first.bpm), (0.66, 0.66, 96))
        self.assertNotEqual(first.seed, second.seed)
        self.assertNotEqual(first.patterns[0].lanes[0].steps, second.patterns[0].lanes[0].steps)
        self.assertEqual(len(beat_store.list_documents()), 2)

    def test_regional_easy_variations_use_starter_drums_for_the_authored_rhythm(self) -> None:
        created = beat_store.create_easy_variations(BeatEasyRequest(title='Idea', bpm=140, seed=3, count=2, region='japan'))
        self.assertEqual(len(created), 2)
        first, second = beat_store.get(created[0].id), beat_store.get(created[1].id)
        self.assertEqual((first.kit_id, first.bpm), ('procedural-core', 140))
        self.assertTrue(all(lane.role == 'drum' for lane in first.patterns[0].lanes))
        self.assertNotEqual(first.patterns[0].lanes[0].steps, second.patterns[0].lanes[0].steps)
        self.assertGreater(sum(len(lane.steps) for lane in first.patterns[0].lanes), 0)
        self.assertEqual(first.patterns[0].bars * first.chain[0].repeats, 8)
        self.assertGreater(max(step.index for step in first.patterns[0].lanes[0].steps), 15)
        self.assertTrue(any(step.index >= 16 * (first.patterns[0].bars - 1) for step in next(lane.steps for lane in first.patterns[0].lanes if lane.instrument_id == 'tom')))
        short = beat_store.create_easy_variations(BeatEasyRequest(title='Short', bpm=120, seed=9, count=1, bars=4))
        brief = beat_store.get(short[0].id)
        self.assertEqual(brief.patterns[0].bars * brief.chain[0].repeats, 4)
        hiphop = beat_store.create_easy_variations(BeatEasyRequest(title='Hop', bpm=96, seed=4, count=1, bars=8, style='hiphop', swing=0.62))
        hop = beat_store.get(hiphop[0].id)
        self.assertEqual(hop.renderer_version, 'beat-hiphop-v1')
        self.assertEqual(hop.global_swing, 0.62)
        self.assertTrue(any(lane.instrument_id == 'kick' and lane.steps for lane in hop.patterns[0].lanes))
        pop = beat_store.get(beat_store.create_easy_variations(BeatEasyRequest(title='Pop', bpm=118, seed=2, count=1, style='pop'))[0].id)
        reggae = beat_store.get(beat_store.create_easy_variations(BeatEasyRequest(title='Reggae', bpm=82, seed=2, count=1, style='reggae'))[0].id)
        self.assertNotEqual(pop.renderer_version, reggae.renderer_version)
        self.assertNotEqual([step.index for step in pop.patterns[0].lanes[0].steps], [step.index for step in reggae.patterns[0].lanes[0].steps])
        disco = beat_store.get(beat_store.create_easy_variations(BeatEasyRequest(title='Disco', bpm=118, seed=5, count=1, bars=8, style='disco', swing=0.5))[0].id)
        techno = beat_store.get(beat_store.create_easy_variations(BeatEasyRequest(title='Techno', bpm=132, seed=5, count=1, bars=8, style='techno', swing=0.5))[0].id)
        disco_kick = [step.index for step in next(lane.steps for lane in disco.patterns[0].lanes if lane.instrument_id == 'kick')]
        self.assertEqual(disco.renderer_version, 'beat-disco-v1')
        self.assertEqual(techno.renderer_version, 'beat-techno-v1')
        self.assertEqual([index % 16 for index in disco_kick[:4]], [0, 4, 8, 12])
        self.assertIn(16 * (disco.patterns[0].bars - 1) + 12, disco_kick)
        self.assertTrue(any(lane.instrument_id == 'open-hat' and lane.steps for lane in disco.patterns[0].lanes))
        other = beat_store.get(beat_store.create_easy_variations(BeatEasyRequest(title='Disco', bpm=118, seed=2, count=1, bars=8, style='disco', swing=0.5))[0].id)
        pair = beat_store.create_easy_variations(BeatEasyRequest(title='Disco', bpm=118, seed=1, count=2, bars=8, style='disco', swing=0.5))
        left, right = beat_store.get(pair[0].id), beat_store.get(pair[1].id)
        hats = lambda document: [step.index for step in next(lane.steps for lane in document.patterns[0].lanes if lane.instrument_id == 'open-hat')]
        self.assertNotEqual(hats(disco), hats(other))
        self.assertNotEqual(hats(left), hats(right))


if __name__ == '__main__':
    unittest.main()
