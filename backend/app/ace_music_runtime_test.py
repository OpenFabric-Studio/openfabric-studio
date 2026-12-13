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
            command = build_serve_command(paths, 23765, scratch)
            self.assertEqual(command[0], str(paths.binary))
            self.assertEqual(command[1], 'serve')
            self.assertIn('--port', command)
            self.assertIn('23765', command)
            self.assertIn('--backend', command)
            self.assertIn(RUNTIME_BACKEND, command)
            self.assertIn('--lm-backend', command)
            self.assertIn(RUNTIME_LM_BACKEND, command)
            self.assertIn('--bits', command)
            self.assertIn(RUNTIME_BITS, command)
            self.assertIn('--concurrency', command)
            self.assertIn(str(RUNTIME_CONCURRENCY), command)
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
            command = build_run_command(paths, scratch, request, resolved_seed=42, port=23765, output=scratch.pending_wav)
            self.assertEqual(command[0], str(paths.binary))
            self.assertEqual(command[1], 'run')
            self.assertIn('--lyrics-file', command)
            self.assertIn('--seed', command)
            self.assertIn('42', command)
            self.assertIn('--format', command)
            self.assertIn('wav', command)
            self.assertIn('--json', command)
            self.assertIn('--quiet', command)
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
            command = build_run_command(paths, scratch, request, resolved_seed=1, port=23765, output=scratch.pending_wav)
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
            command = build_run_command(paths, scratch, request, resolved_seed=1, port=23765, output=scratch.pending_wav)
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
            command = build_run_command(paths, scratch, request, resolved_seed=42, port=23765, output=scratch.pending_wav)
            separator_index = command.index('--')
            # Everything after -- is the prompt, not options
            self.assertEqual(command[separator_index + 1], '--seed 999')
            # The real seed option comes before the separator
            seed_index = command.index('--seed')
            self.assertLess(seed_index, separator_index)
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
            env = build_service_env(paths, scratch, 23765)
            self.assertEqual(env['ACEMUSIC_HOST'], 'http://127.0.0.1:23765')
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
                env = build_service_env(paths, scratch, 23765)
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
                env = build_service_env(paths, scratch, 23765)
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


class ParseUpstreamResultTest(unittest.TestCase):
    def test_parses_valid_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = json.dumps({
                'id': 'a' * 32,
                'title': 'Test Song',
                'seconds': 120.5,
                'file': str(output),
                'format': 'wav',
                'seed': 42,
            }).encode()
            result = parse_upstream_result(raw, output, 42)
            self.assertEqual(result.title, 'Test Song')
            self.assertEqual(result.seed, 42)

    def test_rejects_wrong_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            output.write_bytes(b'RIFF....WAVE')
            raw = json.dumps({
                'id': 'a' * 32,
                'title': 'Test',
                'seconds': 60.0,
                'file': str(output),
                'format': 'wav',
                'seed': 99,
            }).encode()
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_wrong_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            other = Path(tmp) / 'other.wav'
            raw = json.dumps({
                'id': 'a' * 32,
                'title': 'Test',
                'seconds': 60.0,
                'file': str(other),
                'format': 'wav',
                'seed': 42,
            }).encode()
            with self.assertRaises(AceMusicError) as ctx:
                parse_upstream_result(raw, output, 42)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_result')

    def test_rejects_malformed_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            with self.assertRaises(AceMusicError):
                parse_upstream_result(b'not json', output, 42)

    def test_rejects_oversized_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'output.wav'
            raw = b'x' * (256 * 1024 + 1)
            with self.assertRaises(AceMusicError):
                parse_upstream_result(raw, output, 42)


class ParseUpstreamStatusTest(unittest.TestCase):
    def test_parses_valid_status(self) -> None:
        raw = json.dumps({'running': True, 'readiness': 'ready'}).encode()
        status = parse_upstream_status(raw)
        self.assertIsNotNone(status)
        self.assertTrue(status.running)
        self.assertEqual(status.readiness, 'ready')

    def test_returns_none_on_malformed(self) -> None:
        self.assertIsNone(parse_upstream_status(b'not json'))

    def test_returns_none_on_oversized(self) -> None:
        raw = b'x' * (256 * 1024 + 1)
        self.assertIsNone(parse_upstream_status(raw))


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


if __name__ == '__main__':
    unittest.main()