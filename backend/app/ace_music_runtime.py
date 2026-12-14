"""Owned ACE Music V1 Flash runtime: environment, readiness, supervision, cleanup.

The Rust ``acemusic`` CLI starts a private foreground service per generation job.
This module constructs the command vectors, manages the process lifecycle,
verifies cleanup, and parses the typed JSON result.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, ValidationError

from .ace_music_contracts import (
    AceMusicError,
    AceMusicRequest,
    AceMusicRuntimeSettings,
    AceMusicServiceAnnouncement,
    AceMusicUpstreamResult,
    AceMusicUpstreamStatus,
)
from .contracts import Contract
from .module_catalog import ModuleEnvironment, configured_environment, engine_python, supported
from .video_process import WorkerIdentity

logger = logging.getLogger(__name__)

# Upstream pins recorded at implementation time.
ACE_MUSIC_SOURCE_COMMIT = 'bcd16f844619e1e64dbceabc0e8018a17cb61d8d'
ACE_MUSIC_MODEL_REVISION = '24af681c6be59f85cca8213a898de2e0b854ea04'
ACE_MUSIC_RELEASE_TAG = 'v0.1.1'

# Runtime profile constants.
RUNTIME_BACKEND = 'mlx'
RUNTIME_LM_BACKEND = 'mlx'
RUNTIME_BITS = '4'
RUNTIME_CONCURRENCY = 1
STARTUP_TIMEOUT_SECONDS = 600.0
GENERATION_DEADLINE_SECONDS = 7200.0
# Bounded cleanup fallback for verified worker termination and log drain.
CLEANUP_TIMEOUT_SECONDS = 600.0
# One consistent job deadline: bounded startup + generation + cleanup. Queue
# waits derive from this so a queue timeout can never race a job that is
# still legitimately starting or generating.
JOB_DEADLINE_SECONDS = STARTUP_TIMEOUT_SECONDS + GENERATION_DEADLINE_SECONDS + CLEANUP_TIMEOUT_SECONDS
GRACEFUL_SHUTDOWN_SECONDS = 60.0
JSON_MAX_BYTES = 256 * 1024
LOG_MAX_BYTES = 1024 * 1024
# The private port-0 announcement is tiny; anything larger is not it.
ANNOUNCEMENT_MAX_BYTES = 16 * 1024
ANNOUNCEMENT_PATH = Path('acemusic') / 'service.json'


@dataclass(frozen=True)
class AceMusicRuntimePaths:
    """Resolved absolute paths for one engine installation."""
    engine_root: Path
    binary: Path
    python: Path
    models_dir: Path
    target_release: Path = field(default_factory=lambda: Path('release'))

    @property
    def venv_python(self) -> Path:
        return self.engine_root / '.venv' / 'bin' / 'python'

    @property
    def cli_binary(self) -> Path:
        return self.engine_root / 'target' / 'release' / 'acemusic'


class AceMusicExecutorProof(Contract):
    """Ownership proof for the nested upstream model executor (T03.2).

    The Rust service spawns the Python model executor in its own Unix process
    group; this record binds that group to the job so recovery can prove the
    group exited instead of guessing from a possibly reused PID. The receipt
    the patched executor writes also names ``supervisor_pid``, the Rust
    service process that owns the executor's parent-watcher relationship.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    pid: int = Field(ge=1, strict=True)
    pgid: int = Field(ge=1, strict=True)
    supervisor_pid: int = Field(ge=1, strict=True)
    token: str = Field(pattern=r'^[0-9a-f]{32}$')


class AceMusicWorkerEnvelope(Contract):
    """Versioned per-job worker ownership record in ``ace_music_jobs.worker_json``.

    Each role keeps its own nullable :class:`WorkerIdentity` and its own fixed
    job-relative receipt file. A ``Process`` object is never serialized. Rows
    written by older code carry a bare :class:`WorkerIdentity`; recovery reads
    those as legacy data and proves roles through the receipt files.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    version: Literal[2] = 2
    service: WorkerIdentity | None = None
    client: WorkerIdentity | None = None
    control: WorkerIdentity | None = None
    executor: AceMusicExecutorProof | None = None


class AceMusicPublicationEvidence(Contract):
    """Durable publication intent and evidence in ``ace_music_jobs.publication_json``.

    Written only after the exact upstream output passed full validation and
    before the final file is published or the track is attached. Recovery
    reconciles publication from this record plus the durable checksum column;
    a random existing WAV is never proof of completed generation.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    version: Literal[1] = 1
    validated: bool = False
    engine_verified: bool = False
    published: bool = False
    attached_track_id: int | None = Field(default=None, ge=1, strict=True)
    song_id: str = Field(default='', pattern=r'^([0-9a-f]{32})?$')
    title: str = Field(default='', max_length=500)
    sha256: str = Field(default='', pattern=r'^([0-9a-f]{64})?$')
    duration_seconds: float | None = Field(default=None, gt=0, le=600.25)
    seed: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    source_commit: str = Field(default='', max_length=40)
    model_revision: str = Field(default='', max_length=40)
    runtime_backend: str = Field(default='', max_length=40)
    runtime_lm_backend: str = Field(default='', max_length=40)
    runtime_bits: int | None = Field(default=None, ge=1, le=64, strict=True)


