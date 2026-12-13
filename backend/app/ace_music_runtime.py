"""Owned ACE Music V1 Flash runtime: environment, readiness, supervision, cleanup.

The Rust ``acemusic`` CLI starts a private foreground service per generation job.
This module constructs the command vectors, manages the process lifecycle,
verifies cleanup, and parses the typed JSON result.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .ace_music_contracts import (
    AceMusicError,
    AceMusicRequest,
    AceMusicUpstreamResult,
    AceMusicUpstreamStatus,
)
from .module_catalog import ModuleEnvironment, configured_environment, engine_python, supported
from .module_evidence import environment_verified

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
GRACEFUL_SHUTDOWN_SECONDS = 60.0
JSON_MAX_BYTES = 256 * 1024
LOG_MAX_BYTES = 1024 * 1024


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
        for directory in (scratch.config_dir, scratch.data_dir, scratch.cache_dir, scratch.upstream_out_dir):
            directory.mkdir(parents=True, exist_ok=True)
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
    """Return (supported, installed, detail) for the engine status endpoint."""
    env = environment or configured_environment()
    is_supported = supported('ace_music', env)
    if not is_supported:
        return False, False, 'This integration requires Apple Silicon macOS.'
    engine_root = env.paths['ace_music']
    installed = environment_verified(env, 'ace_music')
    if not installed:
        return True, False, 'Install and verify the engine in Settings → Setup & modules.'
    binary = engine_root / 'target' / 'release' / 'acemusic'
    if not binary.is_file():
        return True, False, 'Native CLI not built. Run setup to compile the Rust binary.'
    models_dir = engine_root / 'models'
    weights_ready = _weights_present(models_dir)
    if not weights_ready:
        return True, True, 'Engine installed. Model weights are missing; run setup with downloads.'
    return True, True, 'Engine and weights ready. Audio quality requires an actual generation.'


def _weights_present(models_dir: Path) -> bool:
    """Check that the required model directories exist with non-empty weight files."""
    required = [
        models_dir / 'lm-mlx-4bit' / 'model.safetensors',
        models_dir / 'dit' / 'weights.safetensors',
        models_dir / 'decoder' / 'weights.safetensors',
        models_dir / 'drafter' / 'model.safetensors',
    ]
    try:
        return all(p.is_file() and p.stat().st_size > 0 for p in required)
    except OSError:
        return False


def build_serve_command(
    paths: AceMusicRuntimePaths,
    port: int,
    scratch: AceMusicJobScratch,
) -> list[str]:
    """Construct the argv for the foreground service."""
    return [
        str(paths.binary), 'serve',
        '--port', str(port),
        '--models', str(paths.models_dir),
        '--out', str(scratch.upstream_out_dir),
        '--backend', RUNTIME_BACKEND,
        '--lm-backend', RUNTIME_LM_BACKEND,
        '--bits', RUNTIME_BITS,
        '--concurrency', str(RUNTIME_CONCURRENCY),
    ]


def build_run_command(
    paths: AceMusicRuntimePaths,
    scratch: AceMusicJobScratch,
    request: AceMusicRequest,
    resolved_seed: int,
    port: int,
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
    port: int,
) -> dict[str, str]:
    """Construct the isolated environment for the service/client processes."""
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
        'ACEMUSIC_HOST': f'http://127.0.0.1:{port}',
        'ACEMUSIC_RUNTIME_DIR': str(scratch.root),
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


def write_lyrics_file(scratch: AceMusicJobScratch, lyrics: str) -> None:
    """Write the lyrics file atomically. Always creates the file, even if empty."""
    temp_path = scratch.lyrics_file.with_suffix('.tmp')
    temp_path.write_text(lyrics, encoding='utf-8')
    temp_path.replace(scratch.lyrics_file)


def parse_upstream_result(raw: bytes, expected_output: Path, expected_seed: int) -> AceMusicUpstreamResult:
    """Parse and validate the JSON result from ``acemusic run --json``."""
    if len(raw) > JSON_MAX_BYTES:
        raise AceMusicError('ace_music_invalid_result', 502)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AceMusicError('ace_music_invalid_result', 502)
    try:
        result = AceMusicUpstreamResult.model_validate(data)
    except ValidationError:
        raise AceMusicError('ace_music_invalid_result', 502)
    # Verify the output path matches what we expected.
    reported_path = Path(result.file)
    if reported_path.resolve() != expected_output.resolve():
        raise AceMusicError('ace_music_invalid_result', 502)
    # Verify the seed matches.
    if result.seed != expected_seed:
        raise AceMusicError('ace_music_invalid_result', 502)
    return result


def parse_upstream_status(raw: bytes) -> AceMusicUpstreamStatus | None:
    """Parse the JSON status from ``acemusic ps --json --quiet``. Returns None on failure."""
    if len(raw) > JSON_MAX_BYTES:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    try:
        return AceMusicUpstreamStatus.model_validate(data)
    except ValidationError:
        return None


def resolve_seed(request: AceMusicRequest) -> int:
    """Resolve the seed: use the request seed or generate one randomly."""
    if request.seed is not None:
        return request.seed
    return secrets.randbelow(2**31)