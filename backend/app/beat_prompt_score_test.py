"""Provider-independent score validation and exact, editable note conversion."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from app.beat_compile import compile_events
from app.beat_contracts import (BeatError, BeatInstrument, BeatInstrumentManifest,
    BeatSampleRegion, canonical_json, manifest_sha256)
from app.beat_prompt_score import (BeatPromptNote, BeatPromptPart, BeatPromptPattern,
    BeatPromptPatternPart, BeatPromptScore, score_document)
from app.module_contracts import ModuleLicenseDeclaration


def note(index: int, velocity: int = 100, pitch: int | None = None,
         gate: float = 1.0) -> dict[str, object]:
    return {'index': index, 'velocity': velocity, 'note_midi': pitch, 'gate_steps': gate}


def part(identifier: str, instrument_id: str = 'drum', **changes: object) -> dict[str, object]:
    return {'id': identifier, 'label': identifier, 'instrument_id': instrument_id,
        'gain_db': -3.0, 'pan': 0.0, **changes}


def pattern_part(identifier: str, *notes: dict[str, object]) -> dict[str, object]:
    return {'part_id': identifier, 'notes': list(notes)}


def score_fixture(**changes: object) -> BeatPromptScore:
    return BeatPromptScore.model_validate({
        'summary': 'Drums, bass and three independent tone chord voices.',
        'warnings': ['The tone is a synthetic kit sound, not a recorded piano.'],
        'bpm': 112.5, 'swing': 0.625, 'meter': {'numerator': 4, 'denominator': 4},
        'parts': [part('pulse'), part('accent'), part('ticks'),
            part('bass', 'tone', label='Bass tone', gain_db=-6.0, pan=-0.1),
            part('chord-low', 'tone', label='Chord low voice'),
            part('chord-mid', 'tone', label='Chord middle voice'),
            part('chord-high', 'tone', label='Chord high voice'), part('percussion')],
        'patterns': [
            {'id': 'A', 'bars': 2, 'parts': [
                pattern_part('pulse', note(0, 110), note(8, 96)),
                pattern_part('accent', note(4, 103), note(12, 97)),
                pattern_part('ticks', note(1, 67), note(3, 58)),
                pattern_part('bass', note(0, 98, 36, 7.5), note(16, 91, 43, 6.25)),
                pattern_part('chord-low', note(0, 73, 60, 8.0)),
                pattern_part('chord-mid', note(0, 69, 64, 8.0)),
                pattern_part('chord-high', note(0, 71, 67, 8.0))]},
            {'id': 'B', 'bars': 1, 'parts': [
                pattern_part('bass', note(3, 88, 38, 1.5)),
                pattern_part('pulse', note(9, 79, None, 0.25))]}],
        'chain': [{'pattern_id': 'A', 'repeats': 2, 'section_label': 'Verse'},
            {'pattern_id': 'B', 'repeats': 1, 'section_label': 'Turnaround'}],
        **changes})


def manifest_fixture() -> BeatInstrumentManifest:
    terms = ModuleLicenseDeclaration(component_id='prompt-score-fixture', name='Synthetic score fixture',
        scope='samples', status='unknown', notes='No distribution permission inferred.', reviewed_at='2026-11-03')
    region = BeatSampleRegion(region_id='test-region', asset_id='test-sample', sha256='b' * 64,
        byte_size=200, sample_rate_hz=8000, channels=1, frames=800, root_note_midi=60,
        note_min=24, note_max=84, terms=terms, attribution='Synthetic fixture only')
    return BeatInstrumentManifest(kit_id='prompt-score-kit', revision='fixture-v1', instruments=[
        BeatInstrument(instrument_id='drum', label='Test drum', role='drum', midi_note=36, regions=[region]),
        BeatInstrument(instrument_id='tone', label='Test tone', role='pitched', pitched=True, regions=[region])])


class BeatPromptScoreTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            'OPENFABRIC_CONFIG': str(root / 'config.json'), 'OPENFABRIC_DATA_DIR': str(root / 'library'),
            'OPENFABRIC_MODULE_ROOT': str(root / 'modules'), 'SEED_VC_DIR': str(root / 'seed-vc')})
        environment.start()
        self.addCleanup(environment.stop)

    def test_actual_drum_bass_and_chord_events_survive_with_owned_metadata(self) -> None:
        score, manifest = score_fixture(), manifest_fixture()
        source_score, source_manifest = canonical_json(score), canonical_json(manifest)
        document = score_document(score, manifest, identifier='a' * 32, title='My prompt beat', seed=9201)
        self.assertEqual((document.id, document.revision, document.title, document.seed),
            ('a' * 32, 0, 'My prompt beat', 9201))
        self.assertEqual((document.kit_id, document.kit_manifest_sha256), (manifest.kit_id, manifest_sha256(manifest)))
        self.assertEqual(document.renderer_version, 'beat-render-v1')
        self.assertIsNone(document.preset_origin)
        self.assertIsNone(document.scale)
        self.assertEqual((document.bpm, document.global_swing), (112.5, 0.625))
        self.assertEqual([item.model_dump() for item in document.chain], [item.model_dump() for item in score.chain])
        for source_pattern, output_pattern in zip(score.patterns, document.patterns, strict=True):
            self.assertEqual((output_pattern.id, output_pattern.bars, output_pattern.meter,
                output_pattern.steps_per_quarter), (source_pattern.id, source_pattern.bars, score.meter, 4))
            self.assertEqual([lane.lane_id for lane in output_pattern.lanes], [item.id for item in score.parts])
            source_parts = {item.part_id: item for item in source_pattern.parts}
            for declared, lane in zip(score.parts, output_pattern.lanes, strict=True):
                self.assertEqual((lane.label, lane.instrument_id, lane.gain_db, lane.pan),
                    (declared.label, declared.instrument_id, declared.gain_db, declared.pan))
                self.assertEqual(lane.role, 'pitched' if declared.instrument_id == 'tone' else 'drum')
                notes = source_parts[declared.id].notes if declared.id in source_parts else []
                self.assertEqual([(item.index, item.velocity, item.note_midi, item.gate_steps) for item in lane.steps],
                    [(item.index, item.velocity, item.note_midi, item.gate_steps) for item in notes])
                self.assertTrue(all(item.probability == 1 and item.offset_steps == 0 and item.ratchet == 1
                    and item.cents == 0 and not item.pitch_curve for item in lane.steps))
        compiled = compile_events(document, 48000, manifest)
        self.assertEqual(len(compiled.events), 24)
        chord = [item for item in compiled.events if item.occurrence_index == 0 and item.lane_id.startswith('chord-')]
        self.assertEqual({item.note_midi for item in chord}, {60, 64, 67})
        self.assertEqual({item.onset_frame for item in chord}, {0})
        self.assertEqual([item.section_label for item in compiled.placements], ['Verse', 'Verse', 'Turnaround'])
        self.assertEqual((canonical_json(score), canonical_json(manifest)), (source_score, source_manifest))

    def test_omitted_silent_parts_are_retained_in_every_pattern(self) -> None:
        document = score_document(score_fixture(), manifest_fixture(), identifier='a' * 32, title='Silence', seed=0)
        self.assertEqual([lane.lane_id for lane in document.patterns[1].lanes if lane.steps], ['pulse', 'bass'])
        self.assertEqual(len(document.patterns[1].lanes), 8)
        document.patterns[0].lanes[0].steps.clear()
        self.assertEqual(len(document.patterns[1].lanes[0].steps), 1)

    def test_wire_models_require_every_property_and_forbid_owned_or_extra_fields(self) -> None:
        score = score_fixture()
        examples = [(BeatPromptNote, note(0)), (BeatPromptPart, part('pulse')),
            (BeatPromptPatternPart, pattern_part('pulse', note(0))),
            (BeatPromptPattern, {'id': 'A', 'bars': 1, 'parts': []}),
            (BeatPromptScore, score.model_dump())]
        for model, payload in examples:
            for key in payload:
                with self.subTest(model=model.__name__, missing=key), self.assertRaises(ValidationError):
                    model.model_validate({name: value for name, value in payload.items() if name != key})
            with self.subTest(model=model.__name__, extra=True), self.assertRaises(ValidationError):
                model.model_validate({**payload, 'renderer_version': 'beat-disco-v1'})
        for extra in ({'kit_id': 'different'}, {'kit_manifest_sha256': 'f' * 64}, {'seed': 1}, {'id': 'a' * 32}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                BeatPromptScore.model_validate({**score.model_dump(), **extra})
        placement_model = type(score.chain[0])
        for omitted in ('pattern_id', 'repeats', 'section_label'):
            with self.subTest(placement_missing=omitted), self.assertRaises(ValidationError):
                placement_model.model_validate({key: value for key, value in score.chain[0].model_dump().items()
                    if key != omitted})

    def test_note_bounds_reject_coercion_nonfinite_and_boolean_numbers(self) -> None:
        for field, values in {
            'index': [-1, 1024, True, '0', 0.5], 'velocity': [0, 128, True, '100'],
            'note_midi': [-1, 128, True, '60'], 'gate_steps': [0.049, 8.01, True, '1', float('nan'), float('inf')]
        }.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    BeatPromptNote.model_validate({**note(0), field: value})
        self.assertEqual(BeatPromptNote.model_validate(note(1023, 127, 127, 0.05)).index, 1023)

    def test_part_score_and_text_bounds_are_strict_and_finite(self) -> None:
        for field, values in {'gain_db': [-18.01, 3.01, True, '0', float('nan')],
            'pan': [-1.01, 1.01, True, '0', float('inf')],
            'id': ['', '../escape', 'x' * 81], 'label': ['', '   ', 'x' * 81]}.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    BeatPromptPart.model_validate({**part('pulse'), field: value})
        for changes in ({'bpm': 19.9}, {'bpm': 300.1}, {'bpm': '120'}, {'bpm': True}, {'bpm': float('nan')},
                {'swing': 0.49}, {'swing': 0.751}, {'swing': True}, {'swing': float('inf')},
                {'summary': 'x' * 1001}, {'warnings': ['warning'] * 7}, {'warnings': ['x' * 201]},
                {'meter': {'numerator': True, 'denominator': 4}}, {'meter': {'numerator': 4, 'denominator': True}}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                score_fixture(**changes)

    def test_nested_collection_limits_reject_empty_or_oversized_scores(self) -> None:
        raw = score_fixture().model_dump()
        for changes in ({'parts': raw['parts'][:7]}, {'parts': raw['parts'] * 2 + [part('extra')]},
                {'patterns': []}, {'patterns': raw['patterns'] * 3}, {'chain': []}, {'chain': raw['chain'] * 17}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                score_fixture(**changes)
        for changes in ({'id': 'E'}, {'bars': 0}, {'bars': 5}, {'bars': True},
                {'parts': [pattern_part('pulse')] * 17}):
            with self.subTest(pattern=changes), self.assertRaises(ValidationError):
                BeatPromptPattern.model_validate({'id': 'A', 'bars': 1, 'parts': [], **changes})
        with self.assertRaises(ValidationError):
            BeatPromptPatternPart.model_validate(pattern_part('pulse', *[note(index) for index in range(65)]))

    def test_duplicate_and_unknown_part_pattern_and_chain_references_fail(self) -> None:
        raw = score_fixture().model_dump()
        for changes in ({'parts': [raw['parts'][0], *raw['parts'][:-1]]},
                {'patterns': [raw['patterns'][0], raw['patterns'][0]]},
                {'patterns': [{'id': 'A', 'bars': 1, 'parts': [pattern_part('missing')]}]},
                {'patterns': [{'id': 'A', 'bars': 1, 'parts': [pattern_part('pulse'), pattern_part('pulse')]}]},
                {'chain': [{'pattern_id': 'D', 'repeats': 1, 'section_label': ''}]}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                score_fixture(**changes)

    def test_total_note_budget_is_512_across_all_patterns(self) -> None:
        parts = [part(f'part-{index}') for index in range(9)]
        dense = [pattern_part(f'part-{index}', *[note(position) for position in range(64)]) for index in range(8)]
        valid = score_fixture(parts=parts, patterns=[{'id': 'A', 'bars': 4, 'parts': dense}],
            chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}])
        self.assertEqual(sum(len(item.notes) for item in valid.patterns[0].parts), 512)
        for patterns in ([{'id': 'A', 'bars': 4, 'parts': [*dense, pattern_part('part-8', note(0))]}],
                [{'id': 'A', 'bars': 4, 'parts': dense},
                 {'id': 'B', 'bars': 1, 'parts': [pattern_part('part-8', note(0))]}]):
            with self.subTest(patterns=len(patterns)), self.assertRaises(ValidationError):
                score_fixture(parts=parts, patterns=patterns, chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}])

    def test_json_truncation_nan_and_massive_but_legal_model_are_handled(self) -> None:
        payload = score_fixture().model_dump_json()
        with self.assertRaises(ValidationError):
            BeatPromptScore.model_validate_json(payload[:-8])
        with self.assertRaises(ValidationError):
            BeatPromptScore.model_validate_json(payload.replace('112.5', 'NaN', 1))
        parts = [part(f'part-{index}') for index in range(16)]
        patterns = [{'id': identifier, 'bars': 4,
            'parts': [pattern_part(f'part-{index}', *[note(position) for position in range(8)]) for index in range(16)]}
            for identifier in ('A', 'B', 'C', 'D')]
        placements = [{'pattern_id': identifier, 'repeats': 1, 'section_label': 'x' * 80}
            for _ in range(8) for identifier in ('A', 'B', 'C', 'D')]
        score = score_fixture(parts=parts, patterns=patterns, chain=placements, bpm=300.0,
            summary='x' * 1000, warnings=['x' * 200] * 6)
        restored = BeatPromptScore.model_validate_json(score.model_dump_json())
        document = score_document(restored, manifest_fixture(), identifier='a' * 32, title='Maximum score', seed=0)
        self.assertEqual(len(compile_events(document, 48000, manifest_fixture()).events), 4096)
        self.assertEqual(json.loads(payload)['summary'], score_fixture().summary)

    def test_unknown_instrument_is_missing_even_when_its_part_is_silent(self) -> None:
        raw = score_fixture().model_dump()
        raw['parts'][-1]['instrument_id'] = 'uninstalled-piano'
        with self.assertRaises(BeatError) as caught:
            score_document(BeatPromptScore.model_validate(raw), manifest_fixture(), identifier='a' * 32, title='Missing', seed=0)
        self.assertEqual(caught.exception.code, 'beat_instrument_missing')

    def test_invalid_grid_notes_pitches_and_unsupported_swing_are_stable_errors(self) -> None:
        for notes, meter, swing, code in (([note(0), note(0)], {'numerator': 4, 'denominator': 4}, 0.5, 'beat_pattern_invalid'),
                ([note(16)], {'numerator': 4, 'denominator': 4}, 0.5, 'beat_pattern_invalid'),
                ([note(0, pitch=36)], {'numerator': 4, 'denominator': 4}, 0.5, 'beat_pattern_invalid'),
                ([note(0)], {'numerator': 1, 'denominator': 16}, 0.625, 'beat_swing_grid_unsupported')):
            score = score_fixture(patterns=[{'id': 'A', 'bars': 1, 'parts': [pattern_part('pulse', *notes)]}],
                chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}], meter=meter, swing=swing)
            with self.subTest(notes=notes, meter=meter), self.assertRaises(BeatError) as caught:
                score_document(score, manifest_fixture(), identifier='a' * 32, title='Invalid', seed=0)
            self.assertEqual(caught.exception.code, code)
        score = score_fixture(patterns=[{'id': 'A', 'bars': 1, 'parts': [pattern_part('bass', note(0, pitch=85))]}],
            chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}])
        with self.assertRaises(BeatError) as caught:
            score_document(score, manifest_fixture(), identifier='a' * 32, title='Out of range', seed=0)
        self.assertEqual(caught.exception.code, 'beat_instrument_missing')

    def test_pitched_notes_require_explicit_pitch_instead_of_a_default_substitution(self) -> None:
        score = score_fixture(patterns=[{'id': 'A', 'bars': 1, 'parts': [pattern_part('bass', note(0))]}],
            chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}])
        with self.assertRaises(BeatError) as caught:
            score_document(score, manifest_fixture(), identifier='a' * 32, title='Missing pitch', seed=0)
        self.assertEqual(caught.exception.code, 'beat_pattern_invalid')

    def test_unchained_patterns_must_also_resolve_their_notes(self) -> None:
        score = score_fixture(patterns=[
            {'id': 'A', 'bars': 1, 'parts': []},
            {'id': 'B', 'bars': 1, 'parts': [pattern_part('bass', note(0, pitch=85))]}],
            chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}])
        with self.assertRaises(BeatError) as caught:
            score_document(score, manifest_fixture(), identifier='a' * 32, title='Unchained', seed=0)
        self.assertEqual(caught.exception.code, 'beat_instrument_missing')

    def test_compile_limits_reject_long_chain_and_natural_sample_polyphony(self) -> None:
        score = score_fixture(bpm=20.0, chain=[{'pattern_id': 'A', 'repeats': 64, 'section_label': ''}])
        with self.assertRaises(BeatError) as duration:
            score_document(score, manifest_fixture(), identifier='a' * 32, title='Too long', seed=0)
        self.assertEqual(duration.exception.code, 'beat_render_limit')
        manifest = manifest_fixture()
        raw = manifest.model_dump()
        for instrument in raw['instruments']:
            instrument['regions'][0]['frames'] = 240000
        long_samples = BeatInstrumentManifest.model_validate(raw)
        parts = [part(f'part-{index}') for index in range(16)]
        score = score_fixture(parts=parts, bpm=300.0, patterns=[{'id': 'A', 'bars': 4,
            'parts': [pattern_part(f'part-{part_index}', *[note(index) for index in range(9)]) for part_index in range(16)]}],
            chain=[{'pattern_id': 'A', 'repeats': 1, 'section_label': ''}])
        with self.assertRaises(BeatError) as polyphony:
            score_document(score, long_samples, identifier='a' * 32, title='Too dense', seed=0)
        self.assertEqual(polyphony.exception.code, 'beat_render_limit')

    def test_converter_revalidates_mutable_models_and_owned_arguments(self) -> None:
        for changes in ({'identifier': '../bad'}, {'title': '   '}, {'seed': True}, {'seed': -1}):
            with self.subTest(changes=changes), self.assertRaises(BeatError) as caught:
                score_document(score_fixture(), manifest_fixture(),
                    **{'identifier': 'a' * 32, 'title': 'Valid', 'seed': 0, **changes})
            self.assertEqual(caught.exception.code, 'beat_pattern_invalid')
        score = score_fixture()
        score.parts.append(score.parts[0])
        with self.assertRaises(BeatError) as caught:
            score_document(score, manifest_fixture(), identifier='a' * 32, title='Invalid mutation', seed=0)
        self.assertEqual(caught.exception.code, 'beat_pattern_invalid')


if __name__ == '__main__':
    unittest.main()
