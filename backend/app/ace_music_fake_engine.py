"""Fake ACE Music engine for lifecycle tests: no weights, no real service.

This module doubles as a test-support library and as a standalone fake
executable. When invoked as ``fake_engine.py serve|run|service stop|__executor``
it mimics the pinned upstream CLI's observable behavior for the pieces the
OpenFabric job lifecycle owns:

* ``serve`` binds a TCP port, spawns a nested executor in its own process
  group (mirroring upstream ``process_group(0)``), writes an ownership
  receipt when the OpenFabric ownership environment is present, and cleans up
  on SIGTERM.
* ``run`` writes a valid WAV and prints a golden-shaped result JSON, or
  exhibits a configurable failure mode (nonzero exit, oversized stdout, slow).
* ``service stop`` terminates the service owning the port named by
  ``ACEMUSIC_HOST`` and waits for its exit, never autostarting anything.
* ``__executor`` is the nested model-executor stand-in: it writes the
  ownership receipt, then SIGTERMs its own group when its supervisor dies,
  mirroring the patched upstream engine.py watchdog.

Behavior is selected by environment variables: ``FAKE_SERVE_MODE``
(``ok``/``crash``) and ``FAKE_RUN_MODE`` (``ok``/``fail``/``huge``/``slow``).
``FAKE_STATE_DIR`` holds per-port service PID files used by ``service stop``.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path


def _write_wav(path: Path, seconds: float = 1.0, rate: int = 48000) -> None:
    frames = int(seconds * rate)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b'\x00' * frames * 4)


def _announce(config_home: str, port: int, pid: int | None = None) -> None:
    """Atomically write the private port-0 announcement like upstream serve."""
    directory = Path(config_home) / 'acemusic'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'service.json'
    record = {
        'url': f'http://127.0.0.1:{port}',
        'port': port,
        'pid': os.getpid() if pid is None else pid,
    }
    temporary = path.with_name(path.name + f'.tmp.{os.getpid()}')
    temporary.write_text(json.dumps(record))
    os.replace(temporary, path)


def _reject_unknown(argv: list[str], allowed: set[str]) -> str | None:
    """Return an error message for flags outside ``allowed`` (values included)."""
    for token in argv:
        if token.startswith('-'):
            name = token.split('=', 1)[0]
            if name not in allowed:
                return f'unrecognized option: {token}'
    return None


def _serve(argv: list[str]) -> int:
    # Upstream serve defines no --concurrency flag; reject it like the pinned CLI.
    error = _reject_unknown(argv, {'--port', '--models', '--out', '--backend', '--lm-backend', '--bits', '--json', '--quiet'})
    if error:
        print(error, file=sys.stderr)
        return 2
    port = int(argv[argv.index('--port') + 1])
    mode = os.environ.get('FAKE_SERVE_MODE', 'ok')
    if mode == 'crash':
        return 1
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('127.0.0.1', port))
    server.listen(8)
    actual_port = int(server.getsockname()[1])
    state_dir = Path(os.environ.get('FAKE_STATE_DIR', '.'))
    pid_file = state_dir / f'service-{actual_port}.pid'
    pid_file.write_text(str(os.getpid()))
    config_home = os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))
    if mode == 'no_announce':
        pass  # listen without ever announcing: readiness must time out
    elif mode == 'bad_announce':
        (Path(config_home) / 'acemusic').mkdir(parents=True, exist_ok=True)
        (Path(config_home) / 'acemusic' / 'service.json').write_text('not json{')
    elif mode == 'symlink_announce':
        directory = Path(config_home) / 'acemusic'
        directory.mkdir(parents=True, exist_ok=True)
        target = state_dir / 'outside-service.json'
        target.write_text(json.dumps({'url': 'http://127.0.0.1:1', 'port': 1, 'pid': os.getpid()}))
        (directory / 'service.json').symlink_to(target)
    else:
        _announce(config_home, actual_port,
                  pid=int(os.environ['FAKE_ANNOUNCE_PID']) if 'FAKE_ANNOUNCE_PID' in os.environ else None)
    if mode == 'exit_after_announce':
        # Announce, then die without cleanup: readiness must notice the owned
        # service is gone and never autostart a replacement.
        time.sleep(0.2)
        os._exit(0)

    # Nested executor in its own process group, as upstream engine.rs does.
    executor_env = dict(os.environ)
    executor_env['ACEMUSIC_SUPERVISOR_PID'] = str(os.getpid())
    if sys.platform == 'win32':
        raise RuntimeError('fake serve requires POSIX process groups')
    executor = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), '__executor'],
        env=executor_env,
        preexec_fn=os.setpgrp,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def on_term(signum: int, frame: object) -> None:
        if os.environ.get('FAKE_SERVE_MODE') == 'delayed_term':
            # Slow, messy shutdown: the owner must still verify the eventual
            # exit (and escalate) rather than trusting a signal acknowledgement.
            time.sleep(3)
        executor.kill()
        executor.wait()
        receipt = os.environ.get('ACEMUSIC_OWNERSHIP_RECEIPT')
        if receipt:
            Path(receipt).unlink(missing_ok=True)
        config_home = os.environ.get('XDG_CONFIG_HOME')
        if config_home:
            (Path(config_home) / 'acemusic' / 'service.json').unlink(missing_ok=True)
        pid_file.unlink(missing_ok=True)
        server.close()
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    while True:
        try:
            connection, _ = server.accept()
            connection.close()
        except OSError:
            break
    return 0


def _executor() -> int:
    """Nested model-executor stand-in with the upstream watchdog behavior."""
    receipt_text = os.environ.get('ACEMUSIC_OWNERSHIP_RECEIPT')
    token = os.environ.get('ACEMUSIC_OWNERSHIP_TOKEN')
    if receipt_text and token:
        receipt = Path(receipt_text)
        pgid = os.getpid()
        if sys.platform != 'win32':
            pgid = os.getpgid(0)
        record = {
            'pid': os.getpid(),
            'pgid': pgid,
            'supervisor_pid': int(os.environ.get('ACEMUSIC_SUPERVISOR_PID', os.getppid())),
            'token': token,
        }
        receipt.parent.mkdir(parents=True, exist_ok=True)
        temporary = receipt.with_name(receipt.name + f'.tmp.{os.getpid()}')
        temporary.write_text(json.dumps(record))
        os.replace(temporary, receipt)
    while True:
        time.sleep(0.1)
        try:
            os.kill(os.getppid(), 0)
        except OSError:
            # Supervisor died: mirror the patched engine watchdog and SIGTERM
            # our dedicated group. The receipt stays stale, exactly like
            # upstream when a signal kill skips the clean-exit path.
            if sys.platform != 'win32':
                os.killpg(os.getpgrp(), signal.SIGTERM)
            break
    return 0


def _run(argv: list[str]) -> int:
    mode = os.environ.get('FAKE_RUN_MODE', 'ok')
    if mode == 'fail':
        return 1
    if mode == 'huge':
        sys.stdout.write('z' * (16 * 1024 * 1024))
        sys.stdout.flush()
        return 0
    if mode == 'slow':
        time.sleep(300)
        return 0
    # The pinned run surface: lyrics file, seed, concurrency 1, format, output.
    error = _reject_unknown(argv, {'--lyrics-file', '--seed', '--concurrency', '--format',
                                    '-o', '--duration', '--json', '--quiet', '--'})
    if error:
        print(error, file=sys.stderr)
        return 2
    concurrency = argv[argv.index('--concurrency') + 1] if '--concurrency' in argv else '1'
    if concurrency != '1':
        print(f'invalid concurrency: {concurrency}', file=sys.stderr)
        return 2
    output = Path(argv[argv.index('-o') + 1])
    seed = int(argv[argv.index('--seed') + 1])
    lyrics_file = argv[argv.index('--lyrics-file') + 1] if '--lyrics-file' in argv else None
    if lyrics_file is not None and not Path(lyrics_file).is_file():
        print(f'lyrics file not found: {lyrics_file}', file=sys.stderr)
        return 2
    if mode == 'malformed':
        print('this is not json{')
        return 0
    reported_seed = seed + 1 if mode == 'wrong_seed' else seed
    _write_wav(output)
    result = {
        'id': 'a' * 32,
        'title': 'fake engine track',
        'seconds': 1.0,
        'file': str(output),
        'format': 'wav',
        'plan': {
            # Realistic multilingual plan metadata in the real upstream shape:
            # all six parse_cot_metadata fields, string timesignature.
            'caption': '清晨的第一缕阳光',
            'bpm': 120,
            'keyscale': 'C',
            'timesignature': '4/4',
            'duration': 1.0,
            'language': 'zh',
        },
        'seed': reported_seed,
        'score_file': None,
        'score_format': None,
    }
    print(json.dumps(result))
    return 0


def _service_stop(argv: list[str]) -> int:
    """Stop only the verified private service named by ACEMUSIC_HOST.

    ``FAKE_STOP_MODE`` selects observable failure behavior: ``ok`` (default),
    ``bounded_failure`` (reports failure without stopping, nonzero exit, like
    an upstream shutdown that times out), ``delayed_exit`` (the service takes
    time to finish cleanup; the caller must still verify the exit).
    """
    mode = os.environ.get('FAKE_STOP_MODE', 'ok')
    host = os.environ.get('ACEMUSIC_HOST', '')
    port = host.rsplit(':', 1)[-1]
    state_dir = Path(os.environ.get('FAKE_STATE_DIR', '.'))
    pid_file = state_dir / f'service-{port}.pid'
    if mode == 'bounded_failure':
        print(json.dumps({'running': True, 'host': host}))
        return 1
    if pid_file.exists():
        pid = int(pid_file.read_text())
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + (10.0 if mode == 'delayed_exit' else 10.0)
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
    print(json.dumps({'running': False, 'host': host}))
    return 0


def _pid_file_alive(pid_file: Path) -> bool:
    try:
        pid = int(pid_file.read_text())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _ps(argv: list[str]) -> int:
    """Answer ``acemusic ps --json --quiet`` from configurable fake states."""
    host = os.environ.get('ACEMUSIC_HOST', '')
    mode = os.environ.get('FAKE_PS_MODE', 'ready')
    state_dir = Path(os.environ.get('FAKE_STATE_DIR', '.'))
    port = host.rsplit(':', 1)[-1]
    pid_file = state_dir / f'service-{port}.pid'
    if mode != 'not_running' and not (pid_file.exists() and _pid_file_alive(pid_file)):
        # The service behind this host died: report the not-running form.
        print(json.dumps({'running': False, 'host': host}))
        return 0
    if mode == 'not_running':
        print(json.dumps({'running': False, 'host': host}))
        return 0
    base: dict[str, object] = {'host': host}
    if mode == 'warming_then_ready':
        counter = state_dir / f'ps-count-{port}'
        seen = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(seen + 1))
        if seen == 0:
            print(json.dumps({'running': True, 'readiness': 'warming', **base,
                              'language_model': None, 'precision': None,
                              'audio': None, 'generating': None}))
        else:
            print(json.dumps({'running': True, 'readiness': 'ready', **base,
                              'language_model': 'mlx', 'precision': '4-bit',
                              'audio': 'mlx', 'device': 'cpu', 'generating': []}))
        return 0
    if mode == 'ready_then_warming':
        counter = state_dir / f'ps-count-{port}'
        seen = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(seen + 1))
        if seen == 0:
            # First probe confirms ready so startup completes...
            print(json.dumps({'running': True, 'readiness': 'ready', **base,
                              'language_model': 'mlx', 'precision': '4-bit',
                              'audio': 'mlx', 'device': 'cpu', 'generating': []}))
        else:
            # ...then the service regresses to warming before the client
            # launch: the final readiness probe must fail closed.
            print(json.dumps({'running': True, 'readiness': 'warming', **base,
                              'language_model': None, 'precision': None,
                              'audio': None, 'generating': None}))
        return 0
    if mode == 'failed':
        print(json.dumps({'running': True, 'readiness': 'failed', **base,
                          'language_model': None, 'precision': None, 'audio': None}))
        return 0
    ready_fields: dict[str, object] = {
        'running': True, 'readiness': 'ready', 'language_model': 'mlx',
        # The real MLX worker reports the string precision ("4-bit"); the
        # fake engine mirrors that form by default (legacy integer fixtures
        # remain accepted by the contract).
        'precision': '4-bit', 'audio': 'mlx', 'device': 'cpu', 'generating': [],
    }
    if mode == 'wrong_precision':
        ready_fields['precision'] = '8-bit'
    elif mode == 'wrong_backend':
        ready_fields['language_model'] = 'cpu'
    elif mode == 'generating':
        ready_fields['generating'] = [{'id': 'a' * 32, 'title': 'other work',
                                       'status': 'generating'}]
    elif mode == 'host_mismatch':
        base['host'] = 'http://127.0.0.1:1'
    print(json.dumps({'readiness': 'ready', **ready_fields, **base}))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 2
    command = argv[1]
    if command == 'serve':
        return _serve(argv[2:])
    if command == 'run':
        return _run(argv[2:])
    if command == 'ps':
        return _ps(argv[2:])
    if command == 'service' and len(argv) > 2 and argv[2] == 'stop':
        return _service_stop(argv[3:])
    if command == '__executor':
        return _executor()
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))