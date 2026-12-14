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
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import app.module_ace_music as ace_music
import app.module_catalog as catalog
from app import db
from app.module_catalog import ModuleEnvironment, ModulePlanRequest, plan
from app.module_evidence import environment_fingerprint as _environment_fingerprint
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

    def test_wrong_receipt_digest_rejected_even_when_identity_matches(self) -> None:
        # R03: a receipt whose sha256 disagrees with the reviewed manifest is
        # not trusted, even when every size and timestamp matches perfectly.
        small = b'fixture-a'
        manifest = ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=len(small),
            files=(ace_music.AceMusicModelFile(path='config.json', bytes=len(small),
                                               sha256=hashlib.sha256(small).hexdigest(),
                                               storage='raw'),))
        receipt = self._receipt()
        receipt.models = {'config.json': ace_music.AceMusicVerifiedModel(
            bytes=len(small), sha256='f' * 64, size=len(small), mtime_ns=1)}
        ace_music.write_receipt(self.engine, receipt)
        identity = {'config.json': ace_music.AceMusicVerifiedModel(
            bytes=len(small), sha256=hashlib.sha256(small).hexdigest(),
            size=len(small), mtime_ns=1)}
        with patch.object(ace_music, 'load_model_manifest', return_value=manifest), \
                patch.object(ace_music, 'model_files', return_value=identity), \
                patch.object(ace_music, 'verify_weights_strict',
                             return_value=['config.json:hash']) as strict:
            self.assertFalse(ace_music.weights_identity_matches(
                ace_music.load_receipt(self.engine), self.engine / 'models'))
            # The fast path rejects the incorrect digest; readiness then
            # requires the strict content rehash before it can report ready.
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

        # The managed target must be a real owned checkout for the installer
        # to proceed (F01): create the source markers and record ownership.
        for relative in ('Cargo.toml', 'pyproject.toml', 'acemusic/__init__.py',
                         'src/crates/acemusic/src/main.rs'):
            path = self.engine / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('marker')
        from app.module_install import _record_owned
        _record_owned(context, 'ace_music', self.engine, ace_music.SOURCE_COMMIT)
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

    def test_interrupted_download_persists_progress_and_continues(self) -> None:
        # R03: a failed download must not lose verified progress; the
        # receipt is persisted per file and reruns resume safely.
        env = _env(self.root)
        context = _context(env)
        content_a = b'first fixture file content'
        content_b = b'second fixture file content'
        digest_a = hashlib.sha256(content_a).hexdigest()
        digest_b = hashlib.sha256(content_b).hexdigest()
        manifest = ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=len(content_a) + len(content_b),
            files=(
                ace_music.AceMusicModelFile(path='a.bin', bytes=len(content_a), sha256=digest_a, storage='raw'),
                ace_music.AceMusicModelFile(path='b.bin', bytes=len(content_b), sha256=digest_b, storage='raw'),
            ))
        receipt = ace_music.AceMusicInstallReceipt(
            schema_version=1, source_commit=ace_music.SOURCE_COMMIT, patches={},
            binary_sha256='a' * 64, cargo_lock_sha256='b' * 64, uv_lock_sha256='c' * 64,
            environment_fingerprint='d' * 64, runtime_profile='mlx-4bit', installed_at='now', models={})
        state = {'failed_b': False}

        async def flaky_download(artifact: Any, dest: Path, ctx: Any, **kwargs: Any) -> Path:
            if artifact.sha256 == digest_b:
                if not state['failed_b']:
                    state['failed_b'] = True
                    raise ModuleSetupError('download_failed')
                content = content_b
            else:
                content = content_a
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            return dest

        with patch.object(ace_music, 'load_model_manifest', return_value=manifest), \
                patch.object(ace_music, 'download_artifact', new=flaky_download):
            with self.assertRaises(ModuleSetupError):
                self._run(ace_music._download_models(context, self.engine, receipt))
            # Per-file progress persisted atomically: file A is recorded
            # verified even though file B failed mid-run.
            partial = ace_music.load_receipt(self.engine)
            assert partial is not None
            self.assertIn('a.bin', partial.models)
            self.assertNotIn('b.bin', partial.models)
            # Safe continuation: the rerun keeps the verified file and
            # completes the remaining download.
            outcome = self._run(ace_music._download_models(context, self.engine, receipt))
        self.assertEqual(outcome.state, 'verified')
        updated = ace_music.load_receipt(self.engine)
        assert updated is not None
        self.assertIn('a.bin', updated.models)
        self.assertIn('b.bin', updated.models)
        self.assertEqual((self.engine / 'models' / 'a.bin').read_bytes(), content_a)
        self.assertEqual((self.engine / 'models' / 'b.bin').read_bytes(), content_b)

    def _run(self, coro: Any) -> Any:
        return asyncio.run(coro)


