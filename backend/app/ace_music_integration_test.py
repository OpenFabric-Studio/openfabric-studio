"""T10 integration tests: the real job runner against a fake CLI executable.

Every scenario here drives the actual job machinery (admission, ownership,
publication, queue) against ``ace_music_fake_engine.py`` as a real subprocess
through ``spawn_owned()``. No mock substitutes for a process check. The fake
proves integration correctness against the documented CLI contract; it is not
evidence that the real ACE Music binary or MLX inference works.

Reuse notes: cancel-before-start / cancel-during-generation / cancel-during-
readiness are covered by ace_music_lifecycle_test; terms conflicts by the T08
suites; mid-publication disk/DB failures by ace_music_publication_test.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import signal
import subprocess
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
from app.ace_music_contracts import AceMusicJob, AceMusicRequest
from app.ace_music_jobs import cancel, get, recover, shutdown, submit
from app.ace_music_runtime import AceMusicRuntimePaths
from app.loop_isolation import scoped_admission_lock

_FAKE_SOURCE = Path(__file__).resolve().parent / 'ace_music_fake_engine.py'


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _pid_file_alive(path: Path) -> bool:
    try:
        pid = int(path.read_text())
    except (OSError, ValueError):
        return False
    return _pid_alive(pid)


def _group_exited(pgid: int) -> bool:
    if sys.platform == 'win32':
        return not _pid_alive(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return True


def _run_fake(binary: Path, args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    environment = dict(os.environ)
    environment.update(env or {})
    return subprocess.run([str(binary), *args], capture_output=True, env=environment, timeout=30)


class IntegrationHarness(unittest.TestCase):
    """Shared harness: isolated config/data, fake binary, real job machinery."""

    async def _await_state_empty(self, timeout: float = 15.0) -> bool:
        # A pid file surviving a forceful cleanup is expected bookkeeping; the
        # proof of cleanup is that the announced service pid is dead.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            files = list(self.state_dir.glob('service-*.pid'))
            if all(not _pid_file_alive(path) for path in files):
                return True
            await asyncio.sleep(0.1)
        return all(not _pid_file_alive(path) for path in self.state_dir.glob('service-*.pid'))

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
        self.config_home = root / 'config'
        self.config_home.mkdir()
        self.binary = root / 'acemusic'
        self.binary.write_text(f'#!{sys.executable}\n{_FAKE_SOURCE.read_text()}')
        self.binary.chmod(0o755)
        from app.module_ace_music_test import build_ready_engine
        import app.config as config_module
        import app.module_ace_music as ace_music_module
        self.fixture = build_ready_engine(root / 'ready')
        self.paths = AceMusicRuntimePaths(
            engine_root=root,
            binary=self.binary,
            python=root / 'python',
            models_dir=root / 'models',
        )
        for patcher in (
            patch.object(runtime_module, 'resolve_paths', return_value=self.paths),
            patch.object(runtime_module, 'engine_status', return_value=(True, True, None)),
            patch('app.music_terms.require', return_value=None),
            # F03: submission and pre-launch execution recheck authoritative
            # typed readiness against real filesystem evidence.
            patch.object(config_module, 'ACE_MUSIC_DIR', self.fixture.engine),
            patch.dict(os.environ, {
                'FAKE_STATE_DIR': str(self.state_dir),
                'XDG_CONFIG_HOME': str(self.config_home),
                'OPENFABRIC_MODULE_ROOT': str(self.fixture.engine.parent.parent),
            }),
            patch.object(ace_music_module, 'SOURCE_COMMIT', self.fixture.commit),
        ):
            patcher.start()  # type: ignore[attr-defined]
            self.addCleanup(patcher.stop)  # type: ignore[attr-defined]

    def tearDown(self) -> None:
        # Always clean fixtures, even after an assertion failure.
        for child in jobs_module._tasks.values():
            if not child.done():
                child.cancel()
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

    async def _await_terminal(self, identifier: str, timeout: float = 60.0) -> AceMusicJob:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = get(identifier)
            if job.status in ('done', 'failed', 'cancelled', 'interrupted'):
                return job
            await asyncio.sleep(0.1)
        self.fail(f'job {identifier} did not reach a terminal state')

    async def _await_no_group(self, pgid: int, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _group_exited(pgid):
                return True
            await asyncio.sleep(0.1)
        return _group_exited(pgid)


class CliContractTest(IntegrationHarness):
    """The fake executable must honor the documented CLI contract exactly."""

    def test_serve_rejects_concurrency(self) -> None:
        result = _run_fake(self.binary, ['serve', '--port', '0', '--concurrency', '1'])
        self.assertEqual(result.returncode, 2)
        self.assertIn(b'--concurrency', result.stderr)

    def test_run_rejects_invalid_flags(self) -> None:
        result = _run_fake(self.binary, ['run', '--bogus-flag'])
        self.assertEqual(result.returncode, 2)
        result = _run_fake(self.binary, ['run', '--concurrency', '4', '--seed', '1', '-o', str(self.root / 'x.wav')])
        self.assertEqual(result.returncode, 2)
        result = _run_fake(self.binary, ['run', '--lyrics-file', str(self.root / 'missing.txt'),
                                          '--seed', '1', '--concurrency', '1', '-o', str(self.root / 'x.wav')])
        self.assertEqual(result.returncode, 2)

    def test_run_writes_valid_wav_and_json(self) -> None:
        lyrics = self.root / 'lyrics.txt'
        lyrics.write_text('verse one')
        output = self.root / 'out.wav'
        result = _run_fake(self.binary, ['run', '--lyrics-file', str(lyrics), '--seed', '42',
                                          '--concurrency', '1', '--format', 'wav', '-o', str(output),
                                          '--json', '--quiet', '--', 'a warm song'])
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload['seed'], 42)
        self.assertEqual(payload['plan']['bpm'], 120)
        with self.subTest('wav header'):
            import wave
            with wave.open(str(output), 'rb') as handle:
                self.assertEqual(handle.getframerate(), 48000)
                self.assertEqual(handle.getnchannels(), 2)


class SuccessfulJobTest(IntegrationHarness):
    def test_successful_direct_job(self) -> None:
        async def go() -> None:
            job = await submit(AceMusicRequest(engine='ace_music', title='Integration', prompt='warm synthwave'))
            finished = await self._await_terminal(job.id)
            self.assertEqual(finished.status, 'done', finished.error_code)
            self.assertIsNotNone(finished.track)
            assert finished.track is not None
            # Exactly one saved track, and its file hash matches the record.
            rows = db.get_db().execute(
                "SELECT id, audio_path, params_json FROM tracks WHERE model='ace_music'").fetchall()
            self.assertEqual(len(rows), 1)
            params = json.loads(rows[0]['params_json'])
            self.assertEqual(params['seed'], finished.effective_seed)
            digest = hashlib.sha256(Path(rows[0]['audio_path']).read_bytes()).hexdigest()
            self.assertEqual(digest, params['sha256'])
            # The owned service and its nested group are gone.
            self.assertTrue(await self._await_state_empty())

        self._run(go())

    def test_successful_queue_job_persists_seed(self) -> None:
        from app import music_queue_engines as engines
        from app.music_queue_contracts import MusicQueueAceMusicRequest, MusicQueueItem

        async def go() -> None:
            session = engines.EngineSession()
            session._current = 'ace_music'
            payload = MusicQueueAceMusicRequest(engine='ace_music', request=AceMusicRequest(
                engine='ace_music', title='Queue take', prompt='warm synthwave', seed=None))
            item = MusicQueueItem(id='b' * 32, batch_id='c' * 32, engine='ace_music',
                payload=payload, variation_index=1, resolved_seed=71, child_job_id=None)
            with patch.object(engines.ownership, 'busy', return_value=True), \
                    patch.object(engines.ownership, 'blocked', return_value=False), \
                    patch.object(engines.ownership, 'require_access'):
                identifier = await session.submit(item)
                item.child_job_id = identifier  # the queue runner records this before waiting
                child = get(identifier)
                self.assertEqual(child.effective_seed, 71)
                result = await session.wait(item)
                self.assertEqual(result.status, 'done')
                finished = get(identifier)
                self.assertEqual(finished.status, 'done', finished.error_code)
                self.assertIsNotNone(finished.track)
                assert finished.track is not None
                rows = db.get_db().execute(
                    "SELECT params_json FROM tracks WHERE model='ace_music'").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(json.loads(rows[0]['params_json'])['seed'], 71)

        self._run(go())


class FailureModeTest(IntegrationHarness):
    def test_invalid_flag_and_malformed_result_fail_without_workers(self) -> None:
        for mode, code in (('malformed', 'ace_music_invalid_result'),
                           ('wrong_seed', 'ace_music_invalid_result'),
                           ('fail', 'ace_music_generation_failed')):
            with self.subTest(mode=mode):
                db.get_db().execute('DELETE FROM ace_music_jobs')
                db.get_db().execute('DELETE FROM tracks')
                db.get_db().commit()
                async def go(mode: str = mode) -> None:
                    with patch.dict(os.environ, {'FAKE_RUN_MODE': mode}):
                        job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
                        finished = await self._await_terminal(job.id)
                    self.assertEqual(finished.status, 'failed')
                    self.assertEqual(finished.error_code, code)
                    self.assertIsNone(finished.track)
                    self.assertTrue(await self._await_state_empty())
                self._run(go())

    def test_oversize_stdout_is_bounded_and_cleaned(self) -> None:
        async def go() -> None:
            with patch.object(runtime_module, 'GENERATION_DEADLINE_SECONDS', 5.0), \
                    patch.dict(os.environ, {'FAKE_RUN_MODE': 'huge'}):
                job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
                finished = await self._await_terminal(job.id, timeout=30.0)
            self.assertEqual(finished.status, 'failed')
            self.assertIsNotNone(finished.error_code)
            self.assertIsNone(finished.track)
            self.assertTrue(await self._await_state_empty())

        self._run(go())

    def test_missing_readiness_never_runs_and_cleans_up(self) -> None:
        async def go() -> None:
            with patch.object(runtime_module, 'STARTUP_TIMEOUT_SECONDS', 3.0), \
                    patch.dict(os.environ, {'FAKE_SERVE_MODE': 'no_announce'}):
                job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
                finished = await self._await_terminal(job.id, timeout=30.0)
            self.assertEqual(finished.status, 'failed')
            self.assertEqual(finished.error_code, 'ace_music_start_timeout')
            self.assertIsNone(finished.track)
            self.assertTrue(await self._await_state_empty())

        self._run(go())

    def test_foreign_announcement_is_never_used_or_stopped(self) -> None:
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
        self.addCleanup(lambda: unrelated.kill())
        async def go() -> None:
            with patch.dict(os.environ, {'FAKE_ANNOUNCE_PID': str(unrelated.pid)}):
                job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
                finished = await self._await_terminal(job.id, timeout=30.0)
            self.assertEqual(finished.status, 'failed')
            self.assertEqual(finished.error_code, 'ace_music_worker_unverified')
            self.assertTrue(_pid_alive(unrelated.pid), 'the foreign process must survive')

        self._run(go())

    def test_service_dying_before_run_never_autostarts(self) -> None:
        async def go() -> None:
            with patch.dict(os.environ, {'FAKE_SERVE_MODE': 'exit_after_announce'}):
                job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
                finished = await self._await_terminal(job.id, timeout=30.0)
            self.assertEqual(finished.status, 'failed')
            # Depending on the race, the runner reports the dead service
            # directly or rejects the announcement whose owner is gone; either
            # way nothing was autostarted and nothing unowned remains.
            self.assertIn(finished.error_code, ('ace_music_start_failed', 'ace_music_worker_unverified'))
            self.assertIsNone(finished.track)
            # No replacement service was spawned; nothing unowned remains.
            self.assertTrue(await self._await_state_empty())

        self._run(go())

    def test_delayed_shutdown_is_verified_not_assumed(self) -> None:
        async def go() -> None:
            with patch.dict(os.environ, {'FAKE_SERVE_MODE': 'delayed_term', 'FAKE_RUN_MODE': 'slow'}):
                job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
                # Wait until the run command is in flight, then cancel.
                deadline = time.monotonic() + 30.0
                pgid = 0
                receipt_path = jobs_module._artifact(job.id, 'executor-worker.json')
                while time.monotonic() < deadline:
                    current = get(job.id)
                    if current.stage == 'generating':
                        break
                    await asyncio.sleep(0.1)
                if receipt_path.is_file():
                    pgid = int(json.loads(receipt_path.read_text()).get('pgid', 0))
                cancelled = await cancel(job.id)
                self.assertIn(cancelled.status, ('cancelled', 'failed'))
                finished = await self._await_terminal(job.id, timeout=30.0)
            self.assertIn(finished.status, ('cancelled', 'failed'))
            self.assertIsNone(finished.track)
            # The slow shutdown must still end with a verified dead group or a
            # durable quarantine; never a silent assumption that it exited.
            if pgid:
                self.assertTrue(await self._await_no_group(pgid, timeout=20.0),
                    'the nested group must be proven dead after cancellation')
            self.assertTrue(await self._await_state_empty())

        self._run(go())


class RecoveryTest(IntegrationHarness):
    def test_repeated_recovery_is_idempotent(self) -> None:
        async def go() -> None:
            job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
            finished = await self._await_terminal(job.id)
            self.assertEqual(finished.status, 'done')
            await recover()
            await recover()
            after = get(job.id)
            self.assertEqual(after.status, 'done')
            rows = db.get_db().execute(
                "SELECT COUNT(*) AS n FROM tracks WHERE model='ace_music'").fetchone()
            self.assertEqual(rows['n'], 1, 'recovery must not duplicate publication')

        self._run(go())

    def test_shutdown_drains_then_unrelated_service_survives(self) -> None:
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
        self.addCleanup(lambda: unrelated.kill())
        async def go() -> None:
            job = await submit(AceMusicRequest(engine='ace_music', prompt='warm synthwave'))
            await self._await_terminal(job.id)
            await shutdown()
            self.assertTrue(_pid_alive(unrelated.pid))
            self.assertTrue(all(task.done() for task in jobs_module._tasks.values()),
                'shutdown must drain every owned task')

        self._run(go())


if __name__ == '__main__':
    unittest.main()