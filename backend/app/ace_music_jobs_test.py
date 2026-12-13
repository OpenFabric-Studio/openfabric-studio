"""Tests for the ACE Music jobs module."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from app.ace_music_contracts import AceMusicError, AceMusicJob, AceMusicRequest
from app.ace_music_jobs import (
    _compute_sha256,
    _validate_audio,
    migrate,
)


class MigrateTest(unittest.TestCase):
    def test_creates_table(self) -> None:
        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row
        connection.execute('''CREATE TABLE tracks (id INTEGER PRIMARY KEY, model TEXT)''')
        migrate(connection)
        # Verify table exists.
        cursor = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='ace_music_jobs'"
        )
        self.assertIsNotNone(cursor.fetchone())
        # Verify columns.
        cursor = connection.execute('PRAGMA table_info(ace_music_jobs)')
        columns = {row[1] for row in cursor.fetchall()}
        self.assertIn('id', columns)
        self.assertIn('payload_json', columns)
        self.assertIn('track_id', columns)
        self.assertIn('worker_json', columns)
        self.assertIn('output_sha256', columns)
        self.assertIn('cancel_intent', columns)
        self.assertIn('created_at', columns)
        connection.close()

    def test_idempotent(self) -> None:
        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row
        connection.execute('''CREATE TABLE tracks (id INTEGER PRIMARY KEY, model TEXT)''')
        migrate(connection)
        migrate(connection)  # Should not raise.
        connection.close()


class ValidateAudioTest(unittest.TestCase):
    def _make_wav(self, path: Path, duration_s: float = 1.0, rate: int = 48000,
                  channels: int = 2, subtype: str = 'PCM_16') -> None:
        import soundfile as sf
        import numpy as np
        frames = int(duration_s * rate)
        data = np.zeros((frames, channels), dtype=np.float32)
        sf.write(path, data, rate, subtype=subtype)

    def test_valid_wav(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path)
            duration = _validate_audio(path)
            self.assertAlmostEqual(duration, 1.0, places=1)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_non_wav(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            f.write(b'NOT A WAV FILE')
            path = Path(f.name)
        try:
            with self.assertRaises(AceMusicError) as ctx:
                _validate_audio(path)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_audio')
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_wrong_sample_rate(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, rate=44100)
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_mono(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, channels=1)
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_too_long(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            # Create a 601-second WAV (exceeds 600s cap).
            self._make_wav(path, duration_s=601)
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_accepts_600_seconds(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, duration_s=600)
            duration = _validate_audio(path)
            self.assertAlmostEqual(duration, 600.0, places=0)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_empty_file(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_accepts_float_subtype(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, subtype='FLOAT')
            duration = _validate_audio(path)
            self.assertAlmostEqual(duration, 1.0, places=1)
        finally:
            path.unlink(missing_ok=True)


class ComputeSha256Test(unittest.TestCase):
    def test_computes_correct_hash(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b'hello world')
            path = Path(f.name)
        try:
            result = _compute_sha256(path)
            # Known SHA-256 of "hello world"
            self.assertEqual(result, 'b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9')
        finally:
            path.unlink(missing_ok=True)

    def test_empty_file(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            path = Path(f.name)
        try:
            result = _compute_sha256(path)
            # Known SHA-256 of empty string
            self.assertEqual(result, 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')
        finally:
            path.unlink(missing_ok=True)


if __name__ == '__main__':
    unittest.main()