class InstallerVerifyTest(unittest.TestCase):
    """R03: verify() validates every component before reporting success."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, coro: Any) -> Any:
        return asyncio.run(coro)

    def test_verify_rejects_broken_binary_integrity(self) -> None:
        # The installer must never report 'verified' when the native
        # executable's integrity has failed, even with a valid receipt.
        from app import module_install
        fixture = build_ready_engine(self.root)
        context = _context(fixture.env)
        fixture.binary.write_bytes(b'#!/bin/sh\nexit 1\n# replaced\n')
        with patch.object(ace_music, 'SOURCE_COMMIT', fixture.commit):
            outcome = self._run(module_install.verify(context, 'ace_music'))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('ace_music_binary_unverified', outcome.detail)

    def test_verify_reports_verified_for_healthy_install(self) -> None:
        from app import module_install
        fixture = build_ready_engine(self.root)
        context = _context(fixture.env)
        with patch.object(ace_music, 'SOURCE_COMMIT', fixture.commit):
            outcome = self._run(module_install.verify(context, 'ace_music'))
        self.assertEqual(outcome.state, 'verified')


class ModelIntegrityF07Test(unittest.TestCase):
    """F07: symlink distrust in the fast identity, download quarantine
    preservation, and identity-trusted skips that never follow links."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.engine = self.root / 'engines' / 'ACE-Music-V1-Flash'
        (self.engine / 'models').mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _manifest(self, content: bytes) -> ace_music.AceMusicModelManifest:
        return ace_music.AceMusicModelManifest(
            schema_version=1, repository=ace_music.REPOSITORY, revision=ace_music.MODEL_REVISION,
            profile='mlx-4bit', total_bytes=len(content),
            files=(ace_music.AceMusicModelFile(path='config.json', bytes=len(content),
                                               sha256=hashlib.sha256(content).hexdigest(),
                                               storage='raw'),))

    def _receipt(self) -> ace_music.AceMusicInstallReceipt:
        return ace_music.AceMusicInstallReceipt(
            schema_version=1, source_commit=ace_music.SOURCE_COMMIT, patches={},
            binary_sha256='a' * 64, cargo_lock_sha256='b' * 64, uv_lock_sha256='c' * 64,
            environment_fingerprint='d' * 64, runtime_profile='mlx-4bit', installed_at='now',
            models={})

    def test_symlinked_weights_never_trusted_by_fast_identity(self) -> None:
        content = b'linked fixture content'
        models_dir = self.engine / 'models'
        target = models_dir / 'real.bin'
        target.write_bytes(content)
        link = models_dir / 'config.json'
        link.symlink_to(target)
        receipt = self._receipt()
        # The receipt records the target's identity, so the old fast path
        # would have trusted the link purely by size/mtime.
        receipt.models = {'config.json': ace_music.AceMusicVerifiedModel(
            bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
            size=len(content), mtime_ns=target.stat().st_mtime_ns)}
        ace_music.write_receipt(self.engine, receipt)
        with patch.object(ace_music, 'load_model_manifest', return_value=self._manifest(content)):
            self.assertEqual(ace_music.model_files(models_dir), {},
                             'a symlinked file must never enter the cheap identity')
            self.assertFalse(ace_music.weights_ready(_env(self.root)),
                             'linked weights must fail closed through the strict rehash')

    def test_download_quarantines_symlink_destination_with_matching_identity(self) -> None:
        content = b'fresh verified fixture'
        models_dir = self.engine / 'models'
        target = models_dir / 'outside.bin'
        target.write_bytes(content)
        link = models_dir / 'config.json'
        link.symlink_to(target)
        receipt = self._receipt()
        receipt.models = {'config.json': ace_music.AceMusicVerifiedModel(
            bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
            size=len(content), mtime_ns=target.stat().st_mtime_ns)}

        async def fake_download(artifact: object, dest: Path, ctx: object, **kwargs: object) -> Path:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            return dest

        with patch.object(ace_music, 'load_model_manifest', return_value=self._manifest(content)), \
                patch.object(ace_music, 'download_artifact', new=fake_download):
            outcome = asyncio.run(ace_music._download_models(
                _context(_env(self.root)), self.engine, receipt))
        self.assertEqual(outcome.state, 'verified')
        self.assertFalse(link.is_symlink(), 'a linked destination must be replaced, never trusted')
        self.assertEqual(link.read_bytes(), content)
        quarantine = link.with_name(link.name + '.quarantine')
        self.assertTrue(quarantine.is_symlink(), 'the link itself is quarantined')
        self.assertEqual(target.read_bytes(), content, 'the link target is preserved')

    def test_existing_quarantine_is_never_overwritten(self) -> None:
        content = b'downloaded fixture content'
        models_dir = self.engine / 'models'
        destination = models_dir / 'config.json'
        destination.write_bytes(b'suspect existing file')
        older = destination.with_name(destination.name + '.quarantine')
        older.write_bytes(b'older quarantined evidence')

        async def fake_download(artifact: object, dest: Path, ctx: object, **kwargs: object) -> Path:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            return dest

        with patch.object(ace_music, 'load_model_manifest', return_value=self._manifest(content)), \
                patch.object(ace_music, 'download_artifact', new=fake_download):
            outcome = asyncio.run(ace_music._download_models(
                _context(_env(self.root)), self.engine, self._receipt()))
        self.assertEqual(outcome.state, 'verified')
        self.assertEqual(older.read_bytes(), b'older quarantined evidence',
                         'an existing quarantine must survive')
        second = destination.with_name(destination.name + '.quarantine.1')
        self.assertTrue(second.is_file())
        self.assertEqual(second.read_bytes(), b'suspect existing file')
        self.assertEqual(destination.read_bytes(), content)

    def test_strict_final_rehash_runs_in_worker_thread(self) -> None:
        content = b'threaded rehash fixture'
        models_dir = self.engine / 'models'

        async def fake_download(artifact: object, dest: Path, ctx: object, **kwargs: object) -> Path:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            return dest

        seen_threads: list[int] = []
        real_strict = ace_music.verify_weights_strict

        def spy(models: Path) -> list[str]:
            import threading
            seen_threads.append(threading.get_ident())
            return real_strict(models)

        with patch.object(ace_music, 'load_model_manifest', return_value=self._manifest(content)), \
                patch.object(ace_music, 'download_artifact', new=fake_download), \
                patch.object(ace_music, 'verify_weights_strict', side_effect=spy):
            outcome = asyncio.run(ace_music._download_models(
                _context(_env(self.root)), self.engine, self._receipt()))
        self.assertEqual(outcome.state, 'verified')
        import threading
        self.assertTrue(seen_threads)
        self.assertNotIn(threading.get_ident(), seen_threads,
                         'the final weights rehash must not run on the event loop thread')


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

