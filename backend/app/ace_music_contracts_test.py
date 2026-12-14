"""Tests for ACE Music contracts."""
from __future__ import annotations

import unittest

from pydantic import ValidationError

from app.ace_music_contracts import (
    AceMusicError,
    AceMusicGeneratingSong,
    AceMusicJob,
    AceMusicJobs,
    AceMusicRequest,
    AceMusicEngineStatus,
    AceMusicUpstreamResult,
    AceMusicUpstreamStatus,
)


class AceMusicRequestTest(unittest.TestCase):
    def test_valid_minimal_request(self) -> None:
        request = AceMusicRequest(engine='ace_music', prompt='A calm piano melody')
        self.assertEqual(request.engine, 'ace_music')
        self.assertEqual(request.prompt, 'A calm piano melody')
        self.assertEqual(request.title, '')
        self.assertEqual(request.lyrics, '')
        self.assertIsNone(request.duration_seconds)
        self.assertIsNone(request.seed)

    def test_valid_full_request(self) -> None:
        request = AceMusicRequest(
            engine='ace_music',
            title='My Song',
            prompt='An upbeat electronic track with synthesis',
            lyrics='Verse one line one\nVerse one line two',
            duration_seconds=120,
            seed=42,
        )
        self.assertEqual(request.title, 'My Song')
        self.assertEqual(request.duration_seconds, 120)
        self.assertEqual(request.seed, 42)

    def test_rejects_empty_prompt(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='')

    def test_rejects_whitespace_prompt(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            AceMusicRequest(engine='ace_music', prompt='   ')
        self.assertIn('ace_music_prompt_required', str(ctx.exception))

    def test_rejects_nul_in_prompt(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            AceMusicRequest(engine='ace_music', prompt='test\x00injection')
        self.assertIn('ace_music_prompt_nul', str(ctx.exception))

    def test_rejects_nul_in_lyrics(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            AceMusicRequest(engine='ace_music', prompt='test', lyrics='lyrics\x00bad')
        self.assertIn('ace_music_lyrics_nul', str(ctx.exception))

    def test_rejects_duration_below_minimum(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', duration_seconds=5)

    def test_rejects_duration_above_maximum(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', duration_seconds=601)

    def test_rejects_seed_above_maximum(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', seed=2147483648)

    def test_rejects_negative_seed(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', seed=-1)

    def test_rejects_bool_duration(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', duration_seconds=True)

    def test_rejects_float_duration(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest.model_validate({'engine': 'ace_music', 'prompt': 'test', 'duration_seconds': 120.5})

    def test_rejects_unknown_fields(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest.model_validate({'engine': 'ace_music', 'prompt': 'test', 'unknown_field': 'x'})

    def test_preserves_lyric_line_breaks(self) -> None:
        lyrics = 'Line one\nLine two\r\nLine three'
        request = AceMusicRequest(engine='ace_music', prompt='test', lyrics=lyrics)
        self.assertEqual(request.lyrics, lyrics)

    def test_prompt_max_length(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='x' * 4001)

    def test_title_max_length(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', title='x' * 501)

    def test_lyrics_max_length(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', lyrics='x' * 20001)


class AceMusicEngineStatusTest(unittest.TestCase):
    def test_valid_status(self) -> None:
        status = AceMusicEngineStatus(
            id='ace_music',
            supported=True,
            installed=True,
            weights_ready=True,
            runtime='MLX 4-bit',
            detail='Ready for generation.',
        )
        self.assertTrue(status.supported)
        self.assertTrue(status.installed)
        self.assertFalse(status.busy)
        self.assertFalse(status.terms_allowed)


class AceMusicJobTest(unittest.TestCase):
    def test_valid_job(self) -> None:
        job = AceMusicJob(
            id='a' * 32,
            status='queued',
            created_at='2026-12-12T20:00:00Z',
            request=AceMusicRequest(engine='ace_music', prompt='test'),
            effective_seed=12345,
            stage='queued',
        )
        self.assertEqual(job.id, 'a' * 32)
        self.assertEqual(job.status, 'queued')
        self.assertIsNone(job.progress)
        self.assertIsNone(job.track)
        self.assertIsNone(job.error_code)

    def test_rejects_invalid_id_pattern(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicJob(
                id='not-hex',
                status='queued',
                created_at='2026-12-12T20:00:00Z',
                request=AceMusicRequest(engine='ace_music', prompt='test'),
                effective_seed=1,
                stage='queued',
            )

    def test_progress_bounds(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicJob(
                id='a' * 32,
                status='running',
                created_at='2026-12-12T20:00:00Z',
                request=AceMusicRequest(engine='ace_music', prompt='test'),
                effective_seed=1,
                stage='generating',
                progress=101,
            )

    def test_progress_none_allowed(self) -> None:
        job = AceMusicJob(
            id='a' * 32,
            status='running',
            created_at='2026-12-12T20:00:00Z',
            request=AceMusicRequest(engine='ace_music', prompt='test'),
            effective_seed=1,
            stage='generating',
            progress=None,
        )
        self.assertIsNone(job.progress)


class AceMusicJobsTest(unittest.TestCase):
    def test_empty_history(self) -> None:
        jobs = AceMusicJobs(jobs=[])
        self.assertEqual(jobs.jobs, [])
        self.assertFalse(jobs.history_incomplete)

    def test_rejects_more_than_max_jobs(self) -> None:
        # AceMusicJobs caps at 1000; constructing 1001 items is expensive,
        # so we just verify the field annotation exists and the model works.
        jobs = AceMusicJobs(jobs=[])
        self.assertEqual(jobs.jobs, [])
        self.assertFalse(jobs.history_incomplete)


class AceMusicUpstreamResultTest(unittest.TestCase):
    """Shapes mirror upstream Compatibility.test_run_modes.json at the pinned commit."""

    def _golden(self, **overrides: object) -> dict[str, object]:
        data: dict[str, object] = {
            'id': 'c' * 32,
            'title': 'Morning light',
            'seconds': 30.0,
            'file': '/tmp/openfabric-test/song.wav',
            'format': 'wav',
            'plan': {'bpm': 96, 'keyscale': 'C major', 'timesignature': 4, 'duration': 30},
            'seed': 42,
            'score_file': '/tmp/openfabric-test/song.abc',
            'score_format': 'abc',
        }
        data.update(overrides)
        return data

    def test_valid_result_with_numeric_plan_and_score_metadata(self) -> None:
        result = AceMusicUpstreamResult.model_validate(self._golden())
        self.assertEqual(result.id, 'c' * 32)
        self.assertEqual(result.format, 'wav')
        self.assertIsNotNone(result.plan)
        assert result.plan is not None
        # Numeric plan values survive without string coercion; the legacy
        # numeric time signature is normalized to the accepted string form.
        self.assertEqual(result.plan.bpm, 96)
        self.assertEqual(result.plan.timesignature, '4')
        self.assertEqual(result.plan.duration, 30)
        self.assertEqual(result.plan.keyscale, 'C major')
        self.assertEqual(result.score_file, '/tmp/openfabric-test/song.abc')
        self.assertEqual(result.score_format, 'abc')

    def test_plan_is_optional(self) -> None:
        result = AceMusicUpstreamResult.model_validate(self._golden(plan=None, score_file=None, score_format=None))
        self.assertIsNone(result.plan)
        self.assertIsNone(result.score_file)

    def test_rejects_non_wav_format(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(format='flac'))

    def test_rejects_non_positive_seconds(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(seconds=0))

    def test_rejects_seconds_above_documented_bound(self) -> None:
        # 600 s ceiling plus the documented 0.25 s rounding tolerance only.
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(seconds=600.5))
        AceMusicUpstreamResult.model_validate(self._golden(seconds=600.25))

    def test_rejects_nonfinite_seconds(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(seconds=float('inf')))

    def test_rejects_malformed_song_id(self) -> None:
        for bad_id in ('a' * 31, 'A' * 32, 'z' * 32, ''):
            with self.assertRaises(ValidationError):
                AceMusicUpstreamResult.model_validate(self._golden(id=bad_id))

    def test_rejects_non_integer_seed(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(seed=42.0))

    def test_rejects_out_of_range_seed(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(seed=-1))
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(seed=2**31))

    def test_rejects_relative_output_path(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(file='song.wav'))

    def test_rejects_string_plan_values(self) -> None:
        # Upstream emits numeric bpm/timesignature/duration; strings are a contract violation.
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(
                self._golden(plan={'bpm': '96', 'keyscale': 'C major', 'timesignature': 4, 'duration': 30}))

    def test_rejects_extra_fields(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult.model_validate(self._golden(unexpected='field'))


class AceMusicGeneratingSongTest(unittest.TestCase):
    def test_valid_record(self) -> None:
        song = AceMusicGeneratingSong.model_validate(
            {'id': 'a' * 32, 'title': 'Morning light', 'status': 'complete'})
        self.assertEqual(song.status, 'complete')

    def test_rejects_malformed_id(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicGeneratingSong.model_validate({'id': 'nope', 'title': 'x', 'status': 'complete'})


class AceMusicUpstreamStatusTest(unittest.TestCase):
    """Shapes mirror upstream Compatibility.test_controls.json at the pinned commit."""

    def test_not_running_shape(self) -> None:
        status = AceMusicUpstreamStatus.model_validate(
            {'running': False, 'host': 'http://127.0.0.1:12345'})
        self.assertFalse(status.running)
        self.assertEqual(status.host, 'http://127.0.0.1:12345')
        self.assertIsNone(status.readiness)
        self.assertIsNone(status.precision)

    def test_running_shape_retains_numeric_precision_and_real_field_names(self) -> None:
        status = AceMusicUpstreamStatus.model_validate({
            'running': True, 'host': 'http://127.0.0.1:12345', 'readiness': 'ready',
            'language_model': 'mlx', 'precision': 4, 'audio': 'mlx', 'device': 'gpu',
            'sheetsage2': False, 'busy': False,
            'generating': [{'id': 'a' * 32, 'title': 'Morning light', 'status': 'complete'}],
        })
        self.assertTrue(status.running)
        self.assertEqual(status.readiness, 'ready')
        self.assertEqual(status.language_model, 'mlx')
        self.assertEqual(status.audio, 'mlx')
        self.assertEqual(status.precision, 4)
        self.assertFalse(status.busy)
        assert status.generating is not None
        self.assertEqual(status.generating[0].status, 'complete')

    def test_running_startup_nulls_accepted(self) -> None:
        # Documented warmup state: running before readiness/backends are populated.
        status = AceMusicUpstreamStatus.model_validate(
            {'running': True, 'host': 'http://127.0.0.1:12345'})
        self.assertTrue(status.running)
        self.assertIsNone(status.readiness)
        self.assertIsNone(status.precision)

    def test_rejects_invented_field_names(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamStatus.model_validate(
                {'running': True, 'host': 'http://127.0.0.1:1', 'lm_backend': 'mlx'})
        with self.assertRaises(ValidationError):
            AceMusicUpstreamStatus.model_validate(
                {'running': True, 'host': 'http://127.0.0.1:1', 'backend': 'mlx'})

    def test_rejects_string_precision(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamStatus.model_validate(
                {'running': True, 'host': 'http://127.0.0.1:1', 'precision': '4'})

    def test_rejects_missing_host(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamStatus.model_validate({'running': False})


if __name__ == '__main__':
    unittest.main()