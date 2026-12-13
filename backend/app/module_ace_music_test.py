"""T07 acceptance tests: managed ACE Music installation, manifest, admission.

Tests assert actual dispatch commands, verification state and file outcomes.
Large downloads are mocked with real small files and hashes; the pinned
multi-GB model is never downloaded. The compiled no-autostart behavior is
exercised through its verification function with controlled results; the real
compiled-binary run requires the hardware qualification gate (T12).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import app.module_ace_music as ace_music
import app.module_catalog as catalog
from app import db
from app.module_catalog import ModuleEnvironment, ModulePlanRequest, plan
from app.module_install import InstallContext, ModuleSetupError
from app.module_jobs import ModuleJobService


def _env(root: Path, *, platform: str = 'darwin', architecture: str = 'aarch64') -> ModuleEnvironment:
    return ModuleEnvironment.for_root(root, platform=platform, architecture=architecture)


class ManifestTest(unittest.TestCase):
    def test_checked_in_manifest_is_pinned_and_complete(self) -> None:
        manifest = ace_music.load_model_manifest()
        self.assertEqual(manifest.repository, 'ACE-Music/ACE-Music-V1-Flash')
        self.assertEqual(manifest.revision, ace_music.MODEL_REVISION)
        self.assertEqual(len(manifest.files), 22)
        self.assertEqual(sum(entry.bytes for entry in manifest.files), manifest.total_bytes)
        paths = {entry.path for entry in manifest.files}
        for required in ('config.json', 'lm-mlx-4bit/model.safetensors', 'dit/weights.safetensors',
                         'decoder/weights.safetensors', 'drafter/model.safetensors', 'LICENSE'):
            self.assertIn(required, paths)
        self.assertTrue(all(entry.sha256 and len(entry.sha256) == 64 for entry in manifest.files))

    def test_download_urls_are_exact_pinned_revision(self) -> None:
        manifest = ace_music.load_model_manifest()
        url = ace_music.model_download_url(manifest, 'dit/weights.safetensors')
        self.assertEqual(url,
            f'https://huggingface.co/ACE-Music/ACE-Music-V1-Flash/resolve/{ace_music.MODEL_REVISION}/dit/weights.safetensors')
        self.assertNotIn('/main/', url)

    def test_patch_digests_are_pinned(self) -> None:
        for name, digest in ace_music.PATCHES.items():
            path = ace_music.patches_dir() / name
            self.assertTrue(path.is_file(), f'{name} must be checked in')
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)


class PlatformAndPrerequisiteTest(unittest.TestCase):
    def test_unsupported_platform_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _env(Path(tmp), platform='linux', architecture='x86_64')
            self.assertFalse(catalog.supported('ace_music', env))
            with self.assertRaises(ModuleSetupError) as ctx:
                asyncio.run(ace_music.setup(_context(env), True))
            self.assertEqual(str(ctx.exception), 'unsupported_platform')

    def test_missing_tools_report_actionable_gaps(self) -> None:
        import dataclasses
        with tempfile.TemporaryDirectory() as tmp:
            env = dataclasses.replace(_env(Path(tmp)), uv=None)
            with patch.object(ace_music.shutil, 'which', return_value=None):
                gaps = ace_music.prerequisite_gaps(env)
            self.assertIn('git', gaps)
            self.assertIn('uv', gaps)
            self.assertIn('Rust/Cargo >= 1.89', gaps)

    def test_rust_version_floor(self) -> None:
        self.assertEqual(ace_music._parse_rust_version('cargo 1.89.0 (abc)'), (1, 89, 0))
        self.assertLess(ace_music._parse_rust_version('cargo 1.88.0 (abc)') or (0,), ace_music.MIN_RUST)
        self.assertIsNone(ace_music._parse_rust_version('nonsense'))


def _context(env: ModuleEnvironment, identifier: str = 'ace_music') -> InstallContext:
    service = ModuleJobService.__new__(ModuleJobService)
    service.environment = env
    service.store = _FakeStore()
    context = InstallContext.__new__(InstallContext)
    context.service = service
    context.environment = env
    context.identifier = identifier
    context.workspace = env.root / '.setup' / 'staging' / identifier
    context._download_at = 0.0
    context._download_phase = ''
    context._output_at = 0.0
    return context


class _FakeStored:
    """Minimal stand-in so InstallContext.update_detail exits its early return."""

    def __init__(self) -> None:
        self.job = type('_Job', (), {'state': 'idle', 'current_step': None})()


class _FakeStore:
    def read(self, identifier: str) -> Any:
        return _FakeStored()

    def write(self, stored: Any) -> None:
        pass


class PatchStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True, capture_output=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _repo_with_target(self, name: str, content: str) -> Path:
        repo = self.root / name
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, capture_output=True)
        target = repo / 'file.txt'
        target.write_text(content)
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.email=t@t', '-c', 'user.name=t',
                        'commit', '-qm', 'init'], check=True, capture_output=True)
        return repo

    def test_missing_patch_file(self) -> None:
        repo = self._repo_with_target('r1', 'x')
        with patch.object(ace_music, 'patches_dir', return_value=self.root / 'none'):
            self.assertEqual(ace_music.patch_state(repo, ace_music.NO_AUTOSTART_PATCH), 'missing')

    def test_digest_mismatch_is_rejected(self) -> None:
        repo = self._repo_with_target('r2', 'x')
        fake = self.root / 'patches'
        fake.mkdir()
        (fake / ace_music.NO_AUTOSTART_PATCH).write_text('not the reviewed patch')
        with patch.object(ace_music, 'patches_dir', return_value=fake):
            self.assertEqual(ace_music.patch_state(repo, ace_music.NO_AUTOSTART_PATCH), 'mismatch')

    def test_unapplied_then_applied_cycle(self) -> None:
        repo = self._repo_with_target('r3', 'line one\nline two\nline three\n')
        patch_file = self.root / 'patches' / 'simple.patch'
        patch_file.parent.mkdir()
        patch_file.write_text(
            '--- a/file.txt\n+++ b/file.txt\n@@ -1,3 +1,4 @@\n line one\n+added\n line two\n line three\n')
        self.assertEqual(hashlib.sha256(patch_file.read_bytes()).hexdigest(),
                         hashlib.sha256(patch_file.read_bytes()).hexdigest())
        with patch.object(ace_music, 'patches_dir', return_value=self.root / 'patches'), \
                patch.dict(ace_music.PATCHES, {'simple.patch': hashlib.sha256(patch_file.read_bytes()).hexdigest()}):
            self.assertEqual(ace_music.patch_state(repo, 'simple.patch'), 'unapplied')
            subprocess.run(['git', '-C', str(repo), 'apply', str(patch_file)], check=True, capture_output=True)
            self.assertEqual(ace_music.patch_state(repo, 'simple.patch'), 'applied')

    def test_conflicting_source_is_mismatch(self) -> None:
        repo = self._repo_with_target('r4', 'totally different\n')
        patch_file = self.root / 'patches' / 'simple.patch'
        patch_file.parent.mkdir(exist_ok=True)
        patch_file.write_text(
            '--- a/file.txt\n+++ b/file.txt\n@@ -1,3 +1,4 @@\n line one\n+added\n line two\n line three\n')
        with patch.object(ace_music, 'patches_dir', return_value=self.root / 'patches'), \
                patch.dict(ace_music.PATCHES, {'simple.patch': hashlib.sha256(patch_file.read_bytes()).hexdigest()}):
            self.assertEqual(ace_music.patch_state(repo, 'simple.patch'), 'mismatch')


class ReceiptAndWeightsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.engine = self.root / 'engines' / 'ACE-Music-V1-Flash'
        (self.engine / 'models').mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _receipt(self) -> ace_music.AceMusicInstallReceipt:
        return ace_music.AceMusicInstallReceipt(
            schema_version=1, source_commit=ace_music.SOURCE_COMMIT, patches=dict(ace_music.PATCHES),
            binary_sha256='a' * 64, cargo_lock_sha256='b' * 64, uv_lock_sha256='c' * 64,
            environment_fingerprint='d' * 64, runtime_profile='mlx-4bit', installed_at='now', models={})

    def test_missing_receipt_never_ready(self) -> None:
        self.assertFalse(ace_music.weights_ready(_env(self.root)))

    def test_identity_match_is_ready_without_hashing(self) -> None:
        small_a = b'fixture-a'
        small_b = b'fixture-bb'
        manifest = ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=len(small_a) + len(small_b),
            files=(
                ace_music.AceMusicModelFile(path='config.json', bytes=len(small_a),
                                            sha256=hashlib.sha256(small_a).hexdigest(), storage='raw'),
                ace_music.AceMusicModelFile(path='lm-mlx-4bit/model.safetensors', bytes=len(small_b),
                                            sha256=hashlib.sha256(small_b).hexdigest(), storage='lfs'),
            ))
        receipt = self._receipt()
        receipt.models = {
            'config.json': ace_music.AceMusicVerifiedModel(
                bytes=len(small_a), sha256=hashlib.sha256(small_a).hexdigest(), size=len(small_a), mtime_ns=1),
            'lm-mlx-4bit/model.safetensors': ace_music.AceMusicVerifiedModel(
                bytes=len(small_b), sha256=hashlib.sha256(small_b).hexdigest(), size=len(small_b), mtime_ns=2),
        }
        ace_music.write_receipt(self.engine, receipt)
        identity = {
            'config.json': ace_music.AceMusicVerifiedModel(
                bytes=len(small_a), sha256=hashlib.sha256(small_a).hexdigest(), size=len(small_a), mtime_ns=1),
            'lm-mlx-4bit/model.safetensors': ace_music.AceMusicVerifiedModel(
                bytes=len(small_b), sha256=hashlib.sha256(small_b).hexdigest(), size=len(small_b), mtime_ns=2),
        }
        with patch.object(ace_music, 'load_model_manifest', return_value=manifest), \
                patch.object(ace_music, 'model_files', return_value=identity), \
                patch.object(ace_music, 'verify_weights_strict', side_effect=AssertionError('must not hash')):
            self.assertTrue(ace_music.weights_ready(_env(self.root)))

    def test_changed_file_forces_strict_rehash(self) -> None:
        receipt = self._receipt()
        receipt.models = {'config.json': ace_music.AceMusicVerifiedModel(
            bytes=10, sha256='a' * 64, size=10, mtime_ns=1)}
        ace_music.write_receipt(self.engine, receipt)
        manifest = ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=10,
            files=(ace_music.AceMusicModelFile(path='config.json', bytes=10, sha256='a' * 64, storage='raw'),))
        identity = {'config.json': ace_music.AceMusicVerifiedModel(
            bytes=10, sha256='a' * 64, size=10, mtime_ns=999)}  # mtime changed since receipt
        with patch.object(ace_music, 'load_model_manifest', return_value=manifest), \
                patch.object(ace_music, 'model_files', return_value=identity), \
                patch.object(ace_music, 'verify_weights_strict', return_value=['config.json:hash']) as strict:
            self.assertFalse(ace_music.weights_ready(_env(self.root)))
        strict.assert_called_once()

    def test_strict_detects_missing_size_hash_and_escape(self) -> None:
        manifest = ace_music.load_model_manifest()
        problems = ace_music.verify_weights_strict(self.engine / 'models')
        self.assertTrue(problems)
        self.assertTrue(all(p.endswith(':missing') for p in problems))
        # One correct-size file with wrong content reports :hash.
        entry = manifest.files[0]
        path = self.engine / 'models' / entry.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'\x00' * entry.bytes)
        problems = ace_music.verify_weights_strict(self.engine / 'models')
        self.assertIn(f'{entry.path}:hash', problems)
        # Truncated file reports :size.
        path.write_bytes(b'x' * (entry.bytes - 1))
        problems = ace_music.verify_weights_strict(self.engine / 'models')
        self.assertIn(f'{entry.path}:size', problems)
        # Symlink escape is never trusted.
        outside = self.root / 'outside.bin'
        outside.write_bytes(b'x' * entry.bytes)
        path.unlink()
        path.symlink_to(outside)
        problems = ace_music.verify_weights_strict(self.engine / 'models')
        self.assertIn(f'{entry.path}:escape', problems)


class SetupDispatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.engine = self.root / 'engines' / 'ACE-Music-V1-Flash'
        self.engine.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _patched_success(self, context: InstallContext, *, binary_ok: bool = True) -> Any:
        """Patch every external boundary of setup; return the run recorder."""
        runs: list[list[str]] = []

        async def fake_run(argv: list[str], **kwargs: Any) -> None:
            runs.append(list(argv))

        (self.engine / 'target' / 'release').mkdir(parents=True, exist_ok=True)
        binary = self.engine / 'target' / 'release' / 'acemusic'
        binary.write_bytes(b'fake-binary')
        (self.engine / 'Cargo.lock').write_bytes(b'lock')
        (self.engine / 'uv.lock').write_bytes(b'lock')
        return (
            patch.object(ace_music, 'prerequisite_gaps', return_value=[]),
            patch.object(ace_music, '_cargo_path', return_value='/usr/bin/cargo'),
            patch.object(ace_music, 'is_managed', return_value=True),
            patch.object(ace_music, 'patch_state', return_value='applied'),
            patch.object(ace_music, 'verify_pinned_source', return_value=True),
            patch.object(ace_music, 'source_modifications', return_value=[]),
            patch.object(ace_music, 'environment_fingerprint', return_value='f' * 64),
            patch.object(ace_music, '_sha256', return_value='e' * 64),
            patch.object(ace_music, '_run_output', new=AsyncMock(return_value='acemusic 0.1.1')),
            patch.object(ace_music, 'verify_no_autostart', new=AsyncMock(return_value=[])),
            patch('app.module_install._check_environment', new=AsyncMock(return_value=None)),
            patch.object(context, 'run', new=fake_run),
            patch.object(ace_music, '_record_owned'),
            runs,
        )

    def test_full_setup_writes_receipt_and_verifies(self) -> None:
        env = _env(self.root)
        context = _context(env)
        *patchers, runs = self._patched_success(context)
        version_mock = AsyncMock(return_value='acemusic 0.1.1')
        patchers[8] = patch.object(ace_music, '_run_output', new=version_mock)
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        outcome = self._run(ace_music.setup(context, False))
        self.assertEqual(outcome.state, 'verified')
        receipt = ace_music.load_receipt(self.engine)
        self.assertIsNotNone(receipt)
        assert receipt is not None
        self.assertEqual(receipt.source_commit, ace_music.SOURCE_COMMIT)
        self.assertEqual(receipt.patches, dict(ace_music.PATCHES))
        self.assertEqual(receipt.models, {})
        commands = [' '.join(argv) for argv in runs]
        self.assertTrue(any('sync' in command and '--locked' in command and '--extra' in command and 'mlx' in command
                            for command in commands))
        self.assertTrue(any('build' in command and '--release' in command and '--locked' in command for command in commands))
        self.assertTrue(any(command.endswith('serve --help') for command in commands))
        self.assertTrue(any(command.endswith('run --help') for command in commands))
        version_calls = [call for call in version_mock.call_args_list if call.args and call.args[0][-1] == '--version']
        self.assertTrue(version_calls, 'setup must verify the installed CLI version')

    def test_no_autostart_failure_blocks_install(self) -> None:
        env = _env(self.root)
        context = _context(env)
        *patchers, runs = self._patched_success(context)
        patchers[9] = patch.object(ace_music, 'verify_no_autostart', new=AsyncMock(return_value=['listener_created']))
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        outcome = self._run(ace_music.setup(context, False))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('no-autostart', outcome.detail)

    def test_wrong_source_revision_blocks_build(self) -> None:
        env = _env(self.root)
        context = _context(env)
        *patchers, runs = self._patched_success(context)
        patchers[4] = patch.object(ace_music, 'verify_pinned_source', return_value=False)
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        outcome = self._run(ace_music.setup(context, False))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('pinned commit', outcome.detail)
        self.assertFalse(any('build' in ' '.join(argv) for argv in runs))

    def test_external_checkout_is_preserved(self) -> None:
        env = _env(self.root)
        context = _context(env)
        with patch.object(ace_music, 'prerequisite_gaps', return_value=[]), \
                patch.object(ace_music, 'is_managed', return_value=False):
            outcome = self._run(ace_music.setup(context, True))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('preserved', outcome.detail)

    def _run(self, coro: Any) -> Any:
        return asyncio.run(coro)


class DownloadIsolationTest(unittest.TestCase):
    """Model download uses the shared resumable/verified downloader with small fixtures."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.engine = self.root / 'engines' / 'ACE-Music-V1-Flash'
        (self.engine / 'models').mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mismatched_existing_file_is_quarantined_not_overwritten(self) -> None:
        env = _env(self.root)
        context = _context(env)
        small = b'small fixture content'
        digest = hashlib.sha256(small).hexdigest()
        manifest = ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=len(small),
            files=(ace_music.AceMusicModelFile(path='lm-mlx-4bit/model.safetensors',
                                               bytes=len(small), sha256=digest, storage='lfs'),))
        receipt = ace_music.AceMusicInstallReceipt(
            schema_version=1, source_commit=ace_music.SOURCE_COMMIT, patches={},
            binary_sha256='a' * 64, cargo_lock_sha256='b' * 64, uv_lock_sha256='c' * 64,
            environment_fingerprint='d' * 64, runtime_profile='mlx-4bit', installed_at='now', models={})
        destination = self.engine / 'models' / 'lm-mlx-4bit' / 'model.safetensors'
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b'user data that must not be destroyed')

        async def fake_download(artifact: Any, dest: Path, ctx: Any, **kwargs: Any) -> Path:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(small)
            return dest

        with patch.object(ace_music, 'load_model_manifest', return_value=manifest), \
                patch.object(ace_music, 'download_artifact', new=fake_download):
            outcome = self._run(ace_music._download_models(context, self.engine, receipt))
        self.assertEqual(outcome.state, 'verified')
        self.assertEqual(destination.read_bytes(), small)
        quarantine = destination.with_name(destination.name + '.quarantine')
        self.assertTrue(quarantine.is_file())
        self.assertEqual(quarantine.read_bytes(), b'user data that must not be destroyed')
        updated = ace_music.load_receipt(self.engine)
        assert updated is not None
        self.assertIn('lm-mlx-4bit/model.safetensors', updated.models)

    def test_verified_existing_file_is_preserved_without_download(self) -> None:
        env = _env(self.root)
        context = _context(env)
        small = b'small fixture content'
        digest = hashlib.sha256(small).hexdigest()
        manifest = ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=len(small),
            files=(ace_music.AceMusicModelFile(path='config.json', bytes=len(small), sha256=digest, storage='raw'),))
        destination = self.engine / 'models' / 'config.json'
        destination.write_bytes(small)
        receipt = ace_music.AceMusicInstallReceipt(
            schema_version=1, source_commit=ace_music.SOURCE_COMMIT, patches={},
            binary_sha256='a' * 64, cargo_lock_sha256='b' * 64, uv_lock_sha256='c' * 64,
            environment_fingerprint='d' * 64, runtime_profile='mlx-4bit', installed_at='now',
            models={'config.json': ace_music.AceMusicVerifiedModel(
                bytes=len(small), sha256=digest, size=len(small), mtime_ns=destination.stat().st_mtime_ns)})

        async def fail_download(*args: Any, **kwargs: Any) -> Path:
            raise AssertionError('verified file must not be downloaded again')

        with patch.object(ace_music, 'load_model_manifest', return_value=manifest), \
                patch.object(ace_music, 'download_artifact', new=fail_download):
            outcome = self._run(ace_music._download_models(context, self.engine, receipt))
        self.assertEqual(outcome.state, 'verified')
        self.assertEqual(destination.read_bytes(), small)

    def _run(self, coro: Any) -> Any:
        return asyncio.run(coro)


