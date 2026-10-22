"""Play a whole SoundFont bank in a separate FluidSynth process.

GeneralUser GS is never unpacked into the starter kit. The bank file stays
outside the application source, and a missing install falls back to the caller.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import numpy as np
from numpy.typing import NDArray
import soundfile as sf

from .beat_contracts import PPQ, BeatError

RATE = 48000
_BANK_NAME = 'GeneralUser-GS.sf2'


@dataclass(frozen=True)
class ArrangementNote:
    note: int
    velocity: int
    frame: int
    gate: int
    channel: int
    program: int
    bank: int


def generaluser_bank() -> Path | None:
    """The installed GeneralUser GS file, or none. A request cannot choose the path."""
    override = os.environ.get('OPENFABRIC_BEAT_SOUNDBANK')
    path = Path(override) if override else Path.home() / '.openfabric-studio' / 'soundbanks' / 'GeneralUser-GS' / _BANK_NAME
    if path.is_dir():
        path = path / _BANK_NAME
    return path if path.is_file() else None


def fluidsynth_executable() -> Path | None:
    override = os.environ.get('OPENFABRIC_FLUIDSYNTH')
    found = Path(override) if override else Path(shutil.which('fluidsynth') or '')
    return found if found.is_file() else None


def soundbank_available() -> bool:
    return generaluser_bank() is not None and fluidsynth_executable() is not None


def _vlq(value: int) -> bytes:
    if not 0 <= value <= 0x0fffffff:
        raise BeatError('beat_render_limit')
    parts = [value & 0x7f]
    value >>= 7
    while value:
        parts.append((value & 0x7f) | 0x80)
        value >>= 7
    return bytes(reversed(parts))


def _tick(frame: int, bpm: float, sample_rate: int) -> int:
    frames_per_quarter = sample_rate * 60.0 / bpm
    return max(0, int(round(frame / frames_per_quarter * PPQ)))


def arrangement_midi(notes: list[ArrangementNote], bpm: float, frames: int, *, sample_rate: int = RATE) -> bytes:
    """One Standard MIDI file. Each channel keeps the program of its first note."""
    if not notes or not 20 <= bpm <= 320 or frames <= 0:
        raise BeatError('beat_render_limit')
    setup: dict[int, tuple[int, int]] = {}
    messages: list[tuple[int, int, int, bytes]] = []
    tempo = int(round(60_000_000 / bpm))
    messages.append((0, 0, 0, bytes([0xff, 0x51, 0x03]) + tempo.to_bytes(3, 'big')))
    serial = 1
    for note in notes:
        if not (0 <= note.channel <= 15 and 0 <= note.note <= 127 and 0 <= note.program <= 127 and 0 <= note.bank <= 127):
            raise BeatError('beat_render_limit')
        choice = (note.bank, note.program)
        previous = setup.get(note.channel)
        if previous is None:
            setup[note.channel] = choice
            messages.append((0, 1, serial, bytes([0xb0 | note.channel, 0, note.bank])))
            serial += 1
            messages.append((0, 1, serial, bytes([0xb0 | note.channel, 32, 0])))
            serial += 1
            messages.append((0, 1, serial, bytes([0xc0 | note.channel, note.program])))
            serial += 1
        elif previous != choice:
            raise BeatError('beat_render_limit')
        onset = _tick(note.frame, bpm, sample_rate)
        release = max(onset + 1, _tick(note.frame + max(1, note.gate), bpm, sample_rate))
        velocity = max(1, min(127, note.velocity))
        messages.append((onset, 3, serial, bytes([0x90 | note.channel, note.note, velocity])))
        serial += 1
        messages.append((release, 2, serial, bytes([0x80 | note.channel, note.note, 0])))
        serial += 1
    end_tick = _tick(frames, bpm, sample_rate) + int(round(2.0 * bpm / 60.0 * PPQ))
    output = bytearray()
    last_tick = 0
    for tick, _, _, data in sorted(messages):
        output.extend(_vlq(tick - last_tick))
        output.extend(data)
        last_tick = tick
    output.extend(_vlq(max(last_tick, end_tick) - last_tick))
    output.extend(b'\xff\x2f\x00')
    track = b'MTrk' + len(output).to_bytes(4, 'big') + bytes(output)
    header = b'MThd\x00\x00\x00\x06\x00\x00\x00\x01' + PPQ.to_bytes(2, 'big')
    return header + track


def render_soundbank(frames: int, notes: list[ArrangementNote], bpm: float, *, sample_rate: int = RATE) -> NDArray[np.float32]:
    """Render the notes with FluidSynth. The returned tail may be longer than `frames`."""
    bank = generaluser_bank()
    binary = fluidsynth_executable()
    if bank is None or binary is None:
        raise BeatError('beat_worker_failed')
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        midi_path = root / 'arrangement.mid'
        wav_path = root / 'arrangement.wav'
        midi_path.write_bytes(arrangement_midi(notes, bpm, frames, sample_rate=sample_rate))
        completed = subprocess.run(
            [str(binary), '-niq', '-F', str(wav_path), '-T', 'wav', '-O', 'float', '-r', str(sample_rate), '-g', '0.5',
             '-o', 'synth.device-id=16', '-o', 'synth.polyphony=256',
             '-o', 'synth.reverb.damp=0.3', '-o', 'synth.reverb.level=0.45', '-o', 'synth.reverb.room-size=0.4',
             '-o', 'synth.reverb.width=0.8', '-o', 'synth.chorus.depth=3.6', '-o', 'synth.chorus.level=0.25',
             '-o', 'synth.chorus.nr=3', '-o', 'synth.chorus.speed=0.36',
             str(bank), str(midi_path)],
            capture_output=True, timeout=max(90, frames // sample_rate * 8 + 20), check=False)
        if completed.returncode != 0 or not wav_path.is_file():
            raise BeatError('beat_worker_failed')
        audio, rate = sf.read(wav_path, dtype='float32', always_2d=True)
    if rate != sample_rate or audio.shape[1] not in (1, 2) or not np.isfinite(audio).all():
        raise BeatError('beat_worker_failed')
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak > 0.9:
        audio *= np.float32(0.9 / peak)
    elif 0 < peak < 0.5:
        audio *= np.float32(min(0.62 / peak, 4.0))
    return audio
