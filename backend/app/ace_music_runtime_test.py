"""Tests for the ACE Music runtime module."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ace_music_contracts import AceMusicError, AceMusicRequest
from app.ace_music_runtime import (
    ACE_MUSIC_SOURCE_COMMIT,
    RUNTIME_BACKEND,
    RUNTIME_BITS,
    RUNTIME_CONCURRENCY,
    RUNTIME_LM_BACKEND,
    AceMusicJobScratch,
    AceMusicRuntimePaths,
    build_run_command,
    build_serve_command,
    build_service_env,
    build_stop_command,
    parse_upstream_result,
    parse_upstream_status,
    resolve_seed,
    write_lyrics_file,
)


class AceMusicJobScratchTest(unittest.TestCase):
    def test_create_makes_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scratch = AceMusicJobScratch.create(base=Path(tmp))
            self.assertTrue(scratch.root.is_dir())
            self.assertTrue(scratch.config_dir.is_dir())
            self.assertTrue(scratch.data_dir.is_dir())
            self.assertTrue(scratch.cache_dir.is_dir())
            self.assertTrue(scratch.upstream_out_dir.is_dir())
            self.assertEqual(len(scratch.ownership_token), 32)

    def test_cleanup_removes_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scratch = AceMusicJobScratch.create(base=Path(tmp))
            root = scratch.root
            self.assertTrue(root.is_dir())
            scratch.cleanup()
            self.assertFalse(root.exists())

    def test_lyrics_file_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scratch = AceMusicJobScratch.create(base=Path(tmp))
            self.assertTrue(scratch.lyrics_file.name == 'lyrics.txt')
            self.assertTrue(scratch.pending_wav.name == 'output.wav')


class BuildServeCommandTest(unittest.TestCase):
    def test_constructs_correct_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            command = build_serve_command(paths, scratch)
            self.assertEqual(command[0], str(paths.binary))
            self.assertEqual(command[1], 'serve')
            self.assertIn('--port', command)
            # Port 0: the OS picks the private loopback port; the service
            # announces the actual address instead of a guessed fixed one.
            self.assertEqual(command[command.index('--port') + 1], '0')
            self.assertIn('--backend', command)
            self.assertIn(RUNTIME_BACKEND, command)
            self.assertIn('--lm-backend', command)
            self.assertIn(RUNTIME_LM_BACKEND, command)
            self.assertIn('--bits', command)
            self.assertIn(RUNTIME_BITS, command)
            # Upstream service_options() has no --concurrency; only `run` defines it.
            self.assertNotIn('--concurrency', command)
            scratch.cleanup()


class BuildRunCommandTest(unittest.TestCase):
    def test_constructs_correct_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            request = AceMusicRequest(engine='ace_music', prompt='A test song')
            command = build_run_command(paths, scratch, request, resolved_seed=42, output=scratch.pending_wav)
            self.assertEqual(command[0], str(paths.binary))
            self.assertEqual(command[1], 'run')
            self.assertIn('--lyrics-file', command)
            self.assertIn('--seed', command)
            self.assertIn('42', command)
            self.assertIn('--format', command)
            self.assertIn('wav', command)
            self.assertIn('--json', command)
            self.assertIn('--quiet', command)
            # Concurrency is a run-only flag and appears exactly once.
            self.assertEqual(command.count('--concurrency'), 1)
            self.assertEqual(command[command.index('--concurrency') + 1], str(RUNTIME_CONCURRENCY))
            # Final separator and prompt
            self.assertIn('--', command)
            self.assertEqual(command[-1], 'A test song')
            scratch.cleanup()

    def test_includes_duration_when_set(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            request = AceMusicRequest(engine='ace_music', prompt='Test', duration_seconds=120)
            command = build_run_command(paths, scratch, request, resolved_seed=1, output=scratch.pending_wav)
            self.assertIn('--duration', command)
            self.assertIn('120', command)
            scratch.cleanup()

    def test_omits_duration_when_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            request = AceMusicRequest(engine='ace_music', prompt='Test')
            command = build_run_command(paths, scratch, request, resolved_seed=1, output=scratch.pending_wav)
            self.assertNotIn('--duration', command)
            scratch.cleanup()

    def test_prompt_after_separator(self) -> None:
        """Prompt must come after -- to prevent option injection."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            request = AceMusicRequest(engine='ace_music', prompt='--seed 999')
            command = build_run_command(paths, scratch, request, resolved_seed=42, output=scratch.pending_wav)
            separator_index = command.index('--')
            # Everything after -- is the prompt, not options
            self.assertEqual(command[separator_index + 1], '--seed 999')
            # The real seed option comes before the separator
            seed_index = command.index('--seed')
            self.assertLess(seed_index, separator_index)
            scratch.cleanup()

    def test_prompt_with_flags_quotes_and_unicode_stays_one_argument(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            prompt = "--quiet \"quoted\" 'single' 清晨的光 $(whoami) `id`"
            request = AceMusicRequest(engine='ace_music', prompt=prompt)
            command = build_run_command(paths, scratch, request, resolved_seed=7, output=scratch.pending_wav)
            separator_index = command.index('--')
            self.assertEqual(command[separator_index + 1:], [prompt])
            scratch.cleanup()


class BuildServiceEnvTest(unittest.TestCase):
    def test_sets_required_variables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            env = build_service_env(paths, scratch, 'ab' + '0' * 30, root / 'executor-worker.json')
            # Service launch carries no host: --port 0 + private announcement.
            self.assertNotIn('ACEMUSIC_HOST', env)
            self.assertEqual(env['OPENFABRIC_ACEMUSIC_NO_AUTOSTART'], '1')
            self.assertEqual(env['HF_HUB_OFFLINE'], '1')
            self.assertEqual(env['TRANSFORMERS_OFFLINE'], '1')
            self.assertEqual(env['NO_COLOR'], '1')
            self.assertEqual(env['TERM'], 'dumb')
            self.assertEqual(env['XDG_CONFIG_HOME'], str(scratch.config_dir))
            self.assertEqual(env['XDG_DATA_HOME'], str(scratch.data_dir))
            self.assertEqual(env['XDG_CACHE_HOME'], str(scratch.cache_dir))
            scratch.cleanup()

    def test_clears_inherited_acemusic_vars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            with patch.dict(os.environ, {'ACEMUSIC_OLD_VAR': 'should_be_removed'}):
                env = build_service_env(paths, scratch, 'ab' + '0' * 30, root / 'executor-worker.json')
            self.assertNotIn('ACEMUSIC_OLD_VAR', env)
            scratch.cleanup()

    def test_clears_proxy_and_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            with patch.dict(os.environ, {'HF_TOKEN': 'secret', 'HTTP_PROXY': 'http://proxy'}):
                env = build_service_env(paths, scratch, 'ab' + '0' * 30, root / 'executor-worker.json')
            self.assertNotIn('HF_TOKEN', env)
            self.assertNotIn('HTTP_PROXY', env)
            scratch.cleanup()


class WriteLyricsFileTest(unittest.TestCase):
    def test_creates_file_with_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scratch = AceMusicJobScratch.create(base=Path(tmp))
            write_lyrics_file(scratch, 'Line one\nLine two')
            self.assertTrue(scratch.lyrics_file.is_file())
            self.assertEqual(scratch.lyrics_file.read_text(encoding='utf-8'), 'Line one\nLine two')
            scratch.cleanup()

    def test_creates_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scratch = AceMusicJobScratch.create(base=Path(tmp))
            write_lyrics_file(scratch, '')
            self.assertTrue(scratch.lyrics_file.is_file())
            self.assertEqual(scratch.lyrics_file.read_text(encoding='utf-8'), '')
            scratch.cleanup()


def _golden_result_bytes(output: Path, **overrides: object) -> bytes:
    """Upstream-shaped run result from Compatibility.test_run_modes.json at the pin."""
    data: dict[str, object] = {
        'id': 'c' * 32,
        'title': 'Morning light',
        'seconds': 30.0,
        'file': str(output),
        'format': 'wav',
        'plan': {'bpm': 96, 'keyscale': 'C major', 'timesignature': 4, 'duration': 30},
        'seed': 42,
        'score_file': str(output.with_suffix('.abc')),
        'score_format': 'abc',
    }
    data.update(overrides)
    return json.dumps(data).encode()


class ParseUpstreamResultTest(unittest.TestCase):
    def test_parses_upstream_style_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            result = parse_upstream_result(_golden_result_bytes(output), output, 42)
            self.assertEqual(result.title, 'Morning light')
            self.assertEqual(result.seed, 42)
            assert result.plan is not None
            self.assertEqual(result.plan.bpm, 96)
            self.assertEqual(result.score_format, 'abc')

    def test_rejects_wrong_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = _golden_result_bytes(output, seed=99)
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_plan_full_multilingual_metadata(self) -> None:
        # R02: real plans carry the full parse_cot_metadata field set with a
        # string timesignature (acemusic/lm/contract.py at the pin).
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = _golden_result_bytes(output, plan={
                'caption': '清晨的第一缕阳光', 'bpm': 96, 'keyscale': 'C major',
                'timesignature': '4/4', 'duration': 30.0, 'language': 'zh',
            })
            result = parse_upstream_result(raw, output, 42)
            assert result.plan is not None
            self.assertEqual(result.plan.caption, '清晨的第一缕阳光')
            self.assertEqual(result.plan.bpm, 96)
            self.assertEqual(result.plan.keyscale, 'C major')
            self.assertEqual(result.plan.timesignature, '4/4')
            self.assertEqual(result.plan.duration, 30.0)
            self.assertEqual(result.plan.language, 'zh')

    def test_plan_partial_and_empty_metadata(self) -> None:
        # Upstream omits fields with unavailable values; an empty plan object
        # is legitimate and never fails generation.
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            result = parse_upstream_result(
                _golden_result_bytes(output, plan={'bpm': 96}), output, 42)
            assert result.plan is not None
            self.assertEqual(result.plan.bpm, 96)
            self.assertIsNone(result.plan.caption)
            self.assertIsNone(result.plan.keyscale)
            self.assertIsNone(result.plan.timesignature)
            self.assertIsNone(result.plan.duration)
            self.assertIsNone(result.plan.language)
            empty = parse_upstream_result(_golden_result_bytes(output, plan={}), output, 42)
            assert empty.plan is not None
            for value in (empty.plan.caption, empty.plan.bpm, empty.plan.keyscale,
                          empty.plan.timesignature, empty.plan.duration, empty.plan.language):
                self.assertIsNone(value)

    def test_plan_legacy_integer_timesignature_accepted(self) -> None:
        # The legacy golden fixture carries the integer form; it normalizes
        # to the upstream string representation.
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            result = parse_upstream_result(_golden_result_bytes(output), output, 42)
            assert result.plan is not None
            self.assertEqual(result.plan.timesignature, '4')

    def test_plan_invalid_values_rejected(self) -> None:
        for bad in (
            {'bpm': 0}, {'bpm': 'fast'}, {'bpm': True},
            {'duration': -1}, {'duration': 601}, {'duration': float('inf')},
            {'caption': ''}, {'timesignature': True}, {'timesignature': 0},
            {'timesignature': 4.0}, {'mood': 'happy'},
        ):
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'output.wav'
                output.write_bytes(b'RIFF....WAVE')
                raw = _golden_result_bytes(output, plan={'bpm': 96, **bad})
                with self.assertRaises(AceMusicError) as ctx:
                    parse_upstream_result(raw, output, 42)
                self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_wrong_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            other = Path(tmp) / 'other.wav'
            other.write_bytes(b'RIFF....WAVE')
            raw = _golden_result_bytes(other)
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_relative_reported_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = _golden_result_bytes(output, file='output.wav')
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_missing_expected_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            raw = _golden_result_bytes(output)
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_symlinked_expected_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / 'real.wav'
            real.write_bytes(b'RIFF....WAVE')
            output = root / 'output.wav'
            output.symlink_to(real)
            raw = _golden_result_bytes(output)
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_nonfinite_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = _golden_result_bytes(output).replace(b'"seconds": 30.0', b'"seconds": Infinity')
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_seconds_above_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = _golden_result_bytes(output, seconds=600.5)
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_malformed_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            with self.assertRaises(AceMusicError):
                parse_upstream_result(b'not json', output, 42)

    def test_rejects_invalid_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            with self.assertRaises(AceMusicError):
                parse_upstream_result(b'{"title": "\xff\xfe"}', output, 42)

    def test_rejects_oversized_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            raw = b'x' * (256 * 1024 + 1)
            with self.assertRaises(AceMusicError):
                parse_upstream_result(raw, output, 42)


class ParseUpstreamStatusTest(unittest.TestCase):
    def test_parses_not_running_shape(self) -> None:
        raw = json.dumps({'running': False, 'host': 'http://127.0.0.1:12345'}).encode()
        status = parse_upstream_status(raw)
        self.assertFalse(status.running)
        self.assertIsNone(status.readiness)

    def test_parses_running_shape(self) -> None:
        raw = json.dumps({
            'running': True, 'host': 'http://127.0.0.1:12345', 'readiness': 'ready',
            'language_model': 'mlx', 'precision': 4, 'audio': 'mlx', 'device': 'gpu',
            'sheetsage2': False, 'busy': False,
            'generating': [{'id': 'a' * 32, 'title': 'Morning light', 'status': 'complete'}],
        }).encode()
        status = parse_upstream_status(raw)
        self.assertTrue(status.running)
        self.assertEqual(status.readiness, 'ready')
        self.assertEqual(status.precision, 4)
        self.assertEqual(status.language_model, 'mlx')
        self.assertEqual(status.audio, 'mlx')

    def test_string_precision_forms_normalize_to_integer(self) -> None:
        # R01: the real MLX worker reports "4-bit" (upstream engine.py echoes
        # the LM ready event's weight_precision); legacy fixtures carry ints.
        for raw_precision, expected in (('4-bit', 4), ('8-bit', 8), ('BF16', 16)):
            raw = json.dumps({'running': True, 'host': 'http://127.0.0.1:12345',
                              'readiness': 'ready', 'precision': raw_precision}).encode()
            self.assertEqual(parse_upstream_status(raw).precision, expected)

    def test_malformed_precision_rejected(self) -> None:
        for bad in ('banana', '4bit', '', '0-bit', '65-bit', '4- bit', True, 0, -4, 4.0):
            raw = json.dumps({'running': True, 'host': 'http://127.0.0.1:12345',
                              'precision': bad}).encode()
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_status(raw)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_status')

    def test_invalid_json_raises_distinguishable_error(self) -> None:
        with self.assertRaises(AceMusicError) as ctx:
            parse_upstream_status(b'not json')
        self.assertEqual(ctx.exception.code, 'ace_music_invalid_status')

    def test_oversized_raises(self) -> None:
        with self.assertRaises(AceMusicError) as ctx:
            parse_upstream_status(b'x' * (256 * 1024 + 1))
        self.assertEqual(ctx.exception.code, 'ace_music_invalid_status')

    def test_invalid_shape_raises(self) -> None:
        # Invented field names must not parse into a legitimate state.
        with self.assertRaises(AceMusicError):
            parse_upstream_status(json.dumps({'running': True, 'host': 'h', 'lm_backend': 'x'}).encode())


class ResolveSeedTest(unittest.TestCase):
    def test_uses_request_seed(self) -> None:
        request = AceMusicRequest(engine='ace_music', prompt='test', seed=42)
        self.assertEqual(resolve_seed(request), 42)

    def test_generates_seed_when_none(self) -> None:
        request = AceMusicRequest(engine='ace_music', prompt='test')
        seed = resolve_seed(request)
        self.assertGreaterEqual(seed, 0)
        self.assertLess(seed, 2**31)

    def test_generated_seeds_differ(self) -> None:
        request = AceMusicRequest(engine='ace_music', prompt='test')
        seeds = {resolve_seed(request) for _ in range(10)}
        self.assertGreater(len(seeds), 1)


class PinsTest(unittest.TestCase):
    def test_source_commit_recorded(self) -> None:
        self.assertEqual(len(ACE_MUSIC_SOURCE_COMMIT), 40)
        self.assertTrue(all(c in '0123456789abcdef' for c in ACE_MUSIC_SOURCE_COMMIT))


# ---------------------------------------------------------------------------
# T03: stop command, executor ownership receipt, bounded diagnostic drains
# ---------------------------------------------------------------------------

class BuildStopCommandTest(unittest.TestCase):
    def test_builds_pinned_service_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            self.assertEqual(
                build_stop_command(paths),
                [str(paths.binary), 'service', 'stop', '--json', '--quiet'],
            )


class ServiceEnvOwnershipTest(unittest.TestCase):
    def _paths(self, root: Path) -> AceMusicRuntimePaths:
        return AceMusicRuntimePaths(
            engine_root=root,
            binary=root / 'target' / 'release' / 'acemusic',
            python=root / '.venv' / 'bin' / 'python',
            models_dir=root / 'models',
        )

    def test_sets_executor_ownership_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            scratch = AceMusicJobScratch.create(base=root)
            receipt = root / 'executor-worker.json'
            env = build_service_env(paths, scratch, 'ab' + '0' * 30, receipt)
            self.assertEqual(env['ACEMUSIC_OWNERSHIP_RECEIPT'], str(receipt))
            self.assertEqual(env['ACEMUSIC_OWNERSHIP_TOKEN'], 'ab' + '0' * 30)
            scratch.cleanup()

    def test_rejects_invalid_job_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            scratch = AceMusicJobScratch.create(base=root)
            with self.assertRaises(ValueError):
                build_service_env(paths, scratch, 'not-a-token', root / 'r.json')
            scratch.cleanup()


class ParseExecutorReceiptTest(unittest.TestCase):
    def test_valid_receipt(self) -> None:
        from app.ace_music_runtime import parse_executor_receipt
        raw = json.dumps({'pid': 4242, 'pgid': 4242, 'supervisor_pid': 4141,
                          'token': 'ab' + '0' * 30}).encode()
        proof = parse_executor_receipt(raw, 'ab' + '0' * 30, 4141)
        self.assertEqual(proof.pid, 4242)
        self.assertEqual(proof.pgid, 4242)
        self.assertEqual(proof.supervisor_pid, 4141)

    def test_wrong_token_rejected(self) -> None:
        from app.ace_music_runtime import parse_executor_receipt
        raw = json.dumps({'pid': 1, 'pgid': 1, 'supervisor_pid': 2,
                          'token': 'cd' + '1' * 30}).encode()
        with self.assertRaises(AceMusicError) as ctx:
            parse_executor_receipt(raw, 'ab' + '0' * 30, 2)
        self.assertEqual(ctx.exception.code, 'ace_music_worker_unverified')

    def test_wrong_supervisor_rejected(self) -> None:
        from app.ace_music_runtime import parse_executor_receipt
        raw = json.dumps({'pid': 1, 'pgid': 1, 'supervisor_pid': 999,
                          'token': 'ab' + '0' * 30}).encode()
        with self.assertRaises(AceMusicError):
            parse_executor_receipt(raw, 'ab' + '0' * 30, 2)

    def test_malformed_receipt_rejected(self) -> None:
        from app.ace_music_runtime import parse_executor_receipt
        with self.assertRaises(AceMusicError):
            parse_executor_receipt(b'not json', 'ab' + '0' * 30, 1)


class DrainBoundedLogTest(unittest.TestCase):
    def test_writes_up_to_cap_then_keeps_draining(self) -> None:
        import asyncio

        from app.ace_music_runtime import drain_bounded_log

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'drain.log'

            async def go() -> None:
                reader = asyncio.StreamReader()
                reader.feed_data(b'x' * 100)
                reader.feed_data(b'y' * 100)
                reader.feed_eof()
                await drain_bounded_log(reader, path, 150)

            asyncio.run(go())
            self.assertEqual(path.read_bytes(), b'x' * 100 + b'y' * 50)

    def test_none_stream_is_noop(self) -> None:
        import asyncio

        from app.ace_music_runtime import drain_bounded_log
        asyncio.run(drain_bounded_log(None, Path('/tmp/never.log'), 10))


# ---------------------------------------------------------------------------
# T04: private announcement, readiness classification, command env
# ---------------------------------------------------------------------------

from app.ace_music_contracts import (  # noqa: E402
    AceMusicServiceAnnouncement,
    AceMusicUpstreamStatus,
)
from app.ace_music_runtime import (  # noqa: E402
    build_command_env,
    classify_readiness,
    parse_service_announcement,
    read_service_announcement,
    startup_stage,
    validated_runtime_settings,
)


class ParseAnnouncementTest(unittest.TestCase):
    def test_valid_announcement(self) -> None:
        raw = json.dumps({'url': 'http://127.0.0.1:51234', 'port': 51234, 'pid': 42}).encode()
        announcement = parse_service_announcement(raw)
        self.assertEqual(announcement.port, 51234)
        self.assertEqual(announcement.pid, 42)

    def _rejects(self, data: dict[str, object]) -> None:
        with self.assertRaises(AceMusicError):
            parse_service_announcement(json.dumps(data).encode())

    def test_rejects_bad_urls(self) -> None:
        self._rejects({'url': 'https://127.0.0.1:1', 'port': 1, 'pid': 1})
        self._rejects({'url': 'http://0.0.0.0:1', 'port': 1, 'pid': 1})
        self._rejects({'url': 'http://user:pw@127.0.0.1:1', 'port': 1, 'pid': 1})
        self._rejects({'url': 'http://127.0.0.1:1?x=1', 'port': 1, 'pid': 1})
        self._rejects({'url': 'http://127.0.0.1:1#f', 'port': 1, 'pid': 1})
        self._rejects({'url': 'http://127.0.0.1:1/extra', 'port': 1, 'pid': 1})

    def test_rejects_port_mismatch(self) -> None:
        self._rejects({'url': 'http://127.0.0.1:2', 'port': 3, 'pid': 1})

    def test_rejects_malformed_and_extra_fields(self) -> None:
        with self.assertRaises(AceMusicError):
            parse_service_announcement(b'{not json')
        self._rejects({'url': 'http://127.0.0.1:1', 'port': 1, 'pid': 1, 'extra': True})
        self._rejects({'url': 'http://127.0.0.1:1', 'port': 0, 'pid': 1})
        self._rejects({'url': 'http://127.0.0.1:1', 'port': 1, 'pid': 0})

    def test_rejects_oversized(self) -> None:
        raw = json.dumps({'url': 'http://127.0.0.1:1', 'port': 1,
                          'pid': 1, 'pad': 'x' * 20000}).encode()
        with self.assertRaises(AceMusicError):
            parse_service_announcement(raw)


class ReadAnnouncementTest(unittest.TestCase):
    def test_missing_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(read_service_announcement(Path(tmp)))

    def test_valid_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'acemusic'
            config.mkdir()
            (config / 'service.json').write_text(
                json.dumps({'url': 'http://127.0.0.1:9', 'port': 9, 'pid': 3}))
            announcement = read_service_announcement(Path(tmp))
            assert announcement is not None
            self.assertEqual(announcement.pid, 3)

    def test_symlink_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'acemusic'
            config.mkdir()
            outside = Path(tmp) / 'outside.json'
            outside.write_text(json.dumps({'url': 'http://127.0.0.1:9', 'port': 9, 'pid': 3}))
            (config / 'service.json').symlink_to(outside)
            with self.assertRaises(AceMusicError):
                read_service_announcement(Path(tmp))

    def test_malformed_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'acemusic'
            config.mkdir()
            (config / 'service.json').write_text('nope{')
            with self.assertRaises(AceMusicError):
                read_service_announcement(Path(tmp))


class ClassifyReadinessTest(unittest.TestCase):
    def _announced(self) -> AceMusicServiceAnnouncement:
        return AceMusicServiceAnnouncement(url='http://127.0.0.1:9', port=9, pid=3)

    def _status(self, **overrides: object) -> AceMusicUpstreamStatus:
        data: dict[str, object] = {
            'running': True, 'host': 'http://127.0.0.1:9', 'readiness': 'ready',
            'language_model': 'mlx', 'precision': 4, 'audio': 'mlx',
            'device': 'cpu', 'generating': [],
        }
        data.update(overrides)
        return AceMusicUpstreamStatus.model_validate(data)

    def test_ready(self) -> None:
        self.assertEqual(classify_readiness(self._status(), self._announced()), 'ready')

    def test_warming_states_wait(self) -> None:
        for readiness in ('warming', 'cold', 'loading', None):
            status = self._status(readiness=readiness, language_model=None,
                                  precision=None, audio=None, generating=None)
            self.assertEqual(classify_readiness(status, self._announced()), 'warming')

    def test_failed_state_fails(self) -> None:
        with self.assertRaises(AceMusicError):
            classify_readiness(self._status(readiness='failed'), self._announced())

    def test_not_running_is_transient_warming(self) -> None:
        # F06: the pre-listener form reports running:false; the owned
        # supervisor's liveness and the startup deadline bound the wait,
        # so this probe classifies as warming, never as a failure.
        status = AceMusicUpstreamStatus.model_validate(
            {'running': False, 'host': 'http://127.0.0.1:9'})
        self.assertEqual(classify_readiness(status, self._announced()), 'warming')

    def test_not_running_with_foreign_host_is_not_ours(self) -> None:
        status = AceMusicUpstreamStatus.model_validate(
            {'running': False, 'host': 'http://127.0.0.1:77'})
        with self.assertRaises(AceMusicError) as ctx:
            classify_readiness(status, self._announced())
        self.assertEqual(ctx.exception.code, 'ace_music_worker_unverified')

    def test_host_mismatch_is_not_ours(self) -> None:
        with self.assertRaises(AceMusicError) as ctx:
            classify_readiness(self._status(host='http://127.0.0.1:77'), self._announced())
        self.assertEqual(ctx.exception.code, 'ace_music_worker_unverified')

    def test_unexpected_generating_is_not_ours(self) -> None:
        with self.assertRaises(AceMusicError):
            classify_readiness(self._status(generating=[{'id': 'a' * 32, 'title': 'x',
                                                         'status': 'generating'}]),
                               self._announced())

    def test_wrong_backend_or_precision_fails(self) -> None:
        with self.assertRaises(AceMusicError) as ctx:
            classify_readiness(self._status(precision=8), self._announced())
        self.assertEqual(ctx.exception.code, 'ace_music_runtime_unsupported')
        with self.assertRaises(AceMusicError):
            classify_readiness(self._status(language_model='cpu'), self._announced())

    def test_real_string_precision_is_the_expected_runtime(self) -> None:
        # R01: "4-bit" normalizes to the required 4-bit profile and is accepted.
        self.assertEqual(classify_readiness(self._status(precision='4-bit'),
                                            self._announced()), 'ready')

    def test_string_incompatible_precision_rejected(self) -> None:
        for bad in ('8-bit', 'BF16'):
            with self.assertRaises(AceMusicError) as ctx:
                classify_readiness(self._status(precision=bad), self._announced())
            self.assertEqual(ctx.exception.code, 'ace_music_runtime_unsupported')

    def test_null_precision_allowed_warming_not_ready(self) -> None:
        # Null precision is legitimate only while the service legitimately warms.
        warming = self._status(readiness='warming', language_model=None,
                               precision=None, audio=None, generating=None)
        self.assertEqual(classify_readiness(warming, self._announced()), 'warming')
        with self.assertRaises(AceMusicError) as ctx:
            classify_readiness(self._status(precision=None), self._announced())
        self.assertEqual(ctx.exception.code, 'ace_music_runtime_unsupported')

    def test_validated_settings_match_profile(self) -> None:
        settings = validated_runtime_settings()
        self.assertEqual(settings.precision, 4)
        self.assertEqual(settings.language_model, 'mlx')
        self.assertEqual(settings.audio, 'mlx')


class BuildCommandEnvTest(unittest.TestCase):
    def test_pins_verified_host(self) -> None:
        env = build_command_env({'A': '1'}, 'http://127.0.0.1:9')
        self.assertEqual(env['ACEMUSIC_HOST'], 'http://127.0.0.1:9')
        self.assertEqual(env['A'], '1')

    def test_service_env_has_no_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AceMusicRuntimePaths(
                engine_root=root,
                binary=root / 'target' / 'release' / 'acemusic',
                python=root / '.venv' / 'bin' / 'python',
                models_dir=root / 'models',
            )
            scratch = AceMusicJobScratch.create(base=root)
            env = build_service_env(paths, scratch, 'ab' + '0' * 30, root / 'r.json')
            self.assertNotIn('ACEMUSIC_HOST', env)
            scratch.cleanup()


class StartupStageTest(unittest.TestCase):
    """F06 typed startup state machine: awaiting -> warming -> ready."""

    def _announced(self) -> AceMusicServiceAnnouncement:
        return AceMusicServiceAnnouncement(url='http://127.0.0.1:9', port=9, pid=3)

    def test_awaiting_without_announcement(self) -> None:
        self.assertEqual(
            startup_stage(service_exited=False, deadline_passed=False, announced=None),
            'awaiting_announcement')

    def test_announcement_gates_probe_results(self) -> None:
        # Announcement-before-listener: a ready classification cannot
        # advance the stage while no announcement is verified.
        self.assertEqual(
            startup_stage(service_exited=False, deadline_passed=False,
                          announced=None, classification='ready'),
            'awaiting_announcement')

    def test_warming_then_ready(self) -> None:
        self.assertEqual(
            startup_stage(service_exited=False, deadline_passed=False,
                          announced=self._announced()),
            'warming')
        self.assertEqual(
            startup_stage(service_exited=False, deadline_passed=False,
                          announced=self._announced(), classification='warming'),
            'warming')
        self.assertEqual(
            startup_stage(service_exited=False, deadline_passed=False,
                          announced=self._announced(), classification='ready'),
            'ready')

    def test_exited_fails(self) -> None:
        from app.ace_music_contracts import AceMusicError
        with self.assertRaises(AceMusicError) as ctx:
            startup_stage(service_exited=True, deadline_passed=False,
                          announced=self._announced())
        self.assertEqual(ctx.exception.code, 'ace_music_start_failed')

    def test_deadline_fails(self) -> None:
        from app.ace_music_contracts import AceMusicError
        with self.assertRaises(AceMusicError) as ctx:
            startup_stage(service_exited=False, deadline_passed=True,
                          announced=self._announced(), classification='ready')
        self.assertEqual(ctx.exception.code, 'ace_music_start_timeout')


if __name__ == '__main__':
    unittest.main()