class TermsAndTrainingGuardTest(unittest.TestCase):
    def test_setup_terms_gate_includes_ace_music(self) -> None:
        from app.api import routes_modules
        from app.module_contracts import ModuleInstallRequest

        class StopAfterGate(Exception):
            pass

        sentinel = object()
        from unittest.mock import MagicMock
        fake_service = MagicMock(return_value=MagicMock(create=AsyncMock(return_value=sentinel)))
        with patch.object(routes_modules, 'require_usage') as require, \
                patch.object(routes_modules, 'service', fake_service):
            body = ModuleInstallRequest.model_validate(
                {'features': ['ace_music'], 'download_models': True, 'plan_token': 'a' * 64})
            asyncio.run(routes_modules.create_job(body))
        gated = [call for call in require.call_args_list if call.args and call.args[0] == 'ace_music']
        self.assertTrue(gated, 'ace_music model downloads must pass the setup terms gate')

    def test_editor_track_with_ace_ancestor_is_restricted(self) -> None:
        from app import music_training_sources
        from app.music_lora_contracts import MusicLoraError
        from app.music_training_source_contracts import MusicLoraSource
        db.get_db()
        db.get_db().execute('DELETE FROM tracks WHERE model IN (\'ace_music\', \'editor\')')
        db.get_db().execute(
            'INSERT INTO tracks (model, created_at, title, lyrics, seed, duration_ms, wall_ms, params_json, audio_path, abc_path, short_id) '
            "VALUES ('ace_music', 'now', 'gen', '', NULL, NULL, NULL, '{}', '/tmp/x.wav', NULL, 'acegen1')")
        db.get_db().execute(
            'INSERT INTO tracks (model, created_at, title, lyrics, seed, duration_ms, wall_ms, params_json, audio_path, abc_path, short_id) '
            "VALUES ('editor', 'now', 'edit', '', NULL, NULL, NULL, ?, '/tmp/y.wav', NULL, 'edit001')",
            (json.dumps({'source_track_ids': [db.get_db().execute(
                "SELECT id FROM tracks WHERE short_id='acegen1'").fetchone()[0]]}),))
        db.get_db().commit()
        sample = MusicLoraSource.model_validate({'track_id': db.get_db().execute(
            "SELECT id FROM tracks WHERE short_id='edit001'").fetchone()[0]})
        with self.assertRaises(MusicLoraError) as ctx:
            music_training_sources.source_path(sample, prefix='music_training')
        self.assertTrue(ctx.exception.code.endswith('track_license_restricted'))
        db.get_db().execute("DELETE FROM tracks WHERE short_id IN ('acegen1', 'edit001')")
        db.get_db().commit()