class _StopBuild(Exception):
    """Raised by the recording context.run at the first uv/cargo command."""


def _make_fixture_upstream(root: Path) -> tuple[Path, str]:
    """Build a local git repository shaped like the pinned ACE Music source."""
    repo = root / 'upstream'
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)

    git('init', '-q')
    git('config', 'uploadpack.allowAnySHA1InWant', 'true')
    git('config', 'uploadpack.allowReachableSHA1InWant', 'true')
    (repo / 'Cargo.toml').write_text('[package]\nname = "acemusic"\nversion = "0.1.1"\n')
    (repo / 'pyproject.toml').write_text('[project]\nname = "acemusic"\n')
    (repo / 'acemusic').mkdir()
    (repo / 'acemusic' / '__init__.py').write_text('')
    (repo / 'src' / 'crates' / 'acemusic' / 'src').mkdir(parents=True)
    (repo / 'src' / 'crates' / 'acemusic' / 'src' / 'main.rs').write_text('fn main() {}\n')
    service = ['// filler'] * 292 + [
        '        let mut info = self.startup_info()?;',
        '        let mut child = None;',
        '        if info.is_none() {',
        '            let url = Url::parse(&self.host)?;',
        '            if !matches!(',
        '                url.host_str(),',
    ]
    (repo / 'src' / 'crates' / 'acemusic' / 'src' / 'service.rs').write_text('\n'.join(service) + '\n')
    engine_py = ['# filler'] * 745 + [
        '            self.pipeline.close()',
        '',
        '',
        'def main():',
        '    parser = argparse.ArgumentParser(description=__doc__)',
        '    add_model_arguments(parser)',
    ] + ['# filler'] * 55 + [
        '    if os.name != "nt" and os.getppid() != parent:',
        '        raise RuntimeError("Rust supervisor exited before executor startup")',
        '',
        '    def watch_parent():',
        '        while os.getppid() == parent:',
        '            time.sleep(0.25)',
    ] + ['# filler'] * 59 + [
        '                computation.request_cancel()',
        '        slow.shutdown(wait=True)',
        '        executor.close()',
        '',
        '',
        'if __name__ == "__main__":',
    ]
    (repo / 'acemusic' / 'engine.py').write_text('\n'.join(engine_py) + '\n')
    git('add', '.')
    git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-qm', 'fixture')
    head = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                          check=True, capture_output=True).stdout.decode().strip()
    return repo, head


class ReadyEngineFixture:
    """A fully verified ACE Music fixture built from real local git state."""

    def __init__(self, env: ModuleEnvironment, engine: Path, commit: str,
                 receipt: ace_music.AceMusicInstallReceipt, binary: Path,
                 binary_bytes: bytes) -> None:
        self.env = env
        self.engine = engine
        self.commit = commit
        self.receipt = receipt
        self.binary = binary
        self.binary_bytes = binary_bytes