@dataclass
class AceMusicJobScratch:
    """Private per-job working directory with isolated XDG paths."""
    root: Path
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    upstream_out_dir: Path
    lyrics_file: Path
    pending_wav: Path
    ownership_token: str

    @classmethod
    def create(cls, base: Path | None = None) -> AceMusicJobScratch:
        parent = base or Path(tempfile.gettempdir())
        token = secrets.token_hex(16)
        root = Path(tempfile.mkdtemp(prefix=f'ace-music-{token}-', dir=str(parent)))
        return cls._create_at(root, token)

    @classmethod
    def create_under(cls, root: Path) -> AceMusicJobScratch:
        """Create the private scratch at a deterministic backend-chosen path.

        The caller owns confinement of ``root``; subdirectories are created
        with owner-only permissions. Cleanup removes only this scratch tree,
        never the surrounding job directory that holds ownership receipts.
        """
        return cls._create_at(root, secrets.token_hex(16))

    @classmethod
    def _create_at(cls, root: Path, token: str) -> AceMusicJobScratch:
        scratch = cls(
            root=root,
            config_dir=root / 'config',
            data_dir=root / 'data',
            cache_dir=root / 'cache',
            upstream_out_dir=root / 'upstream-out',
            lyrics_file=root / 'lyrics.txt',
            pending_wav=root / 'output.wav',
            ownership_token=token,
        )
        for directory in (scratch.root, scratch.config_dir, scratch.data_dir,
                          scratch.cache_dir, scratch.upstream_out_dir):
            directory.mkdir(parents=True, exist_ok=True)
            # mkdir's mode is masked by umask; enforce owner-only explicitly.
            directory.chmod(0o700)
        return scratch

    def cleanup(self) -> None:
        """Remove private scratch directory. Never raises."""
        import shutil
        try:
            shutil.rmtree(self.root, ignore_errors=True)
        except Exception:
            logger.warning('ace_music_scratch_cleanup_failed', exc_info=True)


def resolve_paths(environment: ModuleEnvironment | None = None) -> AceMusicRuntimePaths | None:
    """Resolve engine paths if the module is installed and verified."""
    env = environment or configured_environment()
    if not supported('ace_music', env):
        return None
    engine_root = env.paths['ace_music']
    if not engine_root.is_dir():
        return None
    binary = engine_root / 'target' / 'release' / 'acemusic'
    python = engine_root / '.venv' / 'bin' / 'python'
    models_dir = engine_root / 'models'
    target_release = engine_root / 'target' / 'release'
    return AceMusicRuntimePaths(
        engine_root=engine_root,
        binary=binary,
        python=python,
        models_dir=models_dir,
        target_release=target_release,
    )


def engine_status(environment: ModuleEnvironment | None = None) -> tuple[bool, bool, str]:
    """Return (supported, installed, detail) for the engine status endpoint.

    Delegates to the authoritative typed readiness evaluation in bounded
    (non-strict) mode: status polling never rehashes large files.
    """
    from . import module_ace_music
    env = environment or configured_environment()
    readiness = module_ace_music.evaluate_readiness(env, strict=False)
    if not readiness.platform_supported:
        return False, False, 'This integration requires Apple Silicon macOS.'
    if not readiness.generation_permitted:
        detail = module_ace_music.READINESS_DETAILS.get(
            readiness.error_code,
            'The ACE Music engine is not ready to generate. Re-run setup in Settings → Setup & modules.')
        return True, readiness.receipt_verified, detail
    return True, True, 'Engine and weights ready. Audio quality requires an actual generation.'