class PlanSizingTest(unittest.TestCase):
    def test_plan_reports_manifest_size_only_with_downloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = _env(root)
            with patch.object(catalog, 'configured_environment', return_value=env), \
                    patch.object(catalog, 'inventory', new=AsyncMock(return_value=_inventory(env))):
                with_downloads = self._run(plan(ModulePlanRequest(features=['ace_music'], download_models=True), env))
                without = self._run(plan(ModulePlanRequest(features=['ace_music'], download_models=False), env))
            sizes = {step.module_id: step.estimated_download_bytes for step in with_downloads.steps}
            self.assertEqual(sizes.get('ace_music'), ace_music.load_model_manifest().total_bytes)
            sizes_off = {step.module_id: step.estimated_download_bytes for step in without.steps}
            self.assertEqual(sizes_off.get('ace_music'), 0)

    def _run(self, coro: Any) -> Any:
        return asyncio.run(coro)


def _inventory(env: ModuleEnvironment) -> Any:
    from app.module_contracts import ModuleInventory, ModuleInfo
    media = ModuleInfo(
        id='media', name='Media', description='Shared media tools.', state='ready',
        supported=True, managed=True, automation='automatic', dependencies=[], capabilities=[],
        evidence=[], actions=[], estimated_download_bytes=None, can_reinstall=False)
    info = ModuleInfo(
        id='ace_music', name='ACE Music', description='Whole-song generation.', state='missing',
        supported=True, managed=True, automation='automatic', dependencies=[], capabilities=[],
        evidence=[], actions=[], estimated_download_bytes=None, can_reinstall=False)
    return ModuleInventory(platform='darwin', architecture='arm64', acceleration='apple_silicon',
                           managed_root=str(env.root), free_bytes=None, checked_at='now', modules=[media, info],
                           recommended_features=[])


if __name__ == '__main__':
    unittest.main()