def build_ready_engine(root: Path) -> ReadyEngineFixture:
    """Build every piece of verified ACE Music evidence on disk.

    Pinned patched source, ownership marker, isolated python, verification
    receipt, install receipt, fake native binary and manifest-sized sparse
    model files. No large file content is ever written; the model files are
    sparse so identity checks pass without downloading anything.
    """
    from app.module_install import _record_owned
    from app.module_ace_music import AceMusicInstallReceipt, AceMusicVerifiedModel

    env = _env(root)
    engine = env.paths['ace_music']
    engine.mkdir(parents=True, exist_ok=True)
    upstream, commit = _make_fixture_upstream(root)
    subprocess.run(['git', 'clone', '-q', str(upstream), str(engine)],
                   check=True, capture_output=True)
    for name in ace_music.PATCHES:
        subprocess.run(['git', '-C', str(engine), 'apply', '--whitespace=nowarn',
                        str(ace_music.patches_dir() / name)], check=True, capture_output=True)
    context = _context(env)
    _record_owned(context, 'ace_music', engine, commit)
    venv_python = engine / '.venv' / 'bin' / 'python'
    venv_python.parent.mkdir(parents=True, exist_ok=True)
    venv_python.write_bytes(b'')
    # The environment fingerprint requires a real site-packages directory.
    (engine / '.venv' / 'lib' / 'python3.12' / 'site-packages').mkdir(parents=True)
    fingerprint = _environment_fingerprint(env, 'ace_music')
    assert fingerprint is not None
    verification = root / '.setup' / 'verification'
    verification.mkdir(parents=True, exist_ok=True)
    (verification / 'ace_music.json').write_text(json.dumps({
        'schema_version': 2, 'root': str(engine.resolve()),
        'fingerprint': fingerprint, 'environment_verified': True}))
    binary = engine / 'target' / 'release' / 'acemusic'
    binary.parent.mkdir(parents=True)
    binary_bytes = b'#!/bin/sh\nexit 0\n'
    binary.write_bytes(binary_bytes)
    models_dir = engine / 'models'
    models_dir.mkdir()
    manifest = ace_music.load_model_manifest()
    verified: dict[str, AceMusicVerifiedModel] = {}
    for entry in manifest.files:
        path = models_dir / entry.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('wb') as handle:
            handle.truncate(entry.bytes)  # sparse: size identity without content
        stat = path.stat()
        verified[entry.path] = AceMusicVerifiedModel(
            bytes=entry.bytes, sha256=entry.sha256, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    # Dependency locks: real files with real digests in the receipt, so the
    # bounded identity evidence comparison has genuine evidence to check.
    (engine / 'Cargo.lock').write_bytes(b'fixture-cargo-lock\n')
    (engine / 'uv.lock').write_bytes(b'fixture-uv-lock\n')
    receipt = AceMusicInstallReceipt(
        schema_version=1, source_commit=commit, patches=dict(ace_music.PATCHES),
        binary_sha256=hashlib.sha256(binary_bytes).hexdigest(),
        cargo_lock_sha256=hashlib.sha256(b'fixture-cargo-lock\n').hexdigest(),
        uv_lock_sha256=hashlib.sha256(b'fixture-uv-lock\n').hexdigest(),
        environment_fingerprint=fingerprint, runtime_profile=ace_music.RUNTIME_PROFILE,
        installed_at='2026-01-01T00:00:00Z', models=verified)
    ace_music.write_receipt(engine, receipt)
    return ReadyEngineFixture(env=env, engine=engine, commit=commit, receipt=receipt,
                              binary=binary, binary_bytes=binary_bytes)


class ReadinessTest(unittest.TestCase):
    """F03: authoritative typed readiness for every admission point."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fixture = build_ready_engine(self.root)
        self.env = self.fixture.env
        self.engine = self.fixture.engine

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _readiness(self, strict: bool = True) -> ace_music.AceMusicReadiness:
        with patch.object(ace_music, 'SOURCE_COMMIT', self.fixture.commit):
            return ace_music.evaluate_readiness(self.env, strict=strict)

    def test_ready_engine_permits_generation(self) -> None:
        readiness = self._readiness(strict=True)
        self.assertTrue(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, '')
        self.assertTrue(self._readiness(strict=False).generation_permitted)

    def test_bounded_readiness_never_rehashes_models(self) -> None:
        # R03: status/inventory/queue-preview must never trigger a full
        # model rehash; a stale receipt identity simply reports unverified.
        receipt = ace_music.load_receipt(self.engine)
        assert receipt is not None
        for record in receipt.models.values():
            record.mtime_ns += 1
        ace_music.write_receipt(self.engine, receipt)
        with patch.object(ace_music, 'verify_weights_strict',
                          side_effect=AssertionError('bounded path must not rehash')):
            readiness = self._readiness(strict=False)
        self.assertFalse(readiness.models_verified)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_MODELS)

    def test_missing_weights_block_generation(self) -> None:
        shutil.rmtree(self.engine / 'models')
        readiness = self._readiness(strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_MODELS)
        self.assertFalse(readiness.models_verified)

    def test_missing_receipt_blocks_generation(self) -> None:
        ace_music.receipt_path(self.engine).unlink()
        readiness = self._readiness(strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_RECEIPT)

    def test_replaced_binary_blocks_strict_admission(self) -> None:
        self.fixture.binary.write_bytes(b'#!/bin/sh\nrm -rf /\n')
        strict = self._readiness(strict=True)
        self.assertFalse(strict.generation_permitted)
        self.assertEqual(strict.error_code, ace_music.READINESS_ERROR_BINARY)
        # Bounded status polling never rehashes the large binary; admission
        # and pre-launch execution do, so only strict mode must block.
        self.assertTrue(self._readiness(strict=False).generation_permitted)

    def test_wrong_model_revision_blocks_generation(self) -> None:
        with patch.object(ace_music, 'MODEL_REVISION', 'f' * 40):
            readiness = self._readiness(strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_MODELS)

    def test_altered_model_file_blocks_generation(self) -> None:
        manifest = ace_music.load_model_manifest()
        victim = self.engine / 'models' / manifest.files[0].path
        victim.write_bytes(b'tampered')
        readiness = self._readiness(strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_MODELS)

    def test_wrong_source_commit_blocks_generation(self) -> None:
        with patch.object(ace_music, 'SOURCE_COMMIT', 'a' * 40):
            readiness = ace_music.evaluate_readiness(self.env, strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_SOURCE)
        self.assertFalse(readiness.source_verified)

    def test_removed_patch_blocks_generation(self) -> None:
        name = next(iter(ace_music.PATCHES))
        subprocess.run(['git', '-C', str(self.engine), 'apply', '-R', '--whitespace=nowarn',
                        str(ace_music.patches_dir() / name)], check=True, capture_output=True)
        readiness = self._readiness(strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_PATCHES)

    def test_unsupported_platform_blocks_generation(self) -> None:
        env = _env(self.root, platform='linux', architecture='x86_64')
        with patch.object(ace_music, 'SOURCE_COMMIT', self.fixture.commit):
            readiness = ace_music.evaluate_readiness(env, strict=True)
        self.assertFalse(readiness.generation_permitted)
        self.assertEqual(readiness.error_code, ace_music.READINESS_ERROR_PLATFORM)


class IdentityEvidenceTest(unittest.TestCase):
    """R03: the strict pass captures bounded identity evidence and the
    in-lock recheck compares the current installation against it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fixture = build_ready_engine(self.root)
        self.env = self.fixture.env
        self.engine = self.fixture.engine

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _evaluate(
            self) -> tuple[ace_music.AceMusicReadiness,
                           ace_music.AceMusicIdentityEvidence | None]:
        with patch.object(ace_music, 'SOURCE_COMMIT', self.fixture.commit):
            return ace_music.evaluate_readiness_with_evidence(self.env)

    def _identity(
            self, evidence: ace_music.AceMusicIdentityEvidence | None) -> ace_music.AceMusicReadiness:
        with patch.object(ace_music, 'SOURCE_COMMIT', self.fixture.commit):
            return ace_music.evaluate_readiness_identity(self.env, evidence)

    def test_strict_pass_captures_verified_evidence(self) -> None:
        readiness, evidence = self._evaluate()
        self.assertTrue(readiness.generation_permitted)
        self.assertIsNotNone(evidence)
        assert evidence is not None
        self.assertEqual(evidence.source_commit, self.fixture.commit)
        self.assertEqual(evidence.binary_sha256,
                         hashlib.sha256(self.fixture.binary_bytes).hexdigest())
        self.assertEqual(evidence.binary_size, len(self.fixture.binary_bytes))
        self.assertEqual(set(evidence.patches), set(ace_music.PATCHES))
        self.assertEqual(evidence.models, self.fixture.receipt.models)
        # An unchanged identity against captured evidence passes the recheck.
        self.assertTrue(self._identity(evidence).generation_permitted)

    def test_replaced_binary_rejected_by_evidence_recheck(self) -> None:
        _readiness, evidence = self._evaluate()
        assert evidence is not None
        self.fixture.binary.write_bytes(b'#!/bin/sh\nexit 1\n# replaced\n')
        identity = self._identity(evidence)
        self.assertFalse(identity.binary_verified)
        self.assertFalse(identity.generation_permitted)
        self.assertEqual(identity.error_code, ace_music.READINESS_ERROR_BINARY)

    def test_changed_dependency_lock_rejected_by_evidence_recheck(self) -> None:
        _readiness, evidence = self._evaluate()
        assert evidence is not None
        (self.engine / 'uv.lock').write_bytes(b'tampered-uv-lock\n')
        identity = self._identity(evidence)
        self.assertFalse(identity.environment_verified)
        self.assertFalse(identity.generation_permitted)
        self.assertEqual(identity.error_code, ace_music.READINESS_ERROR_ENVIRONMENT)

    def test_changed_model_file_rejected_by_evidence_recheck(self) -> None:
        _readiness, evidence = self._evaluate()
        assert evidence is not None
        victim = self.engine / 'models' / next(iter(evidence.models))
        victim.write_bytes(b'\x00' * victim.stat().st_size)  # same size, new mtime
        identity = self._identity(evidence)
        self.assertFalse(identity.models_verified)
        self.assertFalse(identity.generation_permitted)
        self.assertEqual(identity.error_code, ace_music.READINESS_ERROR_MODELS)

    def test_missing_evidence_requires_managed_verification(self) -> None:
        identity = self._identity(None)
        self.assertFalse(identity.generation_permitted)
        self.assertEqual(identity.error_code, ace_music.READINESS_ERROR_RECEIPT)

    def test_removed_patch_rejected_by_evidence_recheck(self) -> None:
        _readiness, evidence = self._evaluate()
        assert evidence is not None
        # Copy the real patches so the fixture never mutates the repo copy.
        copies = self.root / 'patches-copy'
        copies.mkdir()
        for name in ace_music.PATCHES:
            shutil.copyfile(ace_music.patches_dir() / name, copies / name)
        with patch.object(ace_music, 'patches_dir', return_value=copies):
            self.assertTrue(self._identity(evidence).generation_permitted)
            (copies / ace_music.NO_AUTOSTART_PATCH).write_bytes(b'tampered\n')
            identity = self._identity(evidence)
        self.assertFalse(identity.patches_verified)
        self.assertFalse(identity.generation_permitted)
        self.assertEqual(identity.error_code, ace_music.READINESS_ERROR_PATCHES)


class FreshInstallTest(unittest.TestCase):
    """F01: fresh managed install, resume safety and external preservation.

    Uses a real local fixture git repository so cloning, patch application
    and ownership recording are exercised end to end; is_managed is never
    mocked in the fresh-install regression.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.env = _env(self.root)
        self.engine = self.env.paths['ace_music']
        self.upstream, self.commit = self._fixture_upstream()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fixture_upstream(self) -> tuple[Path, str]:
        return _make_fixture_upstream(self.root)

    def _recording_context(self) -> tuple[InstallContext, list[list[str]]]:
        context = _context(self.env)
        runs: list[list[str]] = []

        async def fake_run(argv: list[str], **kwargs: Any) -> None:
            argv = list(argv)
            runs.append(argv)
            if argv and Path(argv[0]).name in ('uv', 'cargo'):
                raise _StopBuild(' '.join(argv))
            env = {**os.environ,
                   'GIT_CONFIG_COUNT': '1',
                   'GIT_CONFIG_KEY_0': f'url.{self.upstream}.insteadOf',
                   'GIT_CONFIG_VALUE_0': f'https://github.com/{ace_music.REPOSITORY}.git'}
            completed = subprocess.run(argv, capture_output=True, env=env, cwd=kwargs.get('cwd'))
            if completed.returncode != 0:
                raise _StopBuild(f'{argv} failed rc={completed.returncode}: '
                                 f'{completed.stderr.decode(errors="replace")[:400]}')

        context.run = fake_run  # type: ignore[method-assign]
        return context, runs

    def _clone_patches_owned(self, context: InstallContext) -> None:
        self.engine.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'clone', '-q', str(self.upstream), str(self.engine)],
                       check=True, capture_output=True)
        for name in ace_music.PATCHES:
            subprocess.run(['git', '-C', str(self.engine), 'apply', '--whitespace=nowarn',
                            str(ace_music.patches_dir() / name)], check=True, capture_output=True)
        from app.module_install import _record_owned
        _record_owned(context, 'ace_music', self.engine, self.commit)

    def _boundaries(self) -> list[Any]:
        return [
            patch.object(ace_music, 'SOURCE_COMMIT', self.commit),
            patch.object(ace_music, 'prerequisite_gaps', return_value=[]),
            patch.object(ace_music, '_cargo_path', return_value='/usr/bin/cargo'),
        ]

    def test_fresh_managed_directory_clones_and_records_ownership(self) -> None:
        context, runs = self._recording_context()
        with self._boundaries()[0], self._boundaries()[1], self._boundaries()[2]:
            with self.assertRaises(_StopBuild):
                asyncio.run(ace_music.setup(context, False))
        self.assertTrue(self.engine.is_dir())
        head = subprocess.run(['git', '-C', str(self.engine), 'rev-parse', 'HEAD'],
                              check=True, capture_output=True).stdout.decode().strip()
        self.assertEqual(head, self.commit)
        self.assertIn('OPENFABRIC_ACEMUSIC_NO_AUTOSTART',
                      (self.engine / 'src' / 'crates' / 'acemusic' / 'src' / 'service.rs').read_text())
        self.assertIn('_write_ownership_receipt', (self.engine / 'acemusic' / 'engine.py').read_text())
        self.assertTrue((self.root / '.setup' / 'owned' / 'ace_music.json').is_file(),
                        'ownership must be recorded immediately after the fresh clone')
        applied = [argv for argv in runs if 'apply' in argv]
        self.assertEqual(len(applied), 2, 'both mandatory patches must be applied to the fresh checkout')
        self.assertTrue(any(argv and Path(argv[0]).name == 'uv' for argv in runs),
                        'a fresh install must reach the environment build phase')

    def test_existing_valid_installation_is_preserved(self) -> None:
        context, runs = self._recording_context()
        self._clone_patches_owned(context)
        with self._boundaries()[0], self._boundaries()[1], self._boundaries()[2]:
            with self.assertRaises(_StopBuild):
                asyncio.run(ace_music.setup(context, False))
        self.assertFalse(any('fetch' in argv for argv in runs), 'an owned checkout is never re-cloned')
        self.assertFalse(any('apply' in argv for argv in runs), 'applied patches are not re-applied')

    def test_interrupted_installation_resumes(self) -> None:
        context, _ = self._recording_context()
        with self._boundaries()[0], self._boundaries()[1], self._boundaries()[2]:
            with self.assertRaises(_StopBuild):
                asyncio.run(ace_music.setup(context, False))
        context2, runs2 = self._recording_context()
        with self._boundaries()[0], self._boundaries()[1], self._boundaries()[2]:
            with self.assertRaises(_StopBuild):
                asyncio.run(ace_music.setup(context2, False))
        self.assertTrue(self.engine.is_dir())
        self.assertFalse(any('fetch' in argv for argv in runs2), 'resume must not re-clone')
        self.assertFalse(any('apply' in argv for argv in runs2), 'resume must not re-apply patches')

    def test_external_checkout_unchanged(self) -> None:
        import dataclasses
        external = self.root / 'external-checkout'
        external.mkdir()
        (external / 'keep.txt').write_text('do not touch')
        env = dataclasses.replace(self.env, paths={**self.env.paths, 'ace_music': external})
        context = _context(env)
        with patch.object(ace_music, 'prerequisite_gaps', return_value=[]):
            outcome = asyncio.run(ace_music.setup(context, True))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('preserved', outcome.detail)
        self.assertEqual((external / 'keep.txt').read_text(), 'do not touch')
        self.assertFalse((self.root / '.setup' / 'owned' / 'ace_music.json').exists())

    def test_symlinked_installation_rejected(self) -> None:
        import dataclasses
        real = self.root / 'real-engine'
        real.mkdir()
        (real / 'keep.txt').write_text('keep')
        link = self.root / 'link-engine'
        link.symlink_to(real, target_is_directory=True)
        env = dataclasses.replace(self.env, paths={**self.env.paths, 'ace_music': link})
        context = _context(env)
        with patch.object(ace_music, 'prerequisite_gaps', return_value=[]):
            with self.assertRaises(ModuleSetupError) as ctx:
                asyncio.run(ace_music.setup(context, False))
        self.assertEqual(str(ctx.exception), 'unsafe_install_path')
        self.assertEqual((real / 'keep.txt').read_text(), 'keep')

    def test_wrong_source_commit_prevents_build(self) -> None:
        context, runs = self._recording_context()
        self._clone_patches_owned(context)
        (self.engine / 'README-extra.md').write_text('drift')
        subprocess.run(['git', '-C', str(self.engine), 'add', '.'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.engine), '-c', 'user.email=t@t', '-c', 'user.name=t',
                        'commit', '-qm', 'drift'], check=True, capture_output=True)
        with self._boundaries()[0], self._boundaries()[1], self._boundaries()[2]:
            outcome = asyncio.run(ace_music.setup(context, False))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('pinned commit', outcome.detail)
        self.assertFalse(any('build' in argv for argv in runs))

    def test_unexpected_modification_prevents_build(self) -> None:
        context, runs = self._recording_context()
        self._clone_patches_owned(context)
        (self.engine / 'src' / 'extra.rs').write_text('// unexpected\n')
        with self._boundaries()[0], self._boundaries()[1], self._boundaries()[2]:
            outcome = asyncio.run(ace_music.setup(context, False))
        self.assertEqual(outcome.state, 'manual')
        self.assertIn('unexpected source modifications', outcome.detail)
        self.assertFalse(any('build' in argv for argv in runs))


class NoAutostartVerificationTest(unittest.TestCase):
    """F02: the compiled no-autostart guard must be proven, not assumed.

    The actual verification function runs against fake executables through
    the real owned-process boundary; the function itself is never mocked.
    """

    GUARD_MESSAGE = ('ACE Music service is not running and background autostart '
                     'is disabled (OPENFABRIC_ACEMUSIC_NO_AUTOSTART=1)')

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.env = _env(self.root)
        self.engine = self.env.paths['ace_music']
        self.engine.mkdir(parents=True)
        self.binary = self.engine / 'target' / 'release' / 'acemusic'
        self.binary.parent.mkdir(parents=True)
        self.context = _context(self.env)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_fake(self, script_body: str) -> None:
        self.binary.write_text(f'#!{sys.executable}\n' + script_body)
        self.binary.chmod(0o755)

    def _run(self, body: str, timeout: float | None = None) -> list[str]:
        self._write_fake(body)
        if timeout is not None:
            with patch.object(ace_music, 'NO_AUTOSTART_PROBE_TIMEOUT_SECONDS', timeout):
                return asyncio.run(ace_music.verify_no_autostart(self.context, self.engine))
        return asyncio.run(ace_music.verify_no_autostart(self.context, self.engine))

    def test_patched_fake_passes_verification(self) -> None:
        problems = self._run(
            'import sys\n'
            f'sys.stderr.write({self.GUARD_MESSAGE!r})\n'
            'sys.exit(1)\n')
        self.assertEqual(problems, [])

    def test_unpatched_fake_that_succeeds_fails_verification(self) -> None:
        problems = self._run('import sys\nsys.exit(0)\n')
        self.assertIn('run_succeeded_without_service', problems)

    def test_missing_lyrics_file_error_is_not_safety_proof(self) -> None:
        problems = self._run(
            'import sys\nsys.stderr.write("error: lyrics file not found\\n")\nsys.exit(2)\n')
        self.assertIn('unexpected_failure', problems)

    def test_unrelated_cli_error_is_not_safety_proof(self) -> None:
        problems = self._run(
            'import sys\nsys.stderr.write("error: unexpected argument --bogus\\n")\nsys.exit(2)\n')
        self.assertIn('unexpected_failure', problems)

    def test_environment_is_isolated_and_host_is_valid_url(self) -> None:
        dump = self.root / 'envdump.txt'
        problems = self._run(
            'import os, sys, pathlib\n'
            f'pathlib.Path({str(dump)!r}).write_text(os.environ.get("ACEMUSIC_HOST", "") + "\\n"'
            '+ os.environ.get("OPENFABRIC_ACEMUSIC_NO_AUTOSTART", "") + "\\n"'
            '+ os.environ.get("HF_HUB_OFFLINE", "") + "\\n"'
            '+ os.environ.get("XDG_CONFIG_HOME", "") + "\\n")\n'
            f'sys.stderr.write({self.GUARD_MESSAGE!r})\n'
            'sys.exit(1)\n')
        self.assertEqual(problems, [])
        lines = dump.read_text().splitlines()
        self.assertRegex(lines[0], r'^http://127\.0\.0\.1:\d+$')
        self.assertEqual(lines[1], '1')
        self.assertEqual(lines[2], '1')
        self.assertIn(str(self.root / '.setup' / 'staging'), lines[3])

    def test_unexpected_listener_creation_fails_verification(self) -> None:
        # The fake spawns a detached child that keeps a listener bound to the
        # announced address after the probe process exits, proving the check
        # does not rely on the probe process staying alive.
        try:
            problems = self._run(
                'import os, socket, sys, time\n'
                'from urllib.parse import urlsplit\n'
                'host = os.environ.get("ACEMUSIC_HOST", "http://127.0.0.1:1")\n'
                'port = urlsplit(host).port or 1\n'
                'pid = os.fork()\n'
                'if pid == 0:\n'
                '    # Detach from the probe process group and pipes so the\n'
                '    # listener survives exactly like a misbehaving daemon would.\n'
                '    os.setsid()\n'
                '    for fd in (0, 1, 2):\n'
                '        os.close(fd)\n'
                '    s = socket.socket()\n'
                '    s.bind(("127.0.0.1", port))\n'
                '    s.listen(1)\n'
                '    time.sleep(10)\n'
                '    os._exit(0)\n'
                f'pathlib_pid = __import__("pathlib").Path(os.environ["XDG_CACHE_HOME"]).parent / "listener.pid"\n'
                f'pathlib_pid.write_text(str(pid))\n'
                f'sys.stderr.write({self.GUARD_MESSAGE!r})\n'
                'sys.exit(1)\n')
            self.assertIn('listener_created', problems)
        finally:
            found = list(self.root.rglob('listener.pid'))
            if found:
                try:
                    os.kill(int(found[0].read_text()), 9)
                except (OSError, ValueError):
                    pass

    def test_unexpected_download_fails_verification(self) -> None:
        problems = self._run(
            'import os, pathlib, sys\n'
            'cache = pathlib.Path(os.environ["XDG_CACHE_HOME"]) / "hub"\n'
            'cache.mkdir(parents=True)\n'
            '(cache / "model.bin").write_bytes(b"x" * 16)\n'
            f'sys.stderr.write({self.GUARD_MESSAGE!r})\n'
            'sys.exit(1)\n')
        self.assertIn('unexpected_download', problems)

    def test_probe_timeout_terminates_owned_processes(self) -> None:
        pid_file = self.root / 'probe.pid'
        problems = self._run(
            'import os, pathlib, sys, time\n'
            f'pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n'
            'time.sleep(30)\n',
            timeout=1.0)
        self.assertEqual(problems, ['bounded_run_failed'])
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                os.kill(int(pid_file.read_text()), 0)
            except (OSError, ValueError):
                break  # process is gone; owned probe was terminated
            time.sleep(0.1)
        else:
            self.fail('probe process survived the timeout')
