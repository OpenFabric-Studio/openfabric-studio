"""Managed installation, verification and model manifest handling for ACE Music.

Engine-specific helper for the shared managed installer (T07). It owns the
ACE Music source pin, the two mandatory local patches, the isolated uv/cargo
build, the versioned install receipt and the immutable model manifest. It
never builds a parallel module system: cloning, downloads, owned processes and
receipt bookkeeping reuse :mod:`module_install` and :class:`InstallContext`.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .module_catalog import ModuleEnvironment, is_managed, platform_key, supported
from .module_contracts import ModuleId
from .module_evidence import environment_fingerprint, environment_verified
from .module_install import (
    DownloadArtifact,
    SourcePin,
    _clone,
    _owned,
    _record_owned,
    _sha256,
    download_artifact,
)
from .module_jobs import InstallContext, InstallOutcome, ModuleSetupError
from .video_process import run_owned_command

REPOSITORY = 'ACE-Music/ACE-Music-V1-Flash'
MODEL_REVISION = '24af681c6be59f85cca8213a898de2e0b854ea04'
SOURCE_COMMIT = 'bcd16f844619e1e64dbceabc0e8018a17cb61d8d'
EXPECTED_CLI_VERSION = '0.1.1'
MIN_RUST = (1, 89)
MANIFEST_MAX_BYTES = 200_000
RECEIPT_NAME = '.openfabric-ace-music-install.json'
# The only runtime profile this integration accepts; receipts must record it.
RUNTIME_PROFILE = 'mlx-4bit'

# Mandatory local patches, checked in under external/patches/. Digests pin the
# exact reviewed content; the installer verifies them before every apply.
NO_AUTOSTART_PATCH = 'ace-music-no-autostart.patch'
NO_AUTOSTART_PATCH_SHA256 = '07fa3c240b1ad2b87f0c7c3296e55d7e595f9a98bccd8e679dd3a0ab633a1ace'
OWNERSHIP_PATCH = 'ace-music-ownership-receipt.patch'
OWNERSHIP_PATCH_SHA256 = '607e5db2c23d3cf88b31502b4c05d53815b4adcd1dd7add97832fa9decb81166'
PATCHES: dict[str, str] = {
    NO_AUTOSTART_PATCH: NO_AUTOSTART_PATCH_SHA256,
    OWNERSHIP_PATCH: OWNERSHIP_PATCH_SHA256,
}

# Pinned inference dependencies of the upstream ``mlx`` extra plus its base
# runtime dependencies (upstream pyproject.toml at the pinned commit). These
# are what the engine venv must actually provide; ``uv`` itself is an installer
# tool prerequisite, not an installed Python package.
REQUIRED_PACKAGES: tuple[str, ...] = (
    'numpy', 'scipy', 'pyyaml', 'soundfile', 'tinytag', 'loguru',
    'transformers', 'safetensors', 'py3langid',
    'mlx', 'mlx-lm', 'mlx-dspark',
)


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class AceMusicModelFile(Contract):
    path: str = Field(pattern=r'^[A-Za-z0-9._/-]+$')
    bytes: int = Field(ge=1, le=100_000_000_000, strict=True)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    storage: Literal['lfs', 'raw']


class AceMusicModelManifest(Contract):
    schema_version: Literal[1]
    repository: str
    revision: str = Field(pattern=r'^[0-9a-f]{40}$')
    profile: str
    generated_at: str = ''
    source: str = ''
    total_bytes: int = Field(ge=0, strict=True)
    files: tuple[AceMusicModelFile, ...] = Field(min_length=1, max_length=200)


class AceMusicVerifiedModel(Contract):
    bytes: int = Field(ge=1, strict=True)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    size: int = Field(ge=1, strict=True)
    mtime_ns: int = Field(ge=0, strict=True)


class AceMusicInstallReceipt(Contract):
    schema_version: Literal[1]
    source_commit: str = Field(pattern=r'^[0-9a-f]{40}$')
    patches: dict[str, str]
    binary_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    cargo_lock_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    uv_lock_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    environment_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    runtime_profile: str
    installed_at: str
    models: dict[str, AceMusicVerifiedModel] = Field(default_factory=dict)


class AceMusicIdentityEvidence(Contract):
    """Bounded verified-identity evidence produced by the strict pass.

    The expensive verifier captures what it actually proved — native binary
    digest/size/mtime, source pin, mandatory patches, dependency lock
    digests, the install receipt itself and every verified model file — so
    the bounded in-lock admission check can compare the *current* identity
    against real evidence instead of mere existence. Bounded by
    construction: at most 200 manifest files, tiny digests, no large blobs.
    """

    source_commit: str = Field(pattern=r'^[0-9a-f]{40}$')
    patches: tuple[str, ...] = Field(default=(), max_length=16)
    binary_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    binary_size: int = Field(ge=0, strict=True)
    binary_mtime_ns: int = Field(ge=0, strict=True)
    cargo_lock_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    uv_lock_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    receipt_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    models: dict[str, AceMusicVerifiedModel] = Field(default_factory=dict)


def patches_dir() -> Path:
    packaged = Path(__file__).resolve().parents[2] / 'external' / 'patches'
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / 'patches'


def manifest_path() -> Path:
    return Path(__file__).resolve().parent / 'ace_music_model_manifest.json'


def load_model_manifest() -> AceMusicModelManifest:
    path = manifest_path()
    if not path.is_file() or path.stat().st_size > MANIFEST_MAX_BYTES:
        raise ValueError('ace_music_model_manifest_unavailable')
    try:
        manifest = AceMusicModelManifest.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise ValueError('ace_music_model_manifest_invalid') from error
    if manifest.repository != REPOSITORY or manifest.revision != MODEL_REVISION:
        raise ValueError('ace_music_model_manifest_revision_mismatch')
    return manifest


def model_download_url(manifest: AceMusicModelManifest, relative: str) -> str:
    """Exact immutable revision URL; never a mutable main-branch URL."""
    return f'https://huggingface.co/{manifest.repository}/resolve/{manifest.revision}/{relative}'


def _write_object_atomic(path: Path, value: BaseModel) -> None:
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(value.model_dump_json(indent=1), encoding='utf-8')
    os.replace(temporary, path)


def receipt_path(engine_root: Path) -> Path:
    return engine_root / RECEIPT_NAME


def load_receipt(engine_root: Path) -> AceMusicInstallReceipt | None:
    path = receipt_path(engine_root)
    try:
        if not path.is_file() or path.stat().st_size > MANIFEST_MAX_BYTES:
            return None
        return AceMusicInstallReceipt.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return None


def write_receipt(engine_root: Path, receipt: AceMusicInstallReceipt) -> None:
    _write_object_atomic(receipt_path(engine_root), receipt)


def _cargo_path() -> str | None:
    return shutil.which('cargo')


def _cargo_version() -> str:
    cargo = _cargo_path()
    if cargo is None:
        return ''
    try:
        completed = subprocess.run([cargo, '--version'], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ''
    return completed.stdout.decode('utf-8', errors='replace').strip()


def _parse_rust_version(output: str) -> tuple[int, int, int] | None:
    match = re.search(r'(\d+)\.(\d+)\.(\d+)', output)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def prerequisite_gaps(environment: ModuleEnvironment) -> list[str]:
    """Report missing installer prerequisites without installing system tools."""
    gaps: list[str] = []
    if shutil.which('git') is None:
        gaps.append('git')
    if environment.uv is None:
        gaps.append('uv')
    version = _parse_rust_version(_cargo_version())
    if version is None or version < MIN_RUST:
        gaps.append('Rust/Cargo >= 1.89')
    return gaps


def verify_pinned_source(engine_root: Path) -> bool:
    """HEAD must equal the reviewed pin; no floating tag or branch."""
    try:
        head = subprocess.run(
            ['git', '-C', str(engine_root), 'rev-parse', 'HEAD'],
            capture_output=True, timeout=30, check=False,
        ).stdout.decode().strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return head == SOURCE_COMMIT


def patch_state(engine_root: Path, name: str) -> Literal['missing', 'unapplied', 'applied', 'mismatch']:
    """Classify one mandatory patch against the checked-out source."""
    patch = patches_dir() / name
    if not patch.is_file():
        return 'missing'
    if patch.stat().st_size > MANIFEST_MAX_BYTES:
        return 'mismatch'
    if _sha256(patch) != PATCHES[name]:
        return 'mismatch'
    already = subprocess.run(
        ['git', '-C', str(engine_root), 'apply', '--check', '--reverse', str(patch)],
        capture_output=True, timeout=30, check=False,
    ).returncode == 0
    if already:
        return 'applied'
    clean = subprocess.run(
        ['git', '-C', str(engine_root), 'apply', '--check', str(patch)],
        capture_output=True, timeout=30, check=False,
    ).returncode == 0
    return 'unapplied' if clean else 'mismatch'


def source_modifications(engine_root: Path) -> list[str]:
    """Files modified against the pinned checkout, excluding reviewed patches."""
    try:
        output = subprocess.run(
            ['git', '-C', str(engine_root), 'status', '--porcelain'],
            capture_output=True, timeout=30, check=False,
        ).stdout.decode()
    except (OSError, subprocess.SubprocessError):
        return ['<unreadable>']
    return [line.strip() for line in output.splitlines() if line.strip()]


def model_files(models_dir: Path) -> dict[str, AceMusicVerifiedModel]:
    """Current size/mtime identity of manifest files (cheap, no hashing).

    Symlinks and escapes never enter the cheap identity: a linked file's
    size/mtime says nothing about its content, so anything suspicious falls
    through to the strict rehash, which rejects it explicitly.
    """
    manifest = load_model_manifest()
    identity: dict[str, AceMusicVerifiedModel] = {}
    root = models_dir.resolve()
    for entry in manifest.files:
        path = models_dir / entry.path
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            stat = path.stat()
        except OSError:
            continue
        if not path.is_file() or stat.st_size != entry.bytes:
            continue
        identity[entry.path] = AceMusicVerifiedModel(
            bytes=entry.bytes, sha256=entry.sha256, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    return identity


def weights_identity_matches(receipt: AceMusicInstallReceipt | None, models_dir: Path) -> bool:
    """Cheap receipt-based identity check for fast status polls.

    A file whose size or mtime differs from the verified record is not
    trusted; callers must rehash it before execution.
    """
    if receipt is None:
        return False
    try:
        manifest = load_model_manifest()
    except ValueError:
        return False
    identity = model_files(models_dir)
    if len(identity) != len(manifest.files):
        return False
    for entry in manifest.files:
        verified = receipt.models.get(entry.path)
        current = identity.get(entry.path)
        if verified is None or current is None:
            return False
        # The receipt must agree with the reviewed manifest on byte count and
        # verified digest, and the file's current size/mtime must agree with
        # the receipt: an incorrect receipt digest is rejected even when the
        # sizes and timestamps happen to match.
        if (verified.bytes != entry.bytes or verified.sha256 != entry.sha256
                or verified.size != current.size or verified.mtime_ns != current.mtime_ns):
            return False
    return True


def verify_weights_strict(models_dir: Path) -> list[str]:
    """Full content verification against the pinned manifest.

    Returns the list of problems; empty means every manifest file is present,
    regular, sized and hash-verified. Symlinks and escapes are problems.
    """
    try:
        manifest = load_model_manifest()
    except ValueError:
        return ['manifest_unavailable']
    problems: list[str] = []
    root = models_dir.resolve()
    for entry in manifest.files:
        path = models_dir / entry.path
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                problems.append(f'{entry.path}:escape')
                continue
            stat = path.stat()
        except OSError:
            problems.append(f'{entry.path}:missing')
            continue
        if not path.is_file():
            problems.append(f'{entry.path}:missing')
            continue
        if stat.st_size != entry.bytes:
            problems.append(f'{entry.path}:size')
            continue
        if _sha256(path) != entry.sha256:
            problems.append(f'{entry.path}:hash')
    return problems


def weights_ready(environment: ModuleEnvironment) -> bool:
    """Shared readiness check used by status, inventory and admission.

    Fast path: receipt identity matches every manifest file. Any mismatch
    forces a strict content rehash of the whole profile before readiness is
    reported; a partially downloaded or unreviewed model is never ready.
    """
    engine_root = environment.paths['ace_music']
    models_dir = engine_root / 'models'
    receipt = load_receipt(engine_root)
    if weights_identity_matches(receipt, models_dir):
        return True
    return not verify_weights_strict(models_dir)


READINESS_ERROR_PLATFORM = 'ace_music_runtime_unsupported'
READINESS_ERROR_SOURCE = 'ace_music_source_unverified'
READINESS_ERROR_PATCHES = 'ace_music_patches_unverified'
READINESS_ERROR_RECEIPT = 'ace_music_engine_not_installed'
READINESS_ERROR_BINARY = 'ace_music_binary_unverified'
READINESS_ERROR_ENVIRONMENT = 'ace_music_environment_unverified'
READINESS_ERROR_MODELS = 'ace_music_models_unverified'

READINESS_DETAILS: dict[str, str] = {
    READINESS_ERROR_SOURCE:
        'The ACE Music source does not match the pinned commit. Re-run setup in Settings → Setup & modules.',
    READINESS_ERROR_PATCHES:
        'Mandatory ACE Music patches are missing or altered. Re-run setup.',
    READINESS_ERROR_RECEIPT:
        'Install and verify the engine in Settings → Setup & modules.',
    READINESS_ERROR_BINARY:
        'Native CLI not built or does not match the verified installation. Run setup to compile the Rust binary.',
    READINESS_ERROR_ENVIRONMENT:
        'The isolated ACE Music environment no longer matches its verification receipt. Re-run setup.',
    READINESS_ERROR_MODELS:
        'Engine installed. Model weights are missing or unverified; run setup with downloads.',
}


class AceMusicReadiness(BaseModel):
    """Typed generation-readiness evidence shared by every admission point."""

    model_config = ConfigDict(extra='forbid')

    platform_supported: bool
    source_verified: bool
    patches_verified: bool
    receipt_verified: bool
    environment_verified: bool
    binary_verified: bool
    models_verified: bool
    generation_permitted: bool
    error_code: str = ''


def _readiness_error(platform_ok: bool, source_ok: bool, patches_ok: bool,
                     receipt_ok: bool, environment_ok: bool, binary_ok: bool,
                     models_ok: bool) -> str:
    """Stable first-failure error code, shared by every readiness path."""
    if not platform_ok:
        return READINESS_ERROR_PLATFORM
    if not source_ok:
        return READINESS_ERROR_SOURCE
    if not patches_ok:
        return READINESS_ERROR_PATCHES
    if not receipt_ok:
        return READINESS_ERROR_RECEIPT
    if not binary_ok:
        return READINESS_ERROR_BINARY
    if not environment_ok:
        return READINESS_ERROR_ENVIRONMENT
    if not models_ok:
        return READINESS_ERROR_MODELS
    return ''


def _receipt_ok(receipt: AceMusicInstallReceipt | None) -> bool:
    """Receipt content must match the reviewed pin, patches and profile."""
    return (receipt is not None
            and receipt.source_commit == SOURCE_COMMIT
            and receipt.patches == dict(PATCHES)
            and receipt.runtime_profile == RUNTIME_PROFILE)


def evaluate_readiness_with_evidence(
        environment: ModuleEnvironment) -> tuple[AceMusicReadiness, AceMusicIdentityEvidence | None]:
    """Authoritative strict readiness plus the bounded evidence it proves.

    Expensive: rehashes the native binary, runs the git source/patch checks
    and rehashes model weights on identity mismatch. Call off the event loop
    and outside the admission lock, then pair the returned evidence with
    :func:`evaluate_readiness_identity` for the bounded in-lock recheck.
    Evidence is ``None`` whenever the strict pass did not fully verify.
    """
    engine_root = environment.paths['ace_music']
    platform_ok = supported('ace_music', environment)
    source_ok = platform_ok and verify_pinned_source(engine_root)
    patches_ok = source_ok and all(patch_state(engine_root, name) == 'applied' for name in PATCHES)
    receipt = load_receipt(engine_root)
    receipt_ok = _receipt_ok(receipt)
    environment_ok = receipt_ok and environment_verified(environment, 'ace_music')
    binary = engine_root / 'target' / 'release' / 'acemusic'
    binary_ok = False
    binary_digest = ''
    binary_size = 0
    binary_mtime_ns = 0
    if receipt is not None and receipt_ok and binary.is_file():
        try:
            stat = binary.stat()
            binary_digest = _sha256(binary)
            binary_ok = binary_digest == receipt.binary_sha256
            binary_size, binary_mtime_ns = stat.st_size, stat.st_mtime_ns
        except OSError:
            binary_ok = False
    models_ok = receipt_ok and weights_ready(environment)
    permitted = (platform_ok and source_ok and patches_ok and receipt_ok
                 and environment_ok and binary_ok and models_ok)
    error_code = _readiness_error(platform_ok, source_ok, patches_ok, receipt_ok,
                                  environment_ok, binary_ok, models_ok)
    evidence: AceMusicIdentityEvidence | None = None
    if permitted and receipt is not None and error_code == '':
        try:
            evidence = AceMusicIdentityEvidence(
                source_commit=SOURCE_COMMIT,
                patches=tuple(PATCHES),
                binary_sha256=binary_digest,
                binary_size=binary_size,
                binary_mtime_ns=binary_mtime_ns,
                cargo_lock_sha256=receipt.cargo_lock_sha256,
                uv_lock_sha256=receipt.uv_lock_sha256,
                receipt_sha256=_sha256(receipt_path(engine_root)),
                models=dict(receipt.models),
            )
        except OSError:
            evidence = None
    return AceMusicReadiness(
        platform_supported=platform_ok,
        source_verified=source_ok,
        patches_verified=patches_ok,
        receipt_verified=receipt_ok,
        environment_verified=environment_ok,
        binary_verified=binary_ok,
        models_verified=models_ok,
        generation_permitted=permitted,
        error_code=error_code,
    ), evidence


def evaluate_readiness(environment: ModuleEnvironment, *, strict: bool = True) -> AceMusicReadiness:
    """Authoritative typed readiness for submission, execution and reporting.

    ``strict=True`` (submission and the recheck immediately before launch)
    rehashes the native binary and may rehash weights on identity mismatch,
    so readiness can change between submission and execution. ``strict=False``
    (status polling, inventory, queue preview) uses bounded identity checks
    only and never rehashes large files. Missing or altered evidence blocks
    generation with a stable error code.
    """
    if not strict:
        return _evaluate_readiness_bounded(environment)
    return evaluate_readiness_with_evidence(environment)[0]


def _evaluate_readiness_bounded(environment: ModuleEnvironment) -> AceMusicReadiness:
    """Bounded non-strict readiness: status, inventory and queue preview.

    Never rehashes models: an identity mismatch reports the models as
    unverified and leaves the strict rehash to setup/admission.
    """
    engine_root = environment.paths['ace_music']
    platform_ok = supported('ace_music', environment)
    source_ok = platform_ok and verify_pinned_source(engine_root)
    patches_ok = source_ok and all(patch_state(engine_root, name) == 'applied' for name in PATCHES)
    receipt = load_receipt(engine_root)
    receipt_ok = _receipt_ok(receipt)
    environment_ok = receipt_ok and environment_verified(environment, 'ace_music')
    binary = engine_root / 'target' / 'release' / 'acemusic'
    binary_ok = receipt_ok and binary.is_file()
    models_ok = receipt_ok and weights_identity_matches(receipt, engine_root / 'models')
    permitted = (platform_ok and source_ok and patches_ok and receipt_ok
                 and environment_ok and binary_ok and models_ok)
    error_code = _readiness_error(platform_ok, source_ok, patches_ok, receipt_ok,
                                  environment_ok, binary_ok, models_ok)
    return AceMusicReadiness(
        platform_supported=platform_ok,
        source_verified=source_ok,
        patches_verified=patches_ok,
        receipt_verified=receipt_ok,
        environment_verified=environment_ok,
        binary_verified=binary_ok,
        models_verified=models_ok,
        generation_permitted=permitted,
        error_code=error_code,
    )


def _git_head_commit(engine_root: Path) -> str:
    """Bounded .git HEAD identity read; never spawns git.

    Returns the 40-hex commit HEAD points at, or '' when it cannot be
    proven from bounded files. Detached HEADs store the commit directly;
    a symbolic ref resolves through its tiny loose ref file. Packed refs,
    worktree pointers, symlinks and anything else unusual fail closed.
    """
    git_dir = engine_root / '.git'
    try:
        if git_dir.is_symlink():
            return ''
        head = (git_dir / 'HEAD').read_text(encoding='utf-8', errors='replace').strip()
        if head.startswith('ref:'):
            ref_path = git_dir / head[len('ref:'):].strip()
            if ref_path.is_symlink() or not ref_path.is_file() or ref_path.stat().st_size > 4096:
                return ''
            head = ref_path.read_text(encoding='utf-8', errors='replace').strip()
        return head if re.fullmatch(r'[0-9a-f]{40}', head) else ''
    except OSError:
        return ''


def _patch_identity_ok(name: str) -> bool:
    """Bounded patch evidence: the digest-pinned patch file must be intact.

    Application state was proven by the strict pass (``git apply --check``)
    before the admission lock was taken; inside the lock only the bounded
    file identity is rechecked, because the application check spawns git.
    """
    patch = patches_dir() / name
    try:
        if patch.is_symlink() or not patch.is_file():
            return False
        if patch.stat().st_size > MANIFEST_MAX_BYTES:
            return False
        return _sha256(patch) == PATCHES[name]
    except OSError:
        return False


def _digest_or_none(path: Path) -> str:
    """Bounded digest for tiny evidence files; '' when unreadable."""
    try:
        return _sha256(path)
    except OSError:
        return ''


def _models_match_evidence(models_dir: Path,
                           evidence_models: dict[str, AceMusicVerifiedModel]) -> bool:
    """Cheap stat identity of manifest files must match the verified evidence."""
    try:
        current = model_files(models_dir)
    except ValueError:
        return False
    if set(current) != set(evidence_models):
        return False
    return all(current[path].bytes == record.bytes
               and current[path].sha256 == record.sha256
               and current[path].size == record.size
               and current[path].mtime_ns == record.mtime_ns
               for path, record in evidence_models.items())


def evaluate_readiness_identity(environment: ModuleEnvironment,
                                evidence: AceMusicIdentityEvidence | None) -> AceMusicReadiness:
    """Bounded identity recheck for use inside the shared admission lock.

    Submission runs the expensive strict verification
    (:func:`evaluate_readiness_with_evidence`) outside the admission lock and
    off the event loop. Immediately before job registration, inside the lock,
    this function compares the *current* identity against the evidence the
    strict pass actually proved: HEAD commit, mandatory patch digests, the
    install receipt (digest and reviewed fields), the native binary's
    size/mtime, dependency lock digests and every verified model file. Only
    bounded operations run here — no subprocesses and no hashing beyond the
    tiny receipt/lock/patch evidence files. Changed or missing evidence
    rejects generation and requires explicit managed verification (setup);
    it never falls through to a full rehash inside the lock.
    """
    engine_root = environment.paths['ace_music']
    platform_ok = supported('ace_music', environment)
    if evidence is None:
        # Missing evidence is never guessed at: managed verification required.
        return AceMusicReadiness(
            platform_supported=platform_ok,
            source_verified=False,
            patches_verified=False,
            receipt_verified=False,
            environment_verified=False,
            binary_verified=False,
            models_verified=False,
            generation_permitted=False,
            error_code=(READINESS_ERROR_PLATFORM if not platform_ok
                        else READINESS_ERROR_RECEIPT),
        )
    source_ok = platform_ok and _git_head_commit(engine_root) == evidence.source_commit
    patches_ok = (source_ok and set(evidence.patches) == set(PATCHES)
                  and all(_patch_identity_ok(name) for name in PATCHES))
    receipt = load_receipt(engine_root)
    receipt_ok = (_receipt_ok(receipt)
                  and _digest_or_none(receipt_path(engine_root)) == evidence.receipt_sha256)
    binary = engine_root / 'target' / 'release' / 'acemusic'
    try:
        stat = binary.stat()
        binary_ok = (receipt_ok and stat.st_size > 0
                     and stat.st_size == evidence.binary_size
                     and stat.st_mtime_ns == evidence.binary_mtime_ns)
    except OSError:
        binary_ok = False
    locks_ok = (_digest_or_none(engine_root / 'Cargo.lock') == evidence.cargo_lock_sha256
                and _digest_or_none(engine_root / 'uv.lock') == evidence.uv_lock_sha256)
    environment_ok = receipt_ok and locks_ok and environment_verified(environment, 'ace_music')
    models_ok = receipt_ok and _models_match_evidence(engine_root / 'models', evidence.models)
    permitted = (platform_ok and source_ok and patches_ok and receipt_ok
                 and environment_ok and binary_ok and models_ok)
    error_code = _readiness_error(platform_ok, source_ok, patches_ok, receipt_ok,
                                  environment_ok, binary_ok, models_ok)
    return AceMusicReadiness(
        platform_supported=platform_ok,
        source_verified=source_ok,
        patches_verified=patches_ok,
        receipt_verified=receipt_ok,
        environment_verified=environment_ok,
        binary_verified=binary_ok,
        models_verified=models_ok,
        generation_permitted=permitted,
        error_code=error_code,
    )


async def setup(context: InstallContext, download_models: bool) -> InstallOutcome:
    """Managed ACE Music installation/verification entry point.

    Called from :func:`module_install.install` and ``verify`` for the managed
    engine root. A missing managed target is cloned from the pinned source
    and immediately recorded as owned so interrupted installs resume safely;
    an existing target must be an owned managed checkout at the pinned
    source. External, symlinked or unowned checkouts are preserved and
    reported as manual outcomes; this function never resets user changes and
    never uses ``git reset --hard``.
    """
    environment = context.environment
    identifier: ModuleId = 'ace_music'
    if platform_key(environment) != 'darwin-arm64':
        raise ModuleSetupError('unsupported_platform')
    gaps = prerequisite_gaps(environment)
    if gaps:
        return InstallOutcome('manual',
            'Managed ACE Music setup requires ' + ', '.join(gaps)
            + '. Install these tools through your system package manager and rerun setup; no source or weights were changed.')
    target = context.confined(environment.paths[identifier])
    if not is_managed(identifier, environment):
        return InstallOutcome('manual',
            'The configured ACE Music installation is external or symlinked. It is preserved unchanged; review it outside the managed installer.')
    if not target.exists():
        context.update_detail('Cloning the pinned ACE Music source.')
        pin = SourcePin(f'https://github.com/{REPOSITORY}.git', SOURCE_COMMIT, '3.12')
        await _clone(context, identifier, pin, target)
        # Record ownership immediately so an interrupted installation can be
        # resumed without ever replacing an unowned checkout.
        _record_owned(context, identifier, target, SOURCE_COMMIT)
    elif not _owned(context, identifier, target, SOURCE_COMMIT):
        return InstallOutcome('manual',
            'The existing ACE Music checkout is not an owned managed installation. It is preserved unchanged; review it before reinstalling.')
    if not verify_pinned_source(target):
        return InstallOutcome('manual',
            'The ACE Music source is not at the pinned commit. It is preserved; no build was attempted.')
    modifications = [line for line in source_modifications(target)
                     if 'service.rs' not in line and 'engine.py' not in line]
    if modifications:
        return InstallOutcome('manual',
            'The ACE Music checkout has unexpected source modifications. It is preserved; review them before building.')
    for name in (NO_AUTOSTART_PATCH, OWNERSHIP_PATCH):
        state = patch_state(target, name)
        if state in ('missing', 'mismatch'):
            return InstallOutcome('manual',
                f'The ACE Music checkout is missing mandatory patch {name} or its content changed. The checkout is preserved; review the patches before reinstalling.')
        if state == 'unapplied':
            await context.run(
                ['git', 'apply', '--whitespace=nowarn', str(patches_dir() / name)], cwd=target)
    for name in (NO_AUTOSTART_PATCH, OWNERSHIP_PATCH):
        if patch_state(target, name) != 'applied':
            return InstallOutcome('manual', f'Mandatory patch {name} could not be verified against the checkout.')
    uv = environment.uv
    assert uv is not None
    context.update_detail('Installing the locked Python 3.12 MLX environment.')
    await context.run([uv, 'sync', '--locked', '--extra', 'mlx', '--python', '3.12'], cwd=target, timeout=3600)
    context.update_detail('Building the native ACE Music CLI.')
    cargo = _cargo_path()
    assert cargo is not None
    await context.run([cargo, 'build', '--release', '--locked'], cwd=target, timeout=7200)
    binary = target / 'target' / 'release' / 'acemusic'
    if not binary.is_file():
        return InstallOutcome('manual',
            'The native CLI was not produced at target/release/acemusic. The checkout and build output are preserved.')
    autostart_problems = await verify_no_autostart(context, target)
    if autostart_problems:
        return InstallOutcome('manual',
            'The compiled no-autostart guard failed verification: ' + ', '.join(autostart_problems)
            + '. The build is preserved; review it before use.')
    context.update_detail('Verifying the installed CLI and environment.')
    version = await _run_output([str(binary), '--version'])
    if EXPECTED_CLI_VERSION not in version:
        return InstallOutcome('manual',
            f'The verified CLI reports an unexpected version ({version.strip()[:80]}); expected {EXPECTED_CLI_VERSION}.')
    await context.run([str(binary), 'serve', '--help'], timeout=60)
    await context.run([str(binary), 'run', '--help'], timeout=60)
    # The shared environment check validates the actual pinned MLX inference
    # dependencies (not the uv tool) and writes the standard verification
    # receipt the catalog uses for status.
    from .module_install import _check_environment
    await _check_environment(context, identifier, target)
    fingerprint = environment_fingerprint(environment, identifier)
    if fingerprint is None:
        raise ModuleSetupError('environment_unverified')
    receipt = AceMusicInstallReceipt(
        schema_version=1,
        source_commit=SOURCE_COMMIT,
        patches=dict(PATCHES),
        binary_sha256=_sha256(binary),
        cargo_lock_sha256=_sha256(target / 'Cargo.lock'),
        uv_lock_sha256=_sha256(target / 'uv.lock'),
        environment_fingerprint=fingerprint,
        runtime_profile=RUNTIME_PROFILE,
        installed_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        models={},
    )
    write_receipt(target, receipt)
    _record_owned(context, identifier, target, SOURCE_COMMIT)
    if download_models:
        return await _download_models(context, target, receipt)
    context.update_detail('ACE Music engine installed. Model weights were not downloaded.')
    return InstallOutcome('verified',
        'Pinned source, locked MLX environment and native CLI verified. Model weights were not downloaded.')


def _import_check() -> str:
    return 'import importlib.metadata as m; [m.version(name) for name in ' + repr(list(REQUIRED_PACKAGES)) + ']'


async def _run_output(argv: list[str]) -> str:
    completed = await run_owned_command(argv, timeout=60, max_bytes=8192)
    return completed.stdout.decode('utf-8', errors='replace')


NO_AUTOSTART_GUARD_SIGNATURE = 'autostart is disabled'
NO_AUTOSTART_PROBE_TIMEOUT_SECONDS = 60.0


async def verify_no_autostart(context: InstallContext, engine_root: Path) -> list[str]:
    """Test the compiled no-autostart guard without models.

    Runs the built CLI ``run`` against a deliberately absent loopback service
    with ``OPENFABRIC_ACEMUSIC_NO_AUTOSTART=1`` and a fresh isolated config.
    Requires the exact bounded no-autostart failure with no daemon, no
    listener, no model download and no output. Returns problems; empty means
    the compiled binary really includes the reviewed guard. A patch file in
    Git is not proof, and neither a malformed argument, a missing lyrics
    file, an invalid host nor an unrelated executable error counts as safety
    verification.
    """
    from . import ace_music_runtime
    from .ace_music_contracts import AceMusicRequest
    from .ace_music_runtime import (
        AceMusicJobScratch,
        AceMusicRuntimePaths,
        build_command_env,
        build_service_env,
        write_lyrics_file,
    )
    import socket
    from urllib.parse import urlsplit

    binary = engine_root / 'target' / 'release' / 'acemusic'
    if not binary.is_file():
        return ['binary_missing']
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    # The upstream CLI requires a full URL, not a bare host:port.
    host = f'http://127.0.0.1:{port}'
    workspace = context.confined(context.workspace / 'no-autostart')
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    scratch = AceMusicJobScratch.create_under(workspace / 'scratch')
    # The lyrics file is mandatory for the upstream run command even when empty.
    write_lyrics_file(scratch, '')
    output = workspace / 'should-not-exist.wav'
    # Duration is omitted: the probe must fail at service lookup, never reach
    # generation, and a model-led request avoids every duration bound.
    request = AceMusicRequest(engine='ace_music', prompt='no-autostart verification')
    paths = AceMusicRuntimePaths(
        engine_root=engine_root, binary=binary,
        python=engine_root / '.venv' / 'bin' / 'python',
        models_dir=engine_root / 'models',
        target_release=engine_root / 'target' / 'release',
    )
    command = ace_music_runtime.build_run_command(paths, scratch, request, 1, output)
    # Reuse the isolated runtime environment builder (clears inherited
    # ACEMUSIC_*/proxy/Python overrides, enables offline mode, the no-autostart
    # guard and isolated XDG directories), then pin the deliberately absent
    # loopback address through the verified-command environment helper.
    env = build_command_env(
        build_service_env(paths, scratch, '0' * 32, scratch.root / 'executor-receipt.json'),
        host)
    problems: list[str] = []
    try:
        try:
            completed = await run_owned_command(
                command, timeout=NO_AUTOSTART_PROBE_TIMEOUT_SECONDS, max_bytes=65536,
                env=env, stderr=subprocess.STDOUT)
            diagnostics = completed.stdout.decode('utf-8', errors='replace')
            if completed.returncode == 0:
                problems.append('run_succeeded_without_service')
            elif NO_AUTOSTART_GUARD_SIGNATURE not in diagnostics:
                problems.append('unexpected_failure')
        except (OSError, TimeoutError):
            problems.append('bounded_run_failed')
        if output.exists():
            problems.append('output_created')
        if (scratch.config_dir / 'acemusic' / 'service.json').exists():
            problems.append('service_announced')
        for cache in (scratch.data_dir, scratch.cache_dir):
            if cache.is_dir() and any(cache.rglob('*')):
                problems.append('unexpected_download')
                break
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.settimeout(1)
            try:
                listener.connect(('127.0.0.1', urlsplit(host).port or port))
                problems.append('listener_created')
            except OSError:
                pass
    finally:
        # run_owned_command terminated every owned probe process; remove the
        # bounded probe workspace so repeated verifications never accumulate.
        shutil.rmtree(workspace, ignore_errors=True)
    return problems


def _quarantine_path(destination: Path) -> Path:
    """A quarantine slot that never overwrites earlier quarantined evidence."""
    base = destination.with_name(destination.name + '.quarantine')
    if not base.exists():
        return base
    counter = 1
    while True:
        candidate = base.with_name(f'{base.name}.{counter}')
        if not candidate.exists():
            return candidate
        counter += 1


async def _download_models(context: InstallContext, target: Path, receipt: AceMusicInstallReceipt) -> InstallOutcome:
    manifest = load_model_manifest()
    models_dir = target / 'models'
    models_dir.mkdir(parents=True, exist_ok=True)
    verified: dict[str, AceMusicVerifiedModel] = dict(receipt.models)
    for entry in manifest.files:
        destination = models_dir / entry.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        existing = verified.get(entry.path)
        if (not destination.is_symlink() and destination.is_file()
                and existing is not None
                and existing.bytes == entry.bytes and existing.sha256 == entry.sha256
                and destination.stat().st_size == entry.bytes):
            # Preserve an existing weight file only when the receipt record
            # matches the reviewed manifest (bytes and verified digest) and
            # the file still carries that size. A receipt with an incorrect
            # digest never skips a download, however plausible its size.
            continue
        if destination.is_file() or destination.is_symlink():
            # Unverified or mismatched existing file: quarantine, never overwrite.
            os.replace(destination, _quarantine_path(destination))
        context.update_detail(f'Downloading verified model file {entry.path}.')
        artifact = DownloadArtifact(url=model_download_url(manifest, entry.path),
                                    sha256=entry.sha256, bytes=entry.bytes)
        # download_artifact is resumable, verifies the exact checksum and
        # publishes atomically; a partial file never carries the final name.
        await download_artifact(artifact, destination, context)
        stat = destination.stat()
        if stat.st_size != entry.bytes:
            raise ModuleSetupError('artifact_integrity')
        verified[entry.path] = AceMusicVerifiedModel(
            bytes=entry.bytes, sha256=entry.sha256, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
        # Persist verified progress after every downloaded+checked file, so
        # an interrupted download resumes without re-verifying completed work.
        receipt.models = dict(verified)
        write_receipt(target, receipt)
    # The final strict pass rehashes up to ~10.8 GB; keep it off the event
    # loop that drives install progress.
    problems = await asyncio.to_thread(verify_weights_strict, models_dir)
    if problems:
        raise ModuleSetupError('artifact_integrity')
    return InstallOutcome('verified',
        'ACE Music engine and all pinned model weights downloaded and hash-verified.')