def build_stop_command(paths: AceMusicRuntimePaths) -> list[str]:
    """Argv for the pinned ``acemusic service stop`` command.

    Upstream never autostarts an absent service for this command, and it waits
    (bounded internally at 45 s) for the engine shutdown path to finish. It is
    only ever sent with ``ACEMUSIC_HOST`` pinned to this job's private service.
    """
    return [str(paths.binary), 'service', 'stop', '--json', '--quiet']


def build_serve_command(
    paths: AceMusicRuntimePaths,
    scratch: AceMusicJobScratch,
) -> list[str]:
    """Construct the argv for the foreground service.

    ``--port 0`` lets the OS pick a free loopback port; the actual address is
    announced privately (``read_service_announcement``) instead of being
    guessed by binding and releasing a socket.
    """
    # Upstream service_options() defines no --concurrency; it belongs to `run` only.
    return [
        str(paths.binary), 'serve',
        '--port', '0',
        '--models', str(paths.models_dir),
        '--out', str(scratch.upstream_out_dir),
        '--backend', RUNTIME_BACKEND,
        '--lm-backend', RUNTIME_LM_BACKEND,
        '--bits', RUNTIME_BITS,
    ]


def build_run_command(
    paths: AceMusicRuntimePaths,
    scratch: AceMusicJobScratch,
    request: AceMusicRequest,
    resolved_seed: int,
    output: Path,
) -> list[str]:
    """Construct the argv for the generation client.

    Uses a final ``--`` before the prompt to prevent option injection.
    """
    command = [
        str(paths.binary), 'run',
        '--lyrics-file', str(scratch.lyrics_file),
        '--seed', str(resolved_seed),
        '--concurrency', str(RUNTIME_CONCURRENCY),
        '--format', 'wav',
        '-o', str(output),
        '--json', '--quiet',
    ]
    if request.duration_seconds is not None:
        command.extend(['--duration', str(request.duration_seconds)])
    # Final separator prevents the prompt from being interpreted as options.
    command.extend(['--', request.prompt])
    return command


def build_service_env(
    paths: AceMusicRuntimePaths,
    scratch: AceMusicJobScratch,
    job_id: str,
    executor_receipt: Path,
) -> dict[str, str]:
    """Construct the isolated environment for the service launch.

    ``job_id`` doubles as the executor ownership token: it is a 32-hex string
    already persisted with the job. ``executor_receipt`` is the confined
    job-relative path where the patched executor records its process-group
    identity before inference is admitted. The Rust service inherits this
    environment and passes it to the Python executor.

    ``ACEMUSIC_HOST`` is deliberately absent: the service picks its port with
    ``--port 0`` and announces it privately. Client/control commands receive
    the verified announced address through ``build_command_env``.
    """
    if re.fullmatch(r'[0-9a-f]{32}', job_id) is None:
        raise ValueError('invalid_job_token')
    env = os.environ.copy()
    # Clear inherited ACEMUSIC_* settings, then set reviewed values.
    for key in list(env.keys()):
        if key.startswith('ACEMUSIC_'):
            del env[key]
    # Clear hub credentials/endpoints and proxies.
    for key in ('HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HF_ENDPOINT',
                'HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
                'ALL_PROXY', 'all_proxy'):
        env.pop(key, None)
    # Clear unrelated Python overrides.
    for key in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
        env.pop(key, None)

    env.update({
        'ACEMUSIC_PYTHON': str(paths.venv_python),
        'ACEMUSIC_RUNTIME_DIR': str(scratch.root),
        # OpenFabric ownership proof for the nested model executor (T03.2).
        'ACEMUSIC_OWNERSHIP_RECEIPT': str(executor_receipt),
        'ACEMUSIC_OWNERSHIP_TOKEN': job_id,
        'OPENFABRIC_ACEMUSIC_NO_AUTOSTART': '1',
        'XDG_CONFIG_HOME': str(scratch.config_dir),
        'XDG_DATA_HOME': str(scratch.data_dir),
        'XDG_CACHE_HOME': str(scratch.cache_dir),
        'HF_HUB_OFFLINE': '1',
        'TRANSFORMERS_OFFLINE': '1',
        'NO_COLOR': '1',
        'TERM': 'dumb',
    })
    return env


def build_command_env(env: dict[str, str], host: str) -> dict[str, str]:
    """Derive a client/control environment pinned to a verified announced host.

    The address comes only from a validated announcement of the owned service;
    arbitrary discovered listeners are never adopted.
    """
    command_env = dict(env)
    command_env['ACEMUSIC_HOST'] = host
    return command_env


