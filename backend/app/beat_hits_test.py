"""Recorded hits stay outside General MIDI and do not require the installed set."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

import numpy as np
import soundfile as sf

from app.beat_hits import _REQUIRED, clear_hit_cache, groove_names, hit_sample, hits_available, render_hits
from app.beat_soundbank import ArrangementNote


class HitChoiceTests(unittest.TestCase):
    def test_styles_do_not_share_one_midi_kit(self) -> None:
        self.assertEqual(hit_sample('hiphop', 0.5, 'kick', 120), 'drum_heavy_kick')
        self.assertEqual(hit_sample('hiphop', 0.62, 'kick', 120), 'drum_bass_hard')
        self.assertEqual(hit_sample('house', 0.5, 'hat', 80), 'drum_cymbal_closed')
        self.assertEqual(hit_sample('house', 0.5, 'clap', 100), 'drum_snare_hard')
        self.assertEqual(hit_sample('disco', 0.5, 'kick', 120), 'drum_heavy_kick')
        self.assertEqual(hit_sample('disco', 0.5, 'open', 80), 'drum_cymbal_open')
        self.assertEqual(hit_sample('techno', 0.5, 'hat', 70), 'drum_cymbal_closed')
        self.assertIsNone(hit_sample('disco', 0.5, 'shaker', 40))
        self.assertEqual(hit_sample('latin', 0.62, 'rim', 90), 'drum_cowbell')
        self.assertIsNone(hit_sample('hiphop', 0.62, 'shaker', 40))
        self.assertIsNone(hit_sample('rock', 0.5, 'stab', 90))
        self.assertIsNone(hit_sample('reggae', 0.62, 'bass', 100))
        for style in ('hiphop', 'rnb', 'pop', 'rock', 'house', 'reggae', 'latin'):
            for role in ('kick', 'snare', 'hat', 'open', 'clap', 'rim', 'tom', 'shaker', 'bass', 'stab'):
                name = hit_sample(style, 0.5, role, 100)
                self.assertFalse(name is not None and name.startswith(('elec_', 'bass_', 'guit_', 'perc_')))


class HitRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.previous = os.environ.get('OPENFABRIC_BEAT_HITS')
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        times = np.linspace(0, 0.05, 2400, endpoint=False, dtype=np.float64)
        for index, name in enumerate(_REQUIRED):
            tone = np.sin(2 * np.pi * (70 + index * 25) * times).astype(np.float32)
            sf.write(root / f'{name}.wav', tone, 48000)
        os.environ['OPENFABRIC_BEAT_HITS'] = str(root)
        clear_hit_cache()

    def tearDown(self) -> None:
        clear_hit_cache()
        if self.previous is None:
            os.environ.pop('OPENFABRIC_BEAT_HITS', None)
        else:
            os.environ['OPENFABRIC_BEAT_HITS'] = self.previous
        self.directory.cleanup()

    def test_bass_and_chords_add_no_sound(self) -> None:
        self.assertTrue(hits_available())
        kick = ArrangementNote(36, 110, 0, 4000, 9, 0, 0)
        chord = ArrangementNote(64, 100, 0, 8000, 1, 0, 0)
        bass = ArrangementNote(36, 110, 0, 8000, 0, 0, 0)
        plain = render_hits(4800, [kick], 'hiphop', 0.62, 4)
        with_extras = render_hits(4800, [kick, chord, bass], 'hiphop', 0.62, 4)
        self.assertEqual(plain.tobytes(), with_extras.tobytes())
        self.assertGreater(float(np.max(np.abs(plain[:2000]))), 0.02)
        rock = render_hits(4800, [kick], 'rock', 0.5, 4)
        self.assertNotEqual(plain.tobytes(), rock.tobytes())

    def test_disco_adds_a_bass_and_a_sweep_that_hiphop_does_not(self) -> None:
        root = Path(self.directory.name)
        times = np.linspace(0, 0.2, 9600, endpoint=False, dtype=np.float64)
        for name, frequency in (('bass_hard_c', 70), ('perc_swoosh', 500), ('perc_swash', 900)):
            tone = np.sin(2 * np.pi * frequency * times).astype(np.float32)
            sf.write(root / f'{name}.wav', tone, 48000)
        clear_hit_cache()
        kick = ArrangementNote(36, 114, 0, 2000, 9, 0, 0)
        frames = 384000
        hiphop = render_hits(frames, [kick], 'hiphop', 0.62, 3, bpm=120)
        disco = render_hits(frames, [kick], 'disco', 0.5, 3, bpm=120)
        techno = render_hits(frames, [kick], 'techno', 0.5, 3, bpm=120)
        self.assertNotEqual(hiphop.tobytes(), disco.tobytes())
        self.assertNotEqual(disco.tobytes(), techno.tobytes())
        self.assertGreater(float(np.max(np.abs(disco[384000 - 30000:384000]))), 0.02)
        self.assertLess(float(np.max(np.abs(hiphop[384000 - 30000:384000]))), 0.001)
        self.assertEqual(groove_names('disco'), ['bass_hard_c', 'perc_swash', 'perc_swoosh'])
        self.assertEqual(groove_names('hiphop'), [])

    def test_a_later_hit_stays_quiet_at_the_start(self) -> None:
        late = render_hits(48000, [ArrangementNote(38, 110, 24000, 4000, 9, 0, 0)], 'pop', 0.5, 2)
        self.assertLess(float(np.max(np.abs(late[:1000]))), 0.001)
        self.assertGreater(float(np.max(np.abs(late[24000:26000]))), 0.02)


@unittest.skipUnless(Path.home().joinpath('.openfabric-studio/soundbanks/cc0-drums/drum_bass_hard.flac').is_file(),
    'CC0 hits are not installed')
class InstalledHitTests(unittest.TestCase):
    def test_installed_styles_are_audible_and_different(self) -> None:
        previous = os.environ.pop('OPENFABRIC_BEAT_HITS', None)
        clear_hit_cache()
        try:
            kick = ArrangementNote(36, 114, 0, 2000, 9, 0, 0)
            bass = ArrangementNote(36, 104, 0, 24000, 0, 0, 0)
            hat = ArrangementNote(42, 70, 0, 2000, 9, 0, 0)
            swung = render_hits(48000, [kick, bass], 'hiphop', 0.62, 9)
            house = render_hits(48000, [kick, bass, hat], 'house', 0.5, 9)
            self.assertGreater(float(np.max(np.abs(swung))), 0.05)
            self.assertNotEqual(swung.tobytes(), house.tobytes())
            low = float(np.mean(np.abs(np.fft.rfft(swung[:48000, 0])[:70])))
            high = float(np.mean(np.abs(np.fft.rfft(swung[:48000, 0])[900:1800])))
            self.assertGreater(low, high)
        finally:
            if previous is not None:
                os.environ['OPENFABRIC_BEAT_HITS'] = previous
            clear_hit_cache()
