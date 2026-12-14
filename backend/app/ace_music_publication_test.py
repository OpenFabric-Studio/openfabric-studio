"""T06 acceptance tests: recoverable validation, publication, attachment.

Drives the real job machinery against the fake engine (real processes, real
files, temporary libraries) and injects failures at every durable boundary:
before checksum persistence, after checksum, after file publication, after
DB insertion. Recovery must reconcile to exactly one track without ever
regenerating music, overwriting files, or publishing partial audio.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
import time
import unittest
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import patch

_T = TypeVar('_T')

import app.ace_music_jobs as jobs_module
import app.ace_music_runtime as runtime_module
from app import db
from app.ace_music_contracts import AceMusicError, AceMusicRequest
from app.ace_music_fake_engine import main as _fake_main  # noqa: F401 (module import guard)
from app.ace_music_jobs import _artifact, _load_publication, get, recover, recover_job, submit
from app.ace_music_runtime import AceMusicRuntimePaths
from app.loop_isolation import scoped_admission_lock

_FAKE_SOURCE = Path(__file__).resolve().parent / 'ace_music_fake_engine.py'


def _wav_bytes(seconds: float = 0.5) -> bytes:
    """Minimal valid stereo 48 kHz PCM WAV used for conflict fixtures."""
    import io
    import wave
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b'\x00\x00' * int(48000 * seconds) * 2)
    return buffer.getvalue()


class PublicationTest(unittest.TestCase):
    def setUp(self) -> None:
        db.get_db()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().execute('DELETE FROM tracks')
        db.get_db().commit()
        jobs_module._unverified.clear()
        jobs_module._closing = False
        # Event-loop isolation: this test's loops get a fresh admission lock
        # instance; the production lock object is restored afterwards.
        self._lock_stack = contextlib.ExitStack()
        self.addCleanup(self._lock_stack.close)
        self._lock_stack.enter_context(scoped_admission_lock())
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.root = root
        self.state_dir = root / 'state'
        self.state_dir.mkdir()
        from app.module_ace_music_test import build_ready_engine
        import app.config as config_module
        import app.module_ace_music as ace_music_module
        self.fixture = build_ready_engine(root / 'ready')
        self.binary = root / 'acemusic'
        self.binary.write_text(f'#!{sys.executable}\n{_FAKE_SOURCE.read_text()}')
        self.binary.chmod(0o755)
        self.paths = AceMusicRuntimePaths(
            engine_root=root,
            binary=self.binary,
            python=root / 'python',
            models_dir=root / 'models',
        )
        for patcher in (
            patch.object(runtime_module, 'resolve_paths', return_value=self.paths),
            patch.object(runtime_module, 'engine_status', return_value=(True, True, None)),
            # Terms admission has dedicated tests; these focus on publication.
            patch('app.music_terms.require', return_value=None),
            # F03: execution rechecks authoritative typed readiness against
            # real filesystem evidence before launching any process.
            patch.object(config_module, 'ACE_MUSIC_DIR', self.fixture.engine),
            patch.dict(os.environ, {
                'FAKE_STATE_DIR': str(self.state_dir),
                'OPENFABRIC_MODULE_ROOT': str(self.fixture.engine.parent.parent),
            }),
            patch.object(ace_music_module, 'SOURCE_COMMIT', self.fixture.commit),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, coro: Coroutine[Any, Any, _T]) -> _T:
        async def wrapper() -> _T:
            try:
                return await coro
            finally:
                tasks = [t for t in jobs_module._tasks.values() if not t.done()]
                for task in tasks:
                    task.cancel()
                for task in tasks:
                    try:
                        await asyncio.shield(task)
                    except (asyncio.CancelledError, Exception):
                        pass
        return asyncio.run(wrapper())

    async def _await_terminal(self, identifier: str, timeout: float = 30.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = get(identifier)
            if job.status in ('done', 'failed', 'cancelled', 'interrupted'):
                return job
            await asyncio.sleep(0.1)
        self.fail(f'job {identifier} did not reach a terminal state')

    async def _run_success(self, prompt: str) -> Any:
        job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt=prompt))
        finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'done', finished.error_code)
        return finished

    def _track_rows(self, job_id: str) -> list[Any]:
        rows = db.get_db().execute(
            'SELECT t.id FROM tracks t JOIN ace_music_jobs j ON j.track_id=t.id WHERE j.id=?',
            (job_id,)).fetchall()
        return [row['id'] for row in rows]

    # ------------------------------------------------------------------
    # Happy path: durable evidence and single-track publication
    # ------------------------------------------------------------------

    async def _success_evidence_body(self) -> None:
        finished = await self._run_success('evidence test')
        row = db.get_db().execute(
            'SELECT output_sha256, publication_json, track_id FROM ace_music_jobs WHERE id=?',
            (finished.id,)).fetchone()
        self.assertRegex(row['output_sha256'] or '', r'^[0-9a-f]{64}$')
        self.assertIsNotNone(row['track_id'])
        evidence = _load_publication(finished.id)
        self.assertIsNotNone(evidence)
        assert evidence is not None
        self.assertTrue(evidence.validated)
        self.assertTrue(evidence.published)
        self.assertTrue(evidence.engine_verified)
        self.assertEqual(evidence.attached_track_id, row['track_id'])
        self.assertRegex(evidence.song_id, r'^[0-9a-f]{32}$')
        self.assertRegex(evidence.sha256, r'^[0-9a-f]{64}$')
        self.assertEqual(evidence.sha256, row['output_sha256'])
        self.assertIsNotNone(evidence.duration_seconds)
        self.assertEqual(evidence.seed, finished.effective_seed)
        self.assertEqual(evidence.source_commit, runtime_module.ACE_MUSIC_SOURCE_COMMIT)
        self.assertEqual(evidence.model_revision, runtime_module.ACE_MUSIC_MODEL_REVISION)
        # The job payload never carries a second authoritative track copy:
        # the response is reconstructed from track_id on read.
        import json
        payload = json.loads(db.get_db().execute(
            'SELECT payload_json FROM ace_music_jobs WHERE id=?', (finished.id,)).fetchone()[0])
        self.assertIsNone(payload['track'])
        # Exactly one track, generated origin, checksum and runtime recorded.
        self.assertEqual(len(self._track_rows(finished.id)), 1)
        track = db.get_track(row['track_id'])
        assert track is not None
        params = json.loads(track['params_json'])
        self.assertEqual(params['origin'], 'generated')
        self.assertEqual(params['sha256'], row['output_sha256'])
        self.assertEqual(params['model_revision'], runtime_module.ACE_MUSIC_MODEL_REVISION)
        # The private pending artifact is cleaned after a successful commit.
        self.assertFalse(_artifact(finished.id, 'output.wav').exists())

    def test_success_persists_checksum_and_evidence_before_publish(self) -> None:
        self._run(self._success_evidence_body())

    # ------------------------------------------------------------------
    # Crash injection at each durable boundary
    # ------------------------------------------------------------------

    async def _crash_body(self, patcher: Any) -> Any:
        with patcher:
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='crash'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        return finished

    def test_crash_before_checksum_persistence_leaves_no_evidence(self) -> None:
        boom = patch.object(jobs_module, '_store_checksum', side_effect=OSError('boom'))
        finished = self._run(self._crash_body(boom))
        self.assertIsNone(_load_publication(finished.id))
        self.assertEqual(self._track_rows(finished.id), [])
        self._run(recover_job(finished.id))
        after = get(finished.id)
        # No evidence and a terminal failure: recovery leaves it failed.
        self.assertEqual(after.status, 'failed')
        self.assertIsNone(after.track)

    def test_crash_after_checksum_before_publish_is_recovered(self) -> None:
        boom = patch.object(jobs_module, '_publish_audio', side_effect=OSError('boom'))
        finished = self._run(self._crash_body(boom))
        evidence = _load_publication(finished.id)
        self.assertIsNotNone(evidence)
        assert evidence is not None
        self.assertTrue(evidence.validated)
        self.assertFalse(evidence.published)
        self.assertTrue(_artifact(finished.id, 'output.wav').exists())
        # Targeted retry-save recovery finishes publication without regenerating.
        self._run(recover_job(finished.id))
        after = get(finished.id)
        self.assertEqual(after.status, 'done')
        self.assertIsNotNone(after.track)
        self.assertEqual(len(self._track_rows(finished.id)), 1)
        output = jobs_module._output(after)
        self.assertTrue(output.is_file())
        self.assertEqual(jobs_module._compute_sha256(output), evidence.sha256)
        # A second recovery must not duplicate the publication.
        self._run(recover_job(finished.id))
        self.assertEqual(get(finished.id).status, 'done')
        self.assertEqual(len(self._track_rows(finished.id)), 1)

    def test_crash_after_publish_before_db_insert_is_recovered(self) -> None:
        def boom(*args: Any, **kwargs: Any) -> int:
            raise OSError('boom')

        finished = self._run(self._crash_body(patch.object(jobs_module, '_insert_track', side_effect=boom)))
        evidence = _load_publication(finished.id)
        self.assertIsNotNone(evidence)
        assert evidence is not None
        self.assertTrue(evidence.published)
        self.assertIsNone(evidence.attached_track_id)
        output = jobs_module._output(finished)
        self.assertTrue(output.is_file())
        self._run(recover_job(finished.id))
        after = get(finished.id)
        self.assertEqual(after.status, 'done')
        self.assertEqual(len(self._track_rows(finished.id)), 1)

    def test_crash_after_db_insert_before_done_is_reconciled(self) -> None:
        real_insert = jobs_module._insert_track

        def attach_then_fail(*args: Any, **kwargs: Any) -> int:
            track_id = real_insert(*args, **kwargs)
            raise OSError('boom after attach')

        finished = self._run(self._crash_body(patch.object(jobs_module, '_insert_track', side_effect=attach_then_fail)))
        row = db.get_db().execute(
            'SELECT track_id FROM ace_music_jobs WHERE id=?', (finished.id,)).fetchone()
        self.assertIsNotNone(row['track_id'])
        self.assertNotEqual(get(finished.id).status, 'done')
        self._run(recover_job(finished.id))
        after = get(finished.id)
        self.assertEqual(after.status, 'done')
        self.assertEqual(len(self._track_rows(finished.id)), 1)

    def test_corrupt_attached_audio_is_not_marked_successful(self) -> None:
        # R04: recovery must validate the existing attached audio and its
        # checksum before reconciling an interrupted publication to done.
        # Corrupted audio is never a successful publication.
        real_insert = jobs_module._insert_track

        def attach_then_fail(*args: Any, **kwargs: Any) -> int:
            track_id = real_insert(*args, **kwargs)
            raise OSError('boom after attach')

        finished = self._run(self._crash_body(
            patch.object(jobs_module, '_insert_track', side_effect=attach_then_fail)))
        row = db.get_db().execute(
            'SELECT track_id FROM ace_music_jobs WHERE id=?', (finished.id,)).fetchone()
        track = db.get_track(row['track_id'])
        assert track is not None
        audio = Path(track['audio_path'])
        audio.write_bytes(b'corrupted-not-the-generated-audio')
        self._run(recover_job(finished.id))
        after = get(finished.id)
        self.assertNotEqual(after.status, 'done')
        self.assertEqual(after.error_code, 'ace_music_save_failed')
        # The corrupted file is preserved and no second track is created.
        self.assertEqual(audio.read_bytes(), b'corrupted-not-the-generated-audio')
        self.assertEqual(len(self._track_rows(finished.id)), 1)

    def test_recovery_never_duplicates_the_attached_track(self) -> None:
        # R04: reconciling an interrupted publication attaches at most one
        # track, no matter how many recovery passes run.
        real_insert = jobs_module._insert_track

        def attach_then_fail(*args: Any, **kwargs: Any) -> int:
            track_id = real_insert(*args, **kwargs)
            raise OSError('boom after attach')

        finished = self._run(self._crash_body(
            patch.object(jobs_module, '_insert_track', side_effect=attach_then_fail)))
        self.assertEqual(len(self._track_rows(finished.id)), 1)
        self._run(recover_job(finished.id))
        self.assertEqual(get(finished.id).status, 'done')
        self.assertEqual(len(self._track_rows(finished.id)), 1)
        # A second recovery pass changes nothing.
        self._run(recover_job(finished.id))
        self.assertEqual(get(finished.id).status, 'done')
        self.assertEqual(len(self._track_rows(finished.id)), 1)

    # ------------------------------------------------------------------
    # Conflicting or corrupt evidence
    # ------------------------------------------------------------------

    def test_corrupt_final_file_is_preserved(self) -> None:
        job = self._run(self._submit_queued_body())
        output = jobs_module._output(job)
        output.write_bytes(_wav_bytes(0.25))
        evidence = runtime_module.AceMusicPublicationEvidence(
            validated=True, engine_verified=True, published=False,
            song_id='a' * 32, title='x', sha256='b' * 64,
            duration_seconds=0.5, seed=1,
            source_commit=runtime_module.ACE_MUSIC_SOURCE_COMMIT,
            model_revision=runtime_module.ACE_MUSIC_MODEL_REVISION,
            runtime_backend='mlx', runtime_lm_backend='mlx', runtime_bits=4,
        )
        jobs_module._store_publication(job.id, evidence)
        self._run(recover_job(job.id))
        after = get(job.id)
        self.assertEqual(after.status, 'failed')
        self.assertEqual(after.error_code, 'ace_music_save_failed')
        # The corrupt file is preserved, never overwritten or deleted.
        self.assertEqual(output.read_bytes(), _wav_bytes(0.25))
        self.assertEqual(self._track_rows(job.id), [])

    def test_existing_conflicting_output_blocks_publish(self) -> None:
        job = self._run(self._submit_queued_body())
        pending = _artifact(job.id, 'output.wav')
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_bytes(_wav_bytes(0.5))
        output = jobs_module._output(job)
        output.write_bytes(b'not audio at all')
        evidence = runtime_module.AceMusicPublicationEvidence(
            validated=True, engine_verified=True, published=False,
            song_id='a' * 32, title='x', sha256=jobs_module._compute_sha256(pending),
            duration_seconds=0.5, seed=1,
            source_commit=runtime_module.ACE_MUSIC_SOURCE_COMMIT,
            model_revision=runtime_module.ACE_MUSIC_MODEL_REVISION,
            runtime_backend='mlx', runtime_lm_backend='mlx', runtime_bits=4,
        )
        jobs_module._store_publication(job.id, evidence)
        self._run(recover_job(job.id))
        after = get(job.id)
        self.assertEqual(after.status, 'failed')
        self.assertEqual(after.error_code, 'ace_music_save_failed')
        # Neither file is overwritten or deleted.
        self.assertEqual(output.read_bytes(), b'not audio at all')
        self.assertTrue(pending.exists())
        self.assertEqual(self._track_rows(job.id), [])

    def test_symlink_output_fails_closed_without_touching_target(self) -> None:
        job = self._run(self._submit_queued_body())
        output = jobs_module._output(job)
        output.parent.mkdir(parents=True, exist_ok=True)
        target = self.root / 'precious.wav'
        target.write_bytes(b'precious')
        output.symlink_to(target)
        evidence = runtime_module.AceMusicPublicationEvidence(
            validated=True, engine_verified=True, published=False,
            song_id='a' * 32, title='x', sha256='b' * 64,
            duration_seconds=0.5, seed=1,
            source_commit=runtime_module.ACE_MUSIC_SOURCE_COMMIT,
            model_revision=runtime_module.ACE_MUSIC_MODEL_REVISION,
            runtime_backend='mlx', runtime_lm_backend='mlx', runtime_bits=4,
        )
        jobs_module._store_publication(job.id, evidence)
        self._run(recover_job(job.id))
        after = get(job.id)
        self.assertEqual(after.status, 'failed')
        self.assertEqual(target.read_bytes(), b'precious')
        self.assertEqual(self._track_rows(job.id), [])

    # ------------------------------------------------------------------
    # Cancellation, deleted tracks, malformed rows
    # ------------------------------------------------------------------

    async def _submit_queued_body(self) -> Any:
        with patch.object(jobs_module, '_schedule', lambda job: None):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='queued'))
        return get(job.id)

    def test_cancelled_job_with_leftover_output_is_not_published(self) -> None:
        job = self._run(self._submit_queued_body())
        pending = _artifact(job.id, 'output.wav')
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_bytes(_wav_bytes(0.5))
        db.get_db().execute('UPDATE ace_music_jobs SET cancel_intent=1 WHERE id=?', (job.id,))
        db.get_db().commit()
        evidence = runtime_module.AceMusicPublicationEvidence(
            validated=True, engine_verified=True, published=False,
            song_id='a' * 32, title='x', sha256=jobs_module._compute_sha256(pending),
            duration_seconds=0.5, seed=1,
            source_commit=runtime_module.ACE_MUSIC_SOURCE_COMMIT,
            model_revision=runtime_module.ACE_MUSIC_MODEL_REVISION,
            runtime_backend='mlx', runtime_lm_backend='mlx', runtime_bits=4,
        )
        jobs_module._store_publication(job.id, evidence)
        self._run(recover_job(job.id))
        after = get(job.id)
        self.assertEqual(after.status, 'cancelled')
        self.assertEqual(self._track_rows(job.id), [])
        self.assertFalse(jobs_module._output(after).exists())

    def test_deleted_track_of_done_job_is_not_recreated(self) -> None:
        finished = self._run(self._run_success('deleted track'))
        assert finished.track is not None
        track_id = finished.track.id
        db.delete_track(track_id)
        db.get_db().commit()
        self._run(recover_job(finished.id))
        after = get(finished.id)
        self.assertEqual(after.status, 'done')
        self.assertEqual(self._track_rows(finished.id), [])
        self.assertIsNone(after.track)

    def test_malformed_row_is_quarantined_without_crash(self) -> None:
        db.get_db().execute(
            'INSERT INTO ace_music_jobs (id, payload_json, created_at) VALUES (?, ?, ?)',
            ('c' * 32, '{not json', 'now'),
        )
        db.get_db().commit()
        self._run(recover())
        row = db.get_db().execute(
            'SELECT quarantined FROM ace_music_jobs WHERE id=?', ('c' * 32,)).fetchone()
        self.assertEqual(row['quarantined'], 1)

    # ------------------------------------------------------------------
    # Disk-full retry-save
    # ------------------------------------------------------------------

    def test_disk_full_is_recoverable_via_retry_save(self) -> None:
        def disk_full(pending: Path, output: Path) -> None:
            raise AceMusicError('insufficient_disk', 503)

        boom = patch.object(jobs_module, '_publish_audio', side_effect=disk_full)
        finished = self._run(self._crash_body(boom))
        evidence = _load_publication(finished.id)
        self.assertIsNotNone(evidence)
        assert evidence is not None
        self.assertTrue(evidence.validated)
        self.assertFalse(evidence.published)
        self.assertEqual(self._track_rows(finished.id), [])
        # Evidence survives; a later retry finishes without regenerating.
        self._run(recover_job(finished.id))
        after = get(finished.id)
        self.assertEqual(after.status, 'done')
        self.assertEqual(len(self._track_rows(finished.id)), 1)

    def test_recover_job_unknown_id_raises_not_found(self) -> None:
        async def body() -> None:
            with self.assertRaises(AceMusicError) as ctx:
                await recover_job('missing')
            self.assertEqual(ctx.exception.code, 'ace_music_job_not_found')
        self._run(body())


if __name__ == '__main__':
    unittest.main()