def parse_service_announcement(raw: bytes) -> AceMusicServiceAnnouncement:
    """Validate the private port-0 announcement boundary.

    The URL must be a bare loopback HTTP origin (no credentials, query,
    fragment, or extra path) whose port matches the announced ``port``.
    Anything else raises ``ace_music_start_failed``.
    """
    if len(raw) > ANNOUNCEMENT_MAX_BYTES:
        raise AceMusicError('ace_music_start_failed', 502)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AceMusicError('ace_music_start_failed', 502) from error
    try:
        announcement = AceMusicServiceAnnouncement.model_validate(data)
    except ValidationError as error:
        raise AceMusicError('ace_music_start_failed', 502) from error
    try:
        parts = urlsplit(announcement.url)
        port = parts.port
    except ValueError as error:
        raise AceMusicError('ace_music_start_failed', 502) from error
    if (parts.scheme != 'http' or parts.hostname != '127.0.0.1'
            or parts.username or parts.password
            or parts.query or parts.fragment
            or parts.path not in ('', '/') or port != announcement.port):
        raise AceMusicError('ace_music_start_failed', 502)
    return announcement


def read_service_announcement(config_dir: Path) -> AceMusicServiceAnnouncement | None:
    """Read the bounded private announcement file, if it exists.

    Returns ``None`` only when the file is absent (the service has not
    announced yet). A symlink, oversized file, irregular file, or malformed
    content fails closed.
    """
    path = config_dir / ANNOUNCEMENT_PATH
    if path.is_symlink():
        raise AceMusicError('ace_music_worker_unverified', 503)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise AceMusicError('ace_music_start_failed', 502) from error
    if not stat.S_ISREG(info.st_mode):
        raise AceMusicError('ace_music_worker_unverified', 503)
    if info.st_size > ANNOUNCEMENT_MAX_BYTES:
        raise AceMusicError('ace_music_start_failed', 502)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise AceMusicError('ace_music_start_failed', 502) from error
    return parse_service_announcement(raw)


def validated_runtime_settings() -> AceMusicRuntimeSettings:
    """The runtime settings OpenFabric requires a ready service to report."""
    return AceMusicRuntimeSettings(
        backend=RUNTIME_BACKEND,
        language_model=RUNTIME_LM_BACKEND,
        audio=RUNTIME_BACKEND,
        precision=int(RUNTIME_BITS),
    )


def classify_readiness(
    status: AceMusicUpstreamStatus,
    announced: AceMusicServiceAnnouncement,
) -> Literal['ready', 'warming']:
    """Classify a validated ``ps`` probe; fail closed on wrong ownership or backend.

    ``ace_music_worker_unverified`` means the answer came from something that
    is not the owned private service (host mismatch, busy with unexpected
    work). ``ace_music_runtime_unsupported`` means the service runs but with
    backend/precision settings OpenFabric does not accept.
    """
    if not status.running:
        # The not-running form carries only running+host. A mismatched host
        # is not our service; a matching host is the transient pre-listener
        # state (running:false -> warming -> ready). The owned supervisor's
        # liveness and the startup deadline bound that wait; this probe alone
        # never fails the startup.
        if status.host != announced.url:
            raise AceMusicError('ace_music_worker_unverified', 503)
        return 'warming'
    if status.host != announced.url:
        raise AceMusicError('ace_music_worker_unverified', 503)
    if status.generating:
        raise AceMusicError('ace_music_worker_unverified', 503)
    if status.readiness != 'ready':
        if status.readiness in ('warming', 'cold', 'loading', None):
            return 'warming'
        raise AceMusicError('ace_music_start_failed', 502)
    if (status.language_model != RUNTIME_LM_BACKEND or status.audio != RUNTIME_BACKEND
            or status.precision != int(RUNTIME_BITS)):
        raise AceMusicError('ace_music_runtime_unsupported', 502)
    return 'ready'


StartupStage = Literal['awaiting_announcement', 'warming', 'ready']


def startup_stage(
    *,
    service_exited: bool,
    deadline_passed: bool,
    announced: AceMusicServiceAnnouncement | None,
    classification: Literal['ready', 'warming'] | None = None,
) -> StartupStage:
    """Typed startup readiness state machine: awaiting -> warming -> ready.

    Announcement-before-listener: without a verified announcement the stage
    is ``'awaiting_announcement'`` and no probe result may advance it. The
    only failures are the owned service exiting, the startup deadline
    passing, and (inside :func:`classify_readiness`) failed readiness, a
    foreign answer, or an unsupported backend.
    """
    if deadline_passed:
        raise AceMusicError('ace_music_start_timeout', 502)
    if service_exited:
        raise AceMusicError('ace_music_start_failed', 502)
    if announced is None:
        return 'awaiting_announcement'
    if classification == 'ready':
        return 'ready'
    return 'warming'


def write_lyrics_file(scratch: AceMusicJobScratch, lyrics: str) -> None:
    """Write the lyrics file atomically. Always creates the file, even if empty."""
    temp_path = scratch.lyrics_file.with_suffix('.tmp')
    temp_path.write_text(lyrics, encoding='utf-8')
    temp_path.replace(scratch.lyrics_file)


def parse_executor_receipt(
    raw: bytes,
    expected_token: str,
    service_pid: int | None,
) -> AceMusicExecutorProof:
    """Validate a nested-executor ownership receipt against this job.

    The receipt must carry this job's token. When the verified Rust service
    pid is known it must also be the recorded supervisor; pass ``None`` only
    for the post-service cleanup fallback, where the job-bound token alone
    identifies the receipt as ours. Any mismatch means ownership cannot be
    proven.
    """
    try:
        proof = AceMusicExecutorProof.model_validate_json(raw)
    except (ValidationError, ValueError) as error:
        raise AceMusicError('ace_music_worker_unverified', 503) from error
    if proof.token != expected_token:
        raise AceMusicError('ace_music_worker_unverified', 503)
    if service_pid is not None and proof.supervisor_pid != service_pid:
        raise AceMusicError('ace_music_worker_unverified', 503)
    return proof


async def drain_bounded_log(stream: asyncio.StreamReader | None, path: Path, cap_bytes: int) -> None:
    """Continuously drain one pipe into a capped local diagnostic log.

    After the cap is reached the excess is discarded while the pipe keeps
    draining, so a chatty writer can never block an owned process. Technical
    logs stay on local disk and are never exposed through the API.
    """
    if stream is None:
        return
    written = 0
    handle = None
    try:
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            if written >= cap_bytes:
                continue  # discard the excess while still draining
            if handle is None:
                try:
                    handle = path.open('ab')
                except OSError:
                    logger.warning('ACE Music diagnostic log %s is not writable', path)
                    return
            try:
                handle.write(chunk[:cap_bytes - written])
            except OSError:
                logger.warning('ACE Music diagnostic log %s became unwritable', path)
                return
            written += len(chunk[:cap_bytes - written])
    finally:
        if handle is not None:
            handle.close()


def parse_upstream_result(raw: bytes, expected_output: Path, expected_seed: int) -> AceMusicUpstreamResult:
    """Parse and validate the JSON result from ``acemusic run --json``.

    The vendor-reported path is never trusted to choose what gets published:
    it must name the expected confined, regular, non-symlink job output, and
    the returned seed must equal the stored effective seed.
    """
    if len(raw) > JSON_MAX_BYTES:
        raise AceMusicError('ace_music_invalid_result', 502)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AceMusicError('ace_music_invalid_result', 502)
    try:
        result = AceMusicUpstreamResult.model_validate(data)
    except ValidationError as error:
        raise AceMusicError('ace_music_invalid_result', 502) from error
    # The expected job output must exist as a regular non-symlink file.
    if expected_output.is_symlink() or not expected_output.is_file():
        raise AceMusicError('ace_music_invalid_result', 502)
    # Verify the reported path resolves to the expected confined output.
    reported_path = Path(result.file)
    if reported_path.resolve() != expected_output.resolve():
        raise AceMusicError('ace_music_invalid_result', 502)
    # Verify the seed matches the stored effective seed.
    if result.seed != expected_seed:
        raise AceMusicError('ace_music_invalid_result', 502)
    return result


def parse_upstream_status(raw: bytes) -> AceMusicUpstreamStatus:
    """Parse the JSON status from ``acemusic ps --json --quiet``.

    Invalid or oversized responses raise ``ace_music_invalid_status`` so a
    broken probe is never confused with a legitimate not-running state.
    """
    if len(raw) > JSON_MAX_BYTES:
        raise AceMusicError('ace_music_invalid_status', 502)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AceMusicError('ace_music_invalid_status', 502) from error
    try:
        return AceMusicUpstreamStatus.model_validate(data)
    except ValidationError as error:
        raise AceMusicError('ace_music_invalid_status', 502) from error


def resolve_seed(request: AceMusicRequest) -> int:
    """Resolve the seed: use the request seed or generate one randomly."""
    if request.seed is not None:
        return request.seed
    return secrets.randbelow(2**31)