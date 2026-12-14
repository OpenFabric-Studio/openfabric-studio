"""T03 lifecycle tests: real lightweight child processes, no model weights.

Every test drives the actual job machinery against the fake engine in
``ace_music_fake_engine.py``: real processes, real process groups, real
receipts. No mock may substitute for an actual process check.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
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
from app.ace_music_contracts import AceMusicError, AceMusicJob, AceMusicRequest, AceMusicServiceAnnouncement
from app.ace_music_fake_engine import main as _fake_main  # noqa: F401 (module import guard)
from app.ace_music_jobs import _artifact, cancel, get, recover, shutdown, submit
from app.ace_music_runtime import AceMusicRuntimePaths
from app.loop_isolation import scoped_admission_lock

_FAKE_SOURCE = Path(__file__).resolve().parent / 'ace_music_fake_engine.py'


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _group_exited(pgid: int) -> bool:
    if sys.platform == 'win32':
        return not _pid_alive(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


class LifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        db.get_db()
        # Isolate admissions and recovery from rows left by earlier tests.
        db.get_db().execute('DELETE FROM ace_music_jobs')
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
        self._patch(
            patch.object(runtime_module, 'resolve_paths', return_value=self.paths),
            patch.object(runtime_module, 'engine_status', return_value=(True, True, None)),
            # Lifecycle tests focus on process ownership; the terms gate has
            # dedicated tests (T08) that patch the same boundary themselves.
            patch('app.music_terms.require', return_value=None),
            # F03: execution rechecks authoritative typed readiness against
            # real filesystem evidence before launching any process.
            patch.object(config_module, 'ACE_MUSIC_DIR', self.fixture.engine),
            patch.dict(os.environ, {
                'FAKE_STATE_DIR': str(self.state_dir),
                'OPENFABRIC_MODULE_ROOT': str(self.fixture.engine.parent.parent),
            }),
            patch.object(ace_music_module, 'SOURCE_COMMIT', self.fixture.commit),
        )

    def _patch(self, *patchers: object) -> None:
        for patcher in patchers:
            patcher.start()  # type: ignore[attr-defined]
            self.addCleanup(patcher.stop)  # type: ignore[attr-defined]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, coro: Coroutine[Any, Any, _T]) -> _T:
        """Run one coroutine on a private loop, then drain every task."""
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

    async def _await_terminal(self, identifier: str, timeout: float = 30.0) -> AceMusicJob:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = get(identifier)
            if job.status in ('done', 'failed', 'cancelled', 'interrupted'):
                return job
            await asyncio.sleep(0.1)
        self.fail(f'job {identifier} did not reach a terminal state')

    async def _await_stage(self, identifier: str, stage: str, timeout: float = 20.0) -> AceMusicJob:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = get(identifier)
            if job.stage == stage:
                return job
            await asyncio.sleep(0.05)
        self.fail(f'job {identifier} never reached stage {stage}')

    def _assert_no_owned_processes(self, job_id: str) -> None:
        """No owned worker may survive a job; proven executor evidence is cleared.

        Service/client ownership receipts are durable records by design (T02);
        what must not survive is any live process or unproven executor group.
        """
        self.assertFalse(
            _artifact(job_id, 'executor-worker.json').exists(),
            'unproven executor receipt survived')
        for pid_file in self.state_dir.glob('service-*.pid'):
            pid = int(pid_file.read_text())
            self.assertFalse(_pid_alive(pid), f'service {pid} still alive')
            pid_file.unlink()
        self.assertNotIn(job_id, jobs_module._unverified)

    # ------------------------------------------------------------------
    # Success, failure, overflow, startup failure, timeout
    # ------------------------------------------------------------------

    async def _success_body(self) -> None:
        job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='lifecycle test'))
        finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'done', finished.error_code)
        self.assertIsNotNone(finished.track)
        self.assertEqual(jobs_module._unverified, set())
        self._assert_no_owned_processes(job.id)
        output = jobs_module._output(finished)
        self.assertTrue(output.is_file())

    def test_success_full_lifecycle(self) -> None:
        self._run(self._success_body())

    async def _fail_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_RUN_MODE': 'fail'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='fail test'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, 'ace_music_generation_failed')
        self._assert_no_owned_processes(job.id)

    def test_nonzero_exit_fails_job(self) -> None:
        self._run(self._fail_body())

    async def _huge_body(self) -> None:
        # A full pipe must never prevent exit: the old sleep-then-read loop
        # deadlocked here; concurrent draining completes with a failure.
        with patch.dict(os.environ, {'FAKE_RUN_MODE': 'huge'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='huge test'))
            finished = await self._await_terminal(job.id, timeout=20.0)
        self.assertEqual(finished.status, 'failed')
        self._assert_no_owned_processes(job.id)

    def test_oversized_stdout_fails_without_hanging(self) -> None:
        self._run(self._huge_body())

    async def _crash_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_SERVE_MODE': 'crash'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='crash test'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, 'ace_music_start_failed')
        self.assertFalse(jobs_module._output(finished).exists())

    def test_startup_failure(self) -> None:
        self._run(self._crash_body())

    async def _timeout_body(self) -> None:
        with patch.object(runtime_module, 'GENERATION_DEADLINE_SECONDS', 2.0), \
                patch.dict(os.environ, {'FAKE_RUN_MODE': 'slow'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='slow test'))
            finished = await self._await_terminal(job.id, timeout=30.0)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, 'ace_music_generation_timeout')
        self._assert_no_owned_processes(job.id)

    def test_generation_timeout_cleans_up(self) -> None:
        self._run(self._timeout_body())

    # ------------------------------------------------------------------
    # Cancellation and shutdown
    # ------------------------------------------------------------------

    async def _cancel_generating_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_RUN_MODE': 'slow'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='cancel test'))
            await self._await_stage(job.id, 'generating')
            cancelled = await cancel(job.id)
            finished = await self._await_terminal(job.id)
        self.assertIn(finished.status, ('cancelled', 'failed'))
        self.assertIsNone(finished.track)
        self._assert_no_owned_processes(job.id)
        self.assertIsNotNone(cancelled)

    def test_cancel_during_generation(self) -> None:
        self._run(self._cancel_generating_body())

    async def _repeated_cancel_body(self) -> None:
        # R04: repeated cancellation must never interrupt owned cleanup: a
        # second cancel request while the task is already cancelling must not
        # re-cancel it, and the shielded cleanup runs to completion.
        with patch.dict(os.environ, {'FAKE_RUN_MODE': 'slow'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='repeated cancel'))
            await self._await_stage(job.id, 'generating')
            first = asyncio.create_task(cancel(job.id))
            second = asyncio.create_task(cancel(job.id))
            await asyncio.gather(first, second)
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'cancelled')
        self.assertIsNone(finished.track)
        self._assert_no_owned_processes(job.id)

    def test_repeated_cancellation_cannot_interrupt_cleanup(self) -> None:
        self._run(self._repeated_cancel_body())

    async def _unproven_client_cleanup_body(self) -> None:
        # R04: a successful CLI response must never publish a track while
        # client cleanup is unprovable. Quarantine blocks publication and
        # preserves scratch files and ownership evidence.
        with patch.object(jobs_module, '_process_group_exited', return_value=False):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='unproven cleanup'))
            finished = await self._await_terminal(job.id, timeout=60.0)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, 'ace_music_worker_unverified')
        self.assertIsNone(finished.track)
        self.assertIn(job.id, jobs_module._unverified)
        envelope = jobs_module._load_envelope(job.id)[0]
        self.assertIsNotNone(envelope)
        assert envelope is not None
        self.assertIsNotNone(envelope.client, 'client identity must survive quarantine')
        self.assertTrue(jobs_module._scratch_root(job.id).exists(),
                        'scratch must survive while quarantine is unresolved')

    def test_unproven_client_cleanup_never_publishes(self) -> None:
        self._run(self._unproven_client_cleanup_body())

    def test_scratch_and_evidence_survive_unresolved_quarantine(self) -> None:
        self._run(self._unproven_client_cleanup_body())

    async def _regressing_probe_body(self) -> None:
        # R04: the final readiness probe must return ready before the client
        # launches. A service that regressed to warming after startup must
        # never launch the client.
        with patch.dict(os.environ, {'FAKE_PS_MODE': 'ready_then_warming'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='regressing probe'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, 'ace_music_start_failed')
        self.assertIsNone(finished.track)
        self._assert_no_owned_processes(job.id)

    def test_final_readiness_regression_never_launches_client(self) -> None:
        self._run(self._regressing_probe_body())

    async def _cancel_before_start_body(self) -> None:
        with patch.object(jobs_module, '_schedule', lambda job: None):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='never started'))
            self.assertEqual(get(job.id).status, 'queued')
            result = await cancel(job.id)
        self.assertEqual(result.status, 'cancelled')
        self.assertIsNone(result.track)

    def test_cancel_before_task_start(self) -> None:
        self._run(self._cancel_before_start_body())

    async def _shutdown_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_RUN_MODE': 'slow'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='shutdown test'))
            await self._await_stage(job.id, 'generating')
            await shutdown()
            finished = await self._await_terminal(job.id)
        self.assertIn(finished.status, ('cancelled', 'interrupted', 'failed'))
        self.assertIsNone(finished.track)
        self.assertTrue(jobs_module._closing)
        self._assert_no_owned_processes(job.id)

    def test_backend_shutdown_drains_job(self) -> None:
        self._run(self._shutdown_body())

    # ------------------------------------------------------------------
    # Nested executor proof and recovery with real process groups
    # ------------------------------------------------------------------

    def _spawn_fake_executor(self, token: str, supervisor_pid: int) -> subprocess.Popen[bytes]:
        if sys.platform == 'win32':
            raise RuntimeError('fake executor requires POSIX process groups')
        receipt = _artifact('ee' + '0' * 30, 'executor-worker.json')
        env = dict(os.environ)
        env.update({
            'ACEMUSIC_OWNERSHIP_RECEIPT': str(receipt),
            'ACEMUSIC_OWNERSHIP_TOKEN': token,
            'ACEMUSIC_SUPERVISOR_PID': str(supervisor_pid),
        })
        proc = subprocess.Popen(
            [sys.executable, str(_FAKE_SOURCE), '__executor'],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=os.setpgrp,
        )
        def _cleanup() -> None:
            proc.kill()
            proc.wait()

        self.addCleanup(_cleanup)
        return proc

    def _make_executor_job(self, token: str) -> str:
        job = AceMusicJob(
            id=token, status='running', created_at='2026-12-13T00:00:00Z',
            request=AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='executor test'),
            effective_seed=7, stage='generating',
        )
        jobs_module.record_job(job)
        return token

    def test_executor_group_proof_and_recovery(self) -> None:
        if sys.platform == 'win32':
            self.skipTest('POSIX process groups unavailable')
            return
        token = 'ee' + '0' * 30
        executor = self._spawn_fake_executor(token, supervisor_pid=os.getpid())
        deadline = time.monotonic() + 5
        receipt_path = _artifact(token, 'executor-worker.json')
        while not receipt_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(receipt_path.exists(), 'executor receipt was not written')
        record = json.loads(receipt_path.read_text())
        self.assertEqual(record['pid'], executor.pid)
        self.assertEqual(record['pgid'], executor.pid)  # setpgrp group leader
        self._make_executor_job(token)
        envelope = runtime_module.AceMusicWorkerEnvelope(
            executor=runtime_module.AceMusicExecutorProof(
                pid=executor.pid, pgid=executor.pid,
                supervisor_pid=os.getpid(), token=token),
        )
        db.get_db().execute(
            'UPDATE ace_music_jobs SET worker_json=? WHERE id=?',
            (envelope.model_dump_json(), token))
        db.get_db().commit()

        # Recovery while the executor group is alive must quarantine, not kill
        # an unidentifiable group.
        asyncio.run(recover())
        self.assertIn(token, jobs_module._unverified)
        self.assertTrue(_pid_alive(executor.pid))

        # Forced supervisor death: the fake executor's watchdog SIGTERMs its
        # own group, mirroring the patched upstream engine.
        os.killpg(executor.pid, signal.SIGKILL)
        executor.wait()
        deadline = time.monotonic() + 5
        while not _group_exited(executor.pid) and time.monotonic() < deadline:
            time.sleep(0.05)

        # A later recovery proves the group exited and clears the quarantine.
        asyncio.run(recover())
        self.assertNotIn(token, jobs_module._unverified)
        row = db.get_db().execute(
            'SELECT worker_json FROM ace_music_jobs WHERE id=?', (token,)).fetchone()
        payload = json.loads(row['worker_json'] or '{}')
        self.assertIsNone(payload.get('executor'))

    # ------------------------------------------------------------------
    # T04: port-0 announcement readiness and no-autostart enforcement
    # ------------------------------------------------------------------

    async def _warming_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_PS_MODE': 'warming_then_ready'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='warming'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'done', finished.error_code)
        settings = finished.runtime_settings
        assert settings is not None
        self.assertEqual(settings.precision, 4)
        self._assert_no_owned_processes(job.id)

    def test_warming_then_ready(self) -> None:
        self._run(self._warming_body())

    def test_fake_engine_defaults_to_real_string_precision(self) -> None:
        # R01: the fake engine mirrors the real MLX worker's string precision
        # ("4-bit", as upstream engine.py echoes it) by default, so every
        # fake-engine generation lifecycle exercises the real representation.
        from app import ace_music_fake_engine as fake
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'service-1234.pid').write_text(str(os.getpid()))
            buffer = io.StringIO()
            with patch.dict(os.environ, {'ACEMUSIC_HOST': 'http://127.0.0.1:1234',
                                         'FAKE_STATE_DIR': str(state)}), \
                    contextlib.redirect_stdout(buffer):
                code = fake._ps([])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload['precision'], '4-bit')

    async def _readiness_failure_body(self, mode: str, code: str) -> None:
        with patch.dict(os.environ, {'FAKE_PS_MODE': mode}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='readiness'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, code)
        self._assert_no_owned_processes(job.id)

    def test_failed_readiness_state(self) -> None:
        self._run(self._readiness_failure_body('failed', 'ace_music_start_failed'))

    def test_wrong_precision_fails(self) -> None:
        self._run(self._readiness_failure_body('wrong_precision', 'ace_music_runtime_unsupported'))

    def test_wrong_backend_fails(self) -> None:
        self._run(self._readiness_failure_body('wrong_backend', 'ace_music_runtime_unsupported'))

    def test_not_running_reported(self) -> None:
        # F06: running:false while the owned supervisor is alive is the
        # transient pre-listener state (warming), bounded by the startup
        # deadline; the failure mode is the deadline, not the probe.
        with patch.object(runtime_module, 'STARTUP_TIMEOUT_SECONDS', 3.0):
            self._run(self._readiness_failure_body('not_running', 'ace_music_start_timeout'))

    def test_unexpected_generating_fails(self) -> None:
        self._run(self._readiness_failure_body('generating', 'ace_music_worker_unverified'))

    def test_host_mismatch_not_adopted(self) -> None:
        self._run(self._readiness_failure_body('host_mismatch', 'ace_music_worker_unverified'))

    async def _missing_announce_body(self) -> None:
        with patch.object(runtime_module, 'STARTUP_TIMEOUT_SECONDS', 1.5), \
                patch.dict(os.environ, {'FAKE_SERVE_MODE': 'no_announce'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='silent'))
            finished = await self._await_terminal(job.id, timeout=20.0)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, 'ace_music_start_timeout')
        self._assert_no_owned_processes(job.id)

    def test_absent_announcement_times_out(self) -> None:
        self._run(self._missing_announce_body())

    async def _bad_announce_body(self, mode: str, code: str) -> None:
        with patch.dict(os.environ, {'FAKE_SERVE_MODE': mode}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='bad announce'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        self.assertEqual(finished.error_code, code)

    def test_malformed_announcement_fails(self) -> None:
        self._run(self._bad_announce_body('bad_announce', 'ace_music_start_failed'))

    def test_symlink_announcement_fails_closed(self) -> None:
        self._run(self._bad_announce_body('symlink_announce', 'ace_music_worker_unverified'))

    def test_announced_pid_must_match_owned_service(self) -> None:
        neighbour = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        try:
            with patch.dict(os.environ, {'FAKE_ANNOUNCE_PID': str(neighbour.pid)}):
                self._run(self._bad_announce_body('ok', 'ace_music_worker_unverified'))
            self.assertIsNone(neighbour.poll(), 'unrelated listener must survive')
        finally:
            neighbour.kill()
            neighbour.wait(timeout=10)

    async def _cancel_during_readiness_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_SERVE_MODE': 'no_announce'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='cancel wait'))
            await self._await_stage(job.id, 'starting')
            result = await cancel(job.id)
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'cancelled')
        self.assertIsNone(finished.track)
        self._assert_no_owned_processes(job.id)
        self.assertIsNotNone(result)

    def test_cancel_during_readiness_waits_cleanly(self) -> None:
        self._run(self._cancel_during_readiness_body())

    async def _service_death_body(self) -> None:
        with patch.dict(os.environ, {'FAKE_SERVE_MODE': 'exit_after_announce'}):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='death'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'failed')
        self.assertIn(finished.error_code,
                      ('ace_music_start_failed', 'ace_music_worker_unverified'))
        # No autostart: nothing may be listening or running in our place.
        self.assertFalse(list(self.state_dir.glob('service-*.pid')) and
                         any(_pid_alive(int(f.read_text()))
                             for f in self.state_dir.glob('service-*.pid')),
                         'a replacement service must never autostart')
        self.assertNotIn(job.id, jobs_module._unverified)

    def test_service_death_between_readiness_and_run_never_autostarts(self) -> None:
        self._run(self._service_death_body())

    async def _real_port_zero_body(self) -> None:
        # The fake service binds loopback with port 0; the announced port must
        # be a real, reachable, OS-assigned port (1-65535, not the request).
        import socket as _socket

        announced_ports: list[int] = []
        original = jobs_module._wait_for_ready

        async def spy(
            job: AceMusicJob,
            paths: runtime_module.AceMusicRuntimePaths,
            scratch: runtime_module.AceMusicJobScratch,
            service_proc: asyncio.subprocess.Process,
            env: dict[str, str],
        ) -> AceMusicServiceAnnouncement:
            announcement = await original(job, paths, scratch, service_proc, env)
            announced_ports.append(announcement.port)
            host = announcement.url.split('//')[1].split(':')[0]
            with _socket.create_connection((host, announcement.port), timeout=2) as probe:
                probe.close()
            return announcement

        with patch.object(jobs_module, '_wait_for_ready', spy):
            job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='port zero'))
            finished = await self._await_terminal(job.id)
        self.assertEqual(finished.status, 'done', finished.error_code)
        self.assertEqual(len(announced_ports), 1)
        self.assertTrue(1 <= announced_ports[0] <= 65535)

    def test_real_port_zero_allocation_announced_and_reachable(self) -> None:
        self._run(self._real_port_zero_body())

    def test_terms_revoked_between_submit_and_execution_never_starts_process(self) -> None:
        """T08: work prepared before a policy change must not launch a process."""
        from app import music_terms

        async def go() -> None:
            # First require() call belongs to submit(); the second belongs to
            # the execution re-check, which must fail closed.
            with patch.object(music_terms, 'require',
                    side_effect=[None, music_terms.MusicTermsError('music_terms_required')]):
                job = await submit(AceMusicRequest(engine='ace_music', duration_seconds=10, prompt='terms test'))
                finished = await self._await_terminal(job.id)
            self.assertEqual(finished.status, 'failed')
            self.assertEqual(finished.error_code, 'music_terms_required')
            self._assert_no_owned_processes(job.id)
            self.assertFalse(list(self.state_dir.glob('service-*.pid')))

        self._run(go())

    def test_terms_revoked_blocks_submit_without_creating_job(self) -> None:
        """T08: direct/internal callers are gated at admission, not only at the route."""
        from app import music_terms

        async def go() -> None:
            with patch.object(music_terms, 'require',
                    side_effect=music_terms.MusicTermsError('music_terms_required')):
                with self.assertRaises(AceMusicError) as ctx:
                    await submit(AceMusicRequest(engine='ace_music', prompt='terms test'))
            self.assertEqual(ctx.exception.code, 'music_terms_required')
            self.assertEqual(jobs_module._tasks, {})

        self._run(go())

    def test_unrelated_process_survives_job_and_recovery(self) -> None:
        neighbour = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        try:
            self._run(self._success_body())
            asyncio.run(recover())
            self.assertIsNone(neighbour.poll(), 'unrelated process must survive')
        finally:
            neighbour.kill()
            neighbour.wait(timeout=10)


class ProcessHelperTest(unittest.TestCase):
    def test_process_group_exited_lifecycle(self) -> None:
        if sys.platform == 'win32':
            self.skipTest('POSIX process groups unavailable')
            return
        proc = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(30)'],
            preexec_fn=os.setpgrp)
        try:
            self.assertFalse(jobs_module._process_group_exited(proc.pid))
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        deadline = time.monotonic() + 5
        while not _group_exited(proc.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(jobs_module._process_group_exited(proc.pid))

    def test_single_child_pid(self) -> None:
        if sys.platform == 'win32':
            self.skipTest('POSIX shell unavailable')
            return
        parent = subprocess.Popen(['sh', '-c', 'exec sleep 30'])
        try:
            self.assertIsNone(jobs_module._single_child_pid(parent.pid))
        finally:
            parent.kill()
            parent.wait()
        holder = subprocess.Popen(['sh', '-c', 'sleep 30 && exit'])
        try:
            deadline = time.monotonic() + 5
            children: int | None = None
            while time.monotonic() < deadline:
                children = jobs_module._single_child_pid(holder.pid)
                if children is not None:
                    break
                time.sleep(0.1)
            self.assertIsNotNone(children)
        finally:
            holder.kill()
            holder.wait()

    def test_reap_owned_terminates_and_proves(self) -> None:
        if sys.platform == 'win32':
            self.skipTest('POSIX process groups unavailable')
            return

        async def go() -> None:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, '-c', 'import time; time.sleep(30)',
                start_new_session=True)
            await asyncio.sleep(0.2)
            result = await jobs_module._reap_owned(proc, 'reap-test')
            self.assertEqual(result, 'reaped')
            self.assertIsNotNone(proc.returncode)
            self.assertTrue(_group_exited(proc.pid))
            self.assertNotIn('reap-test', jobs_module._unverified)

        asyncio.run(go())


if __name__ == '__main__':
    unittest.main()