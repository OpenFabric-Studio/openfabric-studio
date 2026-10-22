"""Place recorded acoustic drum hits. Synth bass, electronic ticks, and chord stabs are not used.

The hits are Creative Commons Zero recordings kept outside the application source.
A beat request cannot choose the directory or a sample path.
"""
from __future__ import annotations

from pathlib import Path
import os

import numpy as np
from numpy.typing import NDArray
import soundfile as sf

from .beat_contracts import BeatError
from .beat_soundbank import RATE, ArrangementNote

_REQUIRED = (
    'drum_heavy_kick', 'drum_bass_hard', 'drum_bass_soft', 'drum_snare_hard', 'drum_snare_soft',
    'drum_cymbal_closed', 'drum_cymbal_open', 'drum_tom_mid_hard', 'drum_tom_lo_hard', 'drum_cowbell',
)
_ROLES = {36: 'kick', 38: 'snare', 42: 'hat', 46: 'open', 39: 'clap', 37: 'rim', 45: 'tom', 70: 'shaker'}
_GAINS = {'kick': 0.9, 'snare': 0.62, 'hat': 0.28, 'open': 0.36, 'clap': 0.55, 'rim': 0.34, 'tom': 0.42}
_PANS = {'hat': 0.22, 'open': 0.16, 'tom': -0.12, 'rim': 0.28, 'snare': 0.04}
_cache: dict[tuple[str, str], NDArray[np.float32]] = {}


def clear_hit_cache() -> None:
    _cache.clear()


def hit_directory() -> Path | None:
    override = os.environ.get('OPENFABRIC_BEAT_HITS')
    path = Path(override) if override else Path.home() / '.openfabric-studio' / 'soundbanks' / 'cc0-drums'
    if not path.is_dir():
        return None
    for name in _REQUIRED:
        if not (path / f'{name}.flac').is_file() and not (path / f'{name}.wav').is_file():
            return None
    return path


def hits_available() -> bool:
    return hit_directory() is not None


_GROOVE = ('bass_hard_c', 'perc_swash', 'perc_swoosh')


def groove_names(style: str) -> list[str]:
    """Optional disco and techno recordings that exist and would be mixed."""
    if style not in ('disco', 'techno'):
        return []
    directory = hit_directory()
    if directory is None:
        return []
    return [name for name in _GROOVE if (directory / f'{name}.flac').is_file() or (directory / f'{name}.wav').is_file()]


def hit_sample(style: str, swing: float, role: str, velocity: int) -> str | None:
    """Acoustic drum recording for this hit. Electronic ticks, synth bass, and guitar stabs are absent."""
    if role in ('shaker', 'bass', 'stab'):
        return None
    if role == 'clap':
        return 'drum_snare_hard' if style in ('house', 'disco', 'techno') else None
    if role == 'rim':
        return 'drum_cowbell' if style == 'latin' else None
    if role == 'hat':
        return 'drum_cymbal_closed'
    if role == 'open':
        return 'drum_cymbal_open'
    if role == 'tom':
        return 'drum_tom_lo_hard' if style in ('rock', 'latin') else 'drum_tom_mid_hard'
    if role == 'snare':
        if style in ('rnb', 'reggae') or velocity < 72:
            return 'drum_snare_soft'
        return 'drum_snare_hard'
    if role == 'kick':
        if style in ('rnb', 'reggae') or velocity < 88:
            return 'drum_bass_soft' if style in ('rnb', 'reggae') else 'drum_bass_hard'
        if style in ('house', 'rock', 'disco', 'techno') or (style == 'hiphop' and swing <= 0.5):
            return 'drum_heavy_kick'
        return 'drum_bass_hard'
    return None


