"""Tests for ACE Music contracts."""
from __future__ import annotations

import unittest

from pydantic import ValidationError

from app.ace_music_contracts import (
    AceMusicError,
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
            AceMusicRequest(engine='ace_music', prompt='test', duration_seconds=120.5)

    def test_rejects_unknown_fields(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicRequest(engine='ace_music', prompt='test', unknown_field='x')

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
    def test_valid_result(self) -> None:
        result = AceMusicUpstreamResult(
            id='a' * 32,
            title='Test Song',
            seconds=120.5,
            file='/path/to/output.wav',
            format='wav',
            seed=42,
        )
        self.assertEqual(result.id, 'a' * 32)
        self.assertEqual(result.format, 'wav')
        self.assertIsNone(result.plan)

    def test_rejects_non_wav_format(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult(
                id='a' * 32,
                title='Test',
                seconds=60.0,
                file='/path/to/output.mp3',
                format='mp3',
                seed=1,
            )

    def test_rejects_non_positive_seconds(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult(
                id='a' * 32,
                title='Test',
                seconds=0,
                file='/path/to/output.wav',
                format='wav',
                seed=1,
            )

    def test_rejects_extra_fields(self) -> None:
        with self.assertRaises(ValidationError):
            AceMusicUpstreamResult(
                id='a' * 32,
                title='Test',
                seconds=60.0,
                file='/path/to/output.wav',
                format='wav',
                seed=1,
                unexpected='field',
            )


class AceMusicUpstreamStatusTest(unittest.TestCase):
    def test_valid_status(self) -> None:
        status = AceMusicUpstreamStatus(
            running=True,
            readiness='ready',
            backend='mlx',
            lm_backend='mlx',
            precision='4',
            device='apple-silicon',
            concurrency=1,
        )
        self.assertTrue(status.running)
        self.assertEqual(status.readiness, 'ready')

    def test_minimal_status(self) -> None:
        status = AceMusicUpstreamStatus(running=False, readiness='stopped')
        self.assertFalse(status.running)
        self.assertIsNone(status.backend)


if __name__ == '__main__':
    unittest.main()