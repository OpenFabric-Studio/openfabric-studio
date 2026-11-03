"""SoundFont playback stays a whole bank and does not require the bank in unit tests."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

from app.beat_render import _gm_known_good, style_palette
from app.beat_soundbank import ArrangementNote, arrangement_midi, generaluser_bank, render_soundbank, soundbank_available


class SoundbankMidiTests(unittest.TestCase):
    def test_mac_binary_validation_does_not_call_unavailable_posix_apis_on_windows(self) -> None:
        with patch('app.beat_render.sys.platform', 'win32'), patch.object(os, 'getuid', create=True,
                side_effect=AssertionError('POSIX identity unavailable')) as getuid:
            self.assertFalse(_gm_known_good(Path(sys.executable).resolve(), Path(__file__)))
        getuid.assert_not_called()

    def test_styles_use_different_sampled_instruments(self) -> None:
        straight = style_palette('hiphop', 0.5)
        swung = style_palette('hiphop', 0.62)
        self.assertEqual(straight.drum_kit, 25)
        self.assertEqual(straight.bass_program, 38)
        self.assertEqual(straight.keys_program, 7)
        self.assertEqual(swung.drum_kit, 8)
        self.assertEqual(swung.bass_program, 33)
        self.assertEqual(style_palette('house', 0.5).drum_kit, 26)
        self.assertEqual(style_palette('house', 0.5).bass_bank, 11)
        self.assertEqual(style_palette('reggae', 0.62).keys_program, 16)
        self.assertEqual(style_palette('rock', 0.5).keys_program, 30)
        self.assertEqual(style_palette('rnb', 0.62).bass_program, 35)
        self.assertNotEqual(style_palette('pop', 0.5).keys_program, style_palette('rock', 0.5).keys_program)

    def test_midi_selects_bank_and_drum_kit(self) -> None:
        notes = [
            ArrangementNote(36, 100, 0, 12000, 9, 25, 0),
            ArrangementNote(38, 90, 24000, 4000, 0, 38, 11),
        ]
        data = arrangement_midi(notes, bpm=120, frames=48000, sample_rate=48000)
        self.assertTrue(data.startswith(b'MThd'))
        self.assertIn(bytes([0xc9, 25]), data)
        self.assertIn(bytes([0xb0, 0, 11]), data)
        self.assertIn(bytes([0xc0, 38]), data)
        self.assertIn(bytes([0x99, 36, 100]), data)

    def test_missing_override_hides_the_installed_bank(self) -> None:
        previous = os.environ.get('OPENFABRIC_BEAT_SOUNDBANK')
        os.environ['OPENFABRIC_BEAT_SOUNDBANK'] = str(Path('/tmp/openfabric-missing-soundbank.sf2'))
        try:
            self.assertIsNone(generaluser_bank())
        finally:
            if previous is None:
                os.environ.pop('OPENFABRIC_BEAT_SOUNDBANK', None)
            else:
                os.environ['OPENFABRIC_BEAT_SOUNDBANK'] = previous


@unittest.skipUnless(soundbank_available(), 'GeneralUser GS or FluidSynth is not installed')
class SoundbankRenderTests(unittest.TestCase):
    def test_kits_are_audible_and_different(self) -> None:
        standard = render_soundbank(48000, [ArrangementNote(36, 110, 0, 24000, 9, 0, 0)], 120)
        electronic = render_soundbank(48000, [ArrangementNote(36, 110, 0, 24000, 9, 25, 0)], 120)
        bass = render_soundbank(48000, [ArrangementNote(33, 110, 0, 36000, 0, 38, 0)], 120)
        self.assertEqual(standard.shape[1], 2)
        self.assertGreater(float(np.max(np.abs(standard))), 0.02)
        self.assertGreater(float(np.max(np.abs(electronic))), 0.02)
        self.assertGreater(float(np.max(np.abs(bass))), 0.02)
        self.assertNotEqual(standard.tobytes(), electronic.tobytes())
        low = float(np.mean(np.abs(np.fft.rfft(bass[:48000, 0])[:80])))
        high = float(np.mean(np.abs(np.fft.rfft(bass[:48000, 0])[400:1200])))
        self.assertGreater(low, high)
