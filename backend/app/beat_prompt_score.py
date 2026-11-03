"""Private, provider-independent AI beat scores compiled against an exact kit."""
from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, ValidationError, model_validator

from .beat_compile import compile_events
from .beat_contracts import (BeatContract, BeatDocument, BeatError, BeatIdentifier,
    BeatInstrumentManifest, BeatLane, BeatMeter, BeatPattern, BeatPatternId, BeatStep,
    PatternPlacement, manifest_sha256)


class BeatPromptNote(BeatContract):
    index: int = Field(ge=0, le=1023)
    velocity: int = Field(ge=1, le=127)
    note_midi: int | None = Field(ge=0, le=127)
    gate_steps: float = Field(ge=0.05, le=8)


class BeatPromptPart(BeatContract):
    id: BeatIdentifier
    label: str = Field(min_length=1, max_length=80, pattern=r'\S')
    instrument_id: BeatIdentifier
    gain_db: float = Field(ge=-18, le=3)
    pan: float = Field(ge=-1, le=1)


class BeatPromptPatternPart(BeatContract):
    part_id: BeatIdentifier
    notes: list[BeatPromptNote] = Field(max_length=64)


class BeatPromptPattern(BeatContract):
    id: BeatPatternId
    bars: int = Field(ge=1, le=4)
    parts: list[BeatPromptPatternPart] = Field(max_length=16)


class BeatPromptPlacement(PatternPlacement):
    repeats: int = Field(ge=1, le=64)
    section_label: str = Field(max_length=80)


class BeatPromptScore(BeatContract):
    summary: str = Field(max_length=1000)
    warnings: list[Annotated[str, Field(max_length=200)]] = Field(max_length=6)
    bpm: float = Field(ge=20, le=300)
    swing: float = Field(ge=0.5, le=0.75)
    meter: BeatMeter
    parts: list[BeatPromptPart] = Field(min_length=8, max_length=16)
    patterns: list[BeatPromptPattern] = Field(min_length=1, max_length=4)
    chain: list[BeatPromptPlacement] = Field(min_length=1, max_length=32)

    @model_validator(mode='after')
    def coherent_score(self) -> Self:
        part_ids = {part.id for part in self.parts}
        pattern_ids = {pattern.id for pattern in self.patterns}
        if (len(part_ids) != len(self.parts) or len(pattern_ids) != len(self.patterns)
                or any(placement.pattern_id not in pattern_ids for placement in self.chain)):
            raise ValueError('beat_pattern_invalid')
        notes = 0
        for pattern in self.patterns:
            references = {part.part_id for part in pattern.parts}
            if len(references) != len(pattern.parts) or not references.issubset(part_ids):
                raise ValueError('beat_pattern_invalid')
            notes += sum(len(part.notes) for part in pattern.parts)
        if notes > 512:
            raise ValueError('beat_render_limit')
        return self


def score_document(score: BeatPromptScore, manifest: BeatInstrumentManifest, *,
                   identifier: str, title: str, seed: int) -> BeatDocument:
    """Preserve planned notes; own document identity, sample metadata and rendering."""
    try:
        score = BeatPromptScore.model_validate_json(score.model_dump_json())
        manifest = BeatInstrumentManifest.model_validate_json(manifest.model_dump_json())
        instruments = {instrument.instrument_id: instrument for instrument in manifest.instruments}
        if any(part.instrument_id not in instruments for part in score.parts):
            raise BeatError('beat_instrument_missing')
        patterns: list[BeatPattern] = []
        for pattern in score.patterns:
            notes = {part.part_id: part.notes for part in pattern.parts}
            lanes: list[BeatLane] = []
            for part in score.parts:
                instrument = instruments[part.instrument_id]
                part_notes = notes.get(part.id, [])
                if instrument.pitched and any(note.note_midi is None for note in part_notes):
                    raise BeatError('beat_pattern_invalid')
                lanes.append(BeatLane(lane_id=part.id, label=part.label, instrument_id=part.instrument_id,
                    role=instrument.role, gain_db=part.gain_db, pan=part.pan,
                    steps=[BeatStep(index=note.index, velocity=note.velocity,
                        note_midi=note.note_midi, gate_steps=note.gate_steps) for note in part_notes]))
            patterns.append(BeatPattern(id=pattern.id, bars=pattern.bars, meter=score.meter,
                steps_per_quarter=4, lanes=lanes))
        document = BeatDocument(id=identifier, revision=0, title=title, bpm=score.bpm, seed=seed,
            kit_id=manifest.kit_id, kit_manifest_sha256=manifest_sha256(manifest),
            patterns=patterns, global_swing=score.swing, renderer_version='beat-render-v1',
            chain=[PatternPlacement(pattern_id=placement.pattern_id, repeats=placement.repeats,
                section_label=placement.section_label) for placement in score.chain])
    except ValidationError as exc:
        if any(error['msg'] == 'Value error, beat_render_limit' for error in exc.errors()):
            raise BeatError('beat_render_limit') from exc
        raise BeatError('beat_pattern_invalid') from exc
    compile_events(document, 48000, manifest)
    chained = {placement.pattern_id for placement in score.chain}
    for output_pattern in document.patterns:
        if output_pattern.id not in chained:
            compile_events(document, 48000, manifest, preview_pattern_id=output_pattern.id)
    return document