def _load(name: str) -> NDArray[np.float32]:
    directory = hit_directory()
    if directory is None:
        raise BeatError('beat_worker_failed')
    key = (str(directory), name)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    path = directory / f'{name}.flac'
    if not path.is_file():
        path = directory / f'{name}.wav'
    if not path.is_file():
        raise BeatError('beat_worker_failed')
    data, rate = sf.read(path, dtype='float32', always_2d=True)
    mono = data.mean(axis=1).astype(np.float32, copy=False)
    if rate != RATE and len(mono) > 1:
        target = max(2, int(round(len(mono) * RATE / rate)))
        mono = np.interp(np.linspace(0, len(mono) - 1, target), np.arange(len(mono)), mono).astype(np.float32)
    peak = float(np.max(np.abs(mono))) if len(mono) else 0.0
    if peak > 0:
        mono = mono * np.float32(1.0 / peak)
    fade = min(len(mono) // 2, int(RATE * 0.004))
    if fade:
        mono = mono.copy()
        mono[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        mono[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    _cache[key] = mono
    return mono


def _place(buffer: NDArray[np.float32], sample: NDArray[np.float32], frame: int, gain: float, pan: float) -> None:
    if frame >= len(buffer) or gain <= 0 or len(sample) == 0:
        return
    frame = max(0, frame)
    count = min(len(sample), len(buffer) - frame)
    angle = (pan + 1.0) * np.pi / 4.0
    left = sample[:count] * np.float32(gain * np.cos(angle))
    right = sample[:count] * np.float32(gain * np.sin(angle))
    buffer[frame:frame + count, 0] += left
    buffer[frame:frame + count, 1] += right


def _nudge(seed: int, frame: int, role: str) -> int:
    if role not in ('hat', 'open', 'shaker'):
        return frame
    shift = ((seed + frame // 64) % 15) - 7
    return max(0, frame + int(shift * RATE / 1000))


def _shorten(sample: NDArray[np.float32], seconds: float) -> NDArray[np.float32]:
    count = max(8, min(len(sample), int(RATE * seconds)))
    audio = np.array(sample[:count], dtype=np.float32, copy=True)
    fade = min(count // 3, int(RATE * 0.012))
    if fade:
        audio[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return audio


def _optional(name: str) -> NDArray[np.float32] | None:
    directory = hit_directory()
    if directory is None:
        return None
    if not (directory / f'{name}.flac').is_file() and not (directory / f'{name}.wav').is_file():
        return None
    return _load(name)


def _octave(sample: NDArray[np.float32]) -> NDArray[np.float32]:
    length = max(2, len(sample) // 2)
    positions = np.minimum(np.arange(length) * 2, len(sample) - 1)
    return np.interp(positions, np.arange(len(sample)), sample).astype(np.float32)


def _add_groove(buffer: NDArray[np.float32], style: str, bpm: float, frames: int, seed: int) -> None:
    """Disco and techno get a short bass and a sweep into each four-bar boundary."""
    if style not in ('disco', 'techno') or bpm <= 0:
        return
    bar = int(RATE * 60.0 / bpm * 4)
    beat = max(1, bar // 4)
    step = max(1, beat // 4)
    bass = _optional('bass_hard_c')
    if bass is not None:
        low = _shorten(bass, 0.12 if style == 'disco' else 0.08)
        high = _shorten(_octave(bass), 0.1) if style == 'disco' else low
        total = max(1, int(round(frames / bar)))
        flip = seed % 2 == 1
        for index in range(total):
            origin = index * bar
            if style == 'disco':
                moments = [(offset, high if (offset % beat == 0) == flip else low) for offset in range(0, bar, step * 2)]
                if seed % 4 >= 2:
                    moments = [item for item in moments if item[0] % beat == 0]
            else:
                start = (step * 3) if seed % 4 == 1 else (step if seed % 4 == 2 else step * 2)
                moments = [(offset, low) for offset in range(start, bar, beat)]
            for offset, sample in moments:
                _place(buffer, sample, origin + offset, 0.42 if style == 'disco' else 0.34, 0.0)
    for name, gain, every in (('perc_swash', 0.22, 2), ('perc_swoosh', 0.38, 4)):
        sweep = _optional(name)
        if sweep is None or bar == 0:
            continue
        boundary = every * bar
        while boundary <= frames:
            if not (every == 2 and boundary % (4 * bar) == 0):
                _place(buffer, sweep, max(0, boundary - len(sweep)), gain, 0.15 if name == 'perc_swoosh' else -0.15)
            boundary += every * bar


def render_hits(frames: int, notes: list[ArrangementNote], style: str, swing: float, seed: int, *,
        bpm: float = 120, sample_rate: int = RATE) -> NDArray[np.float32]:
    """Mix acoustic drums. Disco and techno add a short bass and sweeps between phrases."""
    if sample_rate != RATE or frames <= 0:
        raise BeatError('beat_render_limit')
    buffer = np.zeros((frames + RATE, 2), dtype=np.float32)
    for note in notes:
        if note.channel != 9:
            continue
        role = _ROLES.get(note.note)
        if role is None:
            continue
        name = hit_sample(style, swing, role, note.velocity)
        if name is None:
            continue
        sample = _load(name)
        if style == 'disco' and role == 'open':
            sample = _shorten(sample, 0.16)
        elif style == 'techno' and role == 'hat':
            sample = _shorten(sample, 0.055)
        gain = _GAINS[role] * (note.velocity / 127) ** 1.1
        _place(buffer, sample, _nudge(seed, note.frame, role), gain, _PANS.get(role, 0.0))
    _add_groove(buffer, style, bpm, frames, seed)
    peak = float(np.max(np.abs(buffer))) if len(buffer) else 0.0
    if peak > 0.85:
        buffer *= np.float32(0.85 / peak)
    return buffer
