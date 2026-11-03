"""Real CPU FLOAT rendering and contained sample imports use temporary files."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np
import soundfile as sf

from app import beat_render, db, export_provenance
from app.beat_contracts import BeatError, BeatInstrumentManifest, BeatJobRequest, BeatStep
from app.beat_contracts_test import document_fixture, manifest_fixture
from app.beat_prompt_score import BeatPromptScore, score_document
from app.beat_prompt_score_test import score_fixture


class BeatRenderTests(unittest.TestCase):
    def test_float_wav_playback_is_sixteen_bit_pcm(self) -> None:
        source = self.root / 'float.wav'
        samples = np.linspace(-0.5, 0.5, 480, dtype=np.float32)
        sf.write(source, samples, 48000, subtype='FLOAT')
        body = beat_render.audible_wav(source)
        info = sf.info(io.BytesIO(body))
        played, rate = sf.read(io.BytesIO(body), dtype='float32')
        self.assertEqual((info.format, info.subtype, rate), ('WAV', 'PCM_16', 48000))
        self.assertLess(float(np.max(np.abs(played - samples))), 1 / 32767)


    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, 'FILES_DIR', self.root / 'files'))
        self.enterContext(patch.object(db, 'DATA_DIR', self.root))

    def kit(self, *, amplitude: float = 0.5) -> BeatInstrumentManifest:
        source = self.root / 'source.wav'
        samples = np.zeros(4801, dtype=np.float32)
        samples[0], samples[-1] = amplitude, amplitude / 2
        sf.write(source, samples, 48000, subtype='FLOAT')
        value = source.read_bytes()
        kit = manifest_fixture()
        region = kit.instruments[0].regions[0].model_copy(update={'sha256': hashlib.sha256(value).hexdigest(),
            'byte_size': len(value), 'sample_rate_hz': 48000, 'frames': len(samples), 'attack_ms': 0, 'release_ms': 1})
        kit = kit.model_copy(update={'instruments': [kit.instruments[0].model_copy(update={'regions': [region]})]})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('sample.wav', value)
        archive.seek(0)
        return beat_render.import_kit(kit, archive).manifest

    def test_procedural_kit_has_real_hash_bound_samples_and_no_install_dependency(self) -> None:
        kit = beat_render.load_kit('procedural-core')
        self.assertEqual(len(kit.instruments), 9)
        for instrument in kit.instruments:
            for region in instrument.regions:
                path = beat_render.resolve_sample(kit, region.asset_id)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), region.sha256)
                self.assertEqual(region.terms.scope, 'samples')
        self.assertEqual(kit, beat_render.load_kit('procedural-core'))

    def test_prompt_score_renders_its_actual_drum_and_bass_as_separate_audible_stems(self) -> None:
        kit = beat_render.load_kit('procedural-core')
        raw = score_fixture(chain=[{'pattern_id': 'B', 'repeats': 1, 'section_label': 'Test phrase'}]).model_dump()
        for part in raw['parts']:
            if part['instrument_id'] == 'drum':
                part['instrument_id'] = 'kick'
        document = score_document(BeatPromptScore.model_validate(raw), kit,
            identifier='a' * 32, title='Actual prompt notes', seed=17)
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        directory = beat_render.workspace('c' * 32, create=True) / 'output'
        with patch.object(beat_render, 'system_drums_available', return_value=False), \
                patch.object(beat_render, '_style_arrangement', side_effect=AssertionError('Prompt notes must not be replaced')):
            rendered = beat_render.render(document, request, kit, 'c' * 32, directory)
        stems = {item.lane_id: sf.read(directory / item.filename, dtype='float32', always_2d=True)[0]
            for item in rendered.artifacts if item.kind == 'stem'}
        self.assertGreater(float(np.max(np.abs(stems['bass']))), 0.001)
        self.assertGreater(float(np.max(np.abs(stems['pulse']))), 0.001)
        self.assertTrue(all(not np.any(audio) for lane, audio in stems.items() if lane not in {'bass', 'pulse'}))
        mix_artifact = next(item for item in rendered.artifacts if item.kind == 'mix')
        mix = sf.read(directory / mix_artifact.filename, dtype='float32', always_2d=True)[0]
        self.assertTrue(np.array_equal(np.sum(np.stack(list(stems.values())), axis=0, dtype=np.float32), mix))
        self.assertEqual(rendered.renderer_version, 'beat-render-v1')

    def test_exact_float_stems_and_onsets_through_block_boundary(self) -> None:
        kit = self.kit()
        document = document_fixture(kit)
        document.patterns[0].lanes[0].steps[:] = [BeatStep(index=0, velocity=127),
            BeatStep(index=1, velocity=127, offset_steps=-1904 / 6000)]
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        directory = beat_render.workspace('c' * 32, create=True) / 'output'
        manifest = beat_render.render(document, request, kit, 'c' * 32, directory)
        self.assertEqual((manifest.sample_rate_hz, manifest.channels, manifest.frames), (48000, 2, 96000))
        stems = [item for item in manifest.artifacts if item.kind == 'stem']
        self.assertEqual(len(stems), 8)
        arrays = [sf.read(directory / item.filename, dtype='float32', always_2d=True)[0] for item in stems]
        mix_artifact = next(item for item in manifest.artifacts if item.kind == 'mix')
        mix = sf.read(directory / mix_artifact.filename, dtype='float32', always_2d=True)[0]
        self.assertEqual(sf.info(directory / mix_artifact.filename).subtype, 'FLOAT')
        self.assertTrue(np.array_equal(np.sum(np.stack(arrays), axis=0, dtype=np.float32), mix))
        self.assertAlmostEqual(float(mix[0, 0]), 0.5 / np.sqrt(2), places=6)
        self.assertAlmostEqual(float(mix[4096, 0]), 0.5 / np.sqrt(2), places=6)
        self.assertAlmostEqual(float(mix[4800, 0]), 0.25 / np.sqrt(2), places=6)
        self.assertEqual(manifest.midi_error_code, 'beat_midi_percussion_overlap')
        self.assertTrue((directory / 'manifest.json').is_file())

    def test_float_peaks_are_preserved_without_clipping_or_hidden_limiting(self) -> None:
        kit = self.kit(amplitude=4)
        document = document_fixture(kit)
        document.patterns[0].lanes[0].steps[:] = [BeatStep(index=0, velocity=127)]
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        directory = beat_render.workspace('e' * 32, create=True) / 'output'
        manifest = beat_render.render(document, request, kit, 'e' * 32, directory)
        mix = next(item for item in manifest.artifacts if item.kind == 'mix')
        audio = sf.read(directory / mix.filename, dtype='float32', always_2d=True)[0]
        self.assertGreater(float(np.max(np.abs(audio))), 1)
        self.assertEqual(manifest.master_gain, 1)
        self.assertIn('beat_peak_over_one', manifest.warnings)

    def _styled(self, version: str):
        kit = self.kit(amplitude=4)
        document = document_fixture(kit).model_copy(update={'renderer_version': version})
        document.patterns[0].lanes[0].steps[:] = [BeatStep(index=0, velocity=127)]
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        identifier = hashlib.sha256(version.encode()).hexdigest()[:32]
        directory = beat_render.workspace(identifier, create=True) / 'output'
        return kit, document, request, identifier, directory

    def test_style_arrangement_replaces_mix_and_stems_with_the_same_peak(self) -> None:
        _kit, document, request, identifier, directory = self._styled('beat-disco-v1')
        arranged = np.full((12, 2), np.float32(0.4))
        with patch.object(beat_render, 'hits_available', return_value=True), \
                patch.object(beat_render, 'soundbank_available', return_value=False), \
                patch.object(beat_render, 'system_drums_available', return_value=False), \
                patch.object(beat_render, 'render_hits', return_value=arranged), \
                patch.object(beat_render, 'groove_names', return_value=['bass_hard_c', 'perc_swash']):
            manifest = beat_render.render(document, request, _kit, identifier, directory)
        mix_artifact = next(item for item in manifest.artifacts if item.kind == 'mix')
        mix = sf.read(directory / mix_artifact.filename, dtype='float32', always_2d=True)[0]
        stems = [sf.read(directory / item.filename, dtype='float32', always_2d=True)[0]
            for item in manifest.artifacts if item.kind == 'stem']
        self.assertTrue(np.array_equal(np.sum(np.stack(stems), axis=0, dtype=np.float32), mix))
        self.assertTrue(np.array_equal(stems[0], mix))
        self.assertTrue(all(float(np.max(np.abs(stem))) == 0 for stem in stems[1:]))
        self.assertAlmostEqual(manifest.peak, 0.4)
        self.assertNotIn('beat_peak_over_one', manifest.warnings)
        proof = export_provenance.read(directory / mix_artifact.filename)
        text = '\n'.join(proof.transformations)
        self.assertIn('bass_hard_c', text)
        self.assertIn('perc_swash', text)
        self.assertNotIn('Synth bass, electronic ticks, and General MIDI were not used', text)
        self.assertNotIn('Deterministic CPU sample scheduling', text)
        self.assertTrue(proof.music_evidence is not None and any(
            item.component_id == 'beat-hit:bass_hard_c' for item in proof.music_evidence.components))
        self.assertFalse(any(item.role == 'conditioning_reference' for item in proof.components))

    def test_system_arrangement_failure_keeps_the_procedural_mix(self) -> None:
        _kit, document, request, identifier, directory = self._styled('beat-hiphop-v1')
        with patch.object(beat_render, 'hits_available', return_value=False), \
                patch.object(beat_render, 'soundbank_available', return_value=False), \
                patch.object(beat_render, 'system_drums_available', return_value=True), \
                patch.object(beat_render, '_render_system_arrangement', side_effect=BeatError('beat_worker_failed')):
            manifest = beat_render.render(document, request, _kit, identifier, directory)
        mix_artifact = next(item for item in manifest.artifacts if item.kind == 'mix')
        proof = export_provenance.read(directory / mix_artifact.filename)
        text = '\n'.join(proof.transformations)
        self.assertIn('Deterministic CPU sample scheduling', text)
        self.assertNotIn('Mac system General MIDI', text)
        self.assertGreater(manifest.peak, 1)
        stems = [sf.read(directory / item.filename, dtype='float32', always_2d=True)[0]
            for item in manifest.artifacts if item.kind == 'stem']
        mix = sf.read(directory / mix_artifact.filename, dtype='float32', always_2d=True)[0]
        self.assertTrue(np.array_equal(np.sum(np.stack(stems), axis=0, dtype=np.float32), mix))

    def test_system_drums_compile_into_app_data_and_skip_a_missing_compiler(self) -> None:
        beat_render._gm_prepare_stamp = None
        script = beat_render._gm_script()
        binary = beat_render._gm_binary_path()
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b'planted')
        binary.chmod(0o777)
        bank = self.root / 'gs_instruments.dls'
        bank.write_bytes(b'dls')
        calls: list[list[str]] = []

        def compile_helper(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            calls.append([str(item) for item in args])
            output = Path(args[args.index('-o') + 1])
            output.write_bytes(b'helper')
            os.chmod(output, 0o755)
            return subprocess.CompletedProcess(args, 0)

        with patch.object(beat_render.sys, 'platform', 'darwin'), patch.object(beat_render, '_GM_BANK', bank), \
                patch.object(beat_render.subprocess, 'run', side_effect=compile_helper):
            self.assertTrue(beat_render.system_drums_available())
        self.assertEqual(calls[0][0], 'swiftc')
        self.assertTrue(Path(calls[0][calls[0].index('-o') + 1]).is_relative_to(self.root))
        self.assertNotEqual(Path(calls[0][calls[0].index('-o') + 1]).parent, Path(tempfile.gettempdir()))
        self.assertTrue(binary.is_file())
        self.assertFalse(binary.stat().st_mode & stat.S_IWOTH)
        self.assertNotEqual(binary.read_bytes(), b'planted')
        beat_render._gm_prepare_stamp = None
        with patch.object(beat_render.sys, 'platform', 'darwin'), patch.object(beat_render, '_GM_BANK', bank), \
                patch.object(beat_render.subprocess, 'run', side_effect=FileNotFoundError('swiftc')), \
                patch.object(beat_render, '_gm_known_good', return_value=False):
            self.assertFalse(beat_render.system_drums_available())
            self.assertFalse(beat_render.system_drums_available())
        self.assertEqual(beat_render._gm_prepare_stamp, script.stat().st_mtime)
        beat_render._gm_prepare_stamp = None

    def test_owned_sample_resolver_uses_retained_bytes_and_keeps_hash_validation(self) -> None:
        kit = self.kit()
        document = document_fixture(kit)
        original = beat_render.resolve_sample(kit, 'sample')
        private = self.root / 'retained.wav'
        private.write_bytes(original.read_bytes())
        original.unlink()
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        identifier = '5' * 32
        output = beat_render.workspace(identifier, create=True) / 'output'
        manifest = beat_render.render(document, request, kit, identifier, output,
            sample_resolver=lambda _kit, _asset: private)
        self.assertEqual(manifest.frames, 96000)
        private.write_bytes(b'changed')
        with self.assertRaises(BeatError):
            beat_render.render(document, request, kit, '6' * 32,
                beat_render.workspace('6' * 32, create=True) / 'output', sample_resolver=lambda _kit, _asset: private)

    def test_import_rejects_paths_links_changed_samples_and_preserves_existing_kit(self) -> None:
        kit = self.kit()
        original = beat_render.resolve_sample(kit, 'sample').read_bytes()
        for name, data, link in (('../sample.wav', original, False), ('sample.wav', b'changed', False), ('sample.wav', original, True)):
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, 'w') as zipped:
                info = zipfile.ZipInfo(name)
                if link:
                    info.create_system = 3
                    info.external_attr = (0o120777 << 16)
                zipped.writestr(info, data)
            archive.seek(0)
            with self.subTest(name=name, link=link), self.assertRaises(BeatError):
                beat_render.import_kit(kit, archive)
        self.assertEqual(beat_render.resolve_sample(kit, 'sample').read_bytes(), original)

    def test_import_rejects_excessive_zip_directory_before_allocating_metadata(self) -> None:
        kit = self.kit()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            for index in range(1000):
                zipped.writestr(f'{index}.wav', b'')
        archive.seek(0)
        with patch.object(beat_render.zipfile, 'ZipFile', side_effect=AssertionError('unbounded directory allocated')):
            with self.assertRaises(BeatError):
                beat_render.import_kit(kit, archive)

    def test_rerender_has_identical_audio_bytes_and_pitch_keeps_last_sample(self) -> None:
        kit = self.kit()
        instrument = kit.instruments[0].model_copy(update={'pitched': True, 'supports_pitch_curve': True, 'role': 'pitched'})
        kit = kit.model_copy(update={'kit_id': 'pitched-kit', 'instruments': [instrument]})
        source = self.root / 'source.wav'
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('sample.wav', source.read_bytes())
        archive.seek(0)
        kit = beat_render.import_kit(kit, archive).manifest
        document = document_fixture(kit)
        document.patterns[0].lanes[0].steps[:] = [BeatStep(index=0, note_midi=72, velocity=127)]
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        hashes = []
        for render_id in ('1' * 32, '2' * 32):
            directory = beat_render.workspace(render_id, create=True) / 'output'
            result = beat_render.render(document, request, kit, render_id, directory)
            mix = next(item for item in result.artifacts if item.kind == 'mix')
            hashes.append(mix.sha256)
            audio = sf.read(directory / mix.filename, dtype='float32', always_2d=True)[0]
            self.assertAlmostEqual(float(audio[2400, 0]), .25 / np.sqrt(2), places=6)
            self.assertEqual(float(audio[2401, 0]), 0)
            raw = (directory / mix.filename).read_bytes()
            peak = raw.index(b'PEAK')
            self.assertEqual(raw[peak + 12:peak + 16], b'\0' * 4)
        self.assertEqual(hashes[0], hashes[1])

    def test_scoped_sample_restrictions_and_public_attribution_survive_without_private_notes(self) -> None:
        kit = self.kit()
        region = kit.instruments[0].regions[0]
        terms = region.terms.model_copy(update={'component_id': '/Users/private/operator',
            'restriction': 'noncommercial', 'notes': 'personal release notes: secret-token'})
        region = region.model_copy(update={'terms': terms, 'attribution': 'Copyright Example Music; public attribution required.'})
        kit = kit.model_copy(update={'instruments': [kit.instruments[0].model_copy(update={'regions': [region]})]})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('sample.wav', (self.root / 'source.wav').read_bytes())
        archive.seek(0)
        kit = beat_render.import_kit(kit, archive).manifest
        document = document_fixture(kit)
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        directory = beat_render.workspace('3' * 32, create=True) / 'output'
        result = beat_render.render(document, request, kit, '3' * 32, directory)
        proof = next(item for item in result.artifacts if item.kind == 'provenance' and item.filename.endswith('.json'))
        shared = (directory / proof.filename).read_text()
        self.assertIn('noncommercial', shared)
        self.assertIn('Copyright Example Music', shared)
        self.assertNotIn('/Users/private', shared)
        self.assertNotIn('secret-token', shared)
        bundle = next(item for item in result.artifacts if item.kind == 'bundle')
        with zipfile.ZipFile(directory / bundle.filename) as zipped:
            self.assertNotIn('sample.wav', zipped.namelist())

    def test_gated_sample_release_follows_source_grid_gate_without_extending_one_shot(self) -> None:
        kit = self.kit()
        instrument = kit.instruments[0]
        region = instrument.regions[0].model_copy(update={'one_shot': False})
        kit = kit.model_copy(update={'instruments': [instrument.model_copy(update={'regions': [region]})]})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('sample.wav', (self.root / 'source.wav').read_bytes())
        archive.seek(0)
        kit = beat_render.import_kit(kit, archive).manifest
        document = document_fixture(kit)
        document.patterns[0].lanes[0].steps[:] = [BeatStep(index=0, gate_steps=.05, velocity=127)]
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        directory = beat_render.workspace('4' * 32, create=True) / 'output'
        result = beat_render.render(document, request, kit, '4' * 32, directory)
        mix = next(item for item in result.artifacts if item.kind == 'mix')
        audio = sf.read(directory / mix.filename, dtype='float32', always_2d=True)[0]
        self.assertGreater(float(audio[0, 0]), 0)
        self.assertEqual(float(audio[4800, 0]), 0)

    def test_cancelled_render_has_no_published_manifest_and_keeps_source(self) -> None:
        kit = self.kit()
        document = document_fixture(kit)
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='preview',
            preview_pattern_id='A', submission_key='d' * 32)
        directory = beat_render.workspace('f' * 32, create=True) / 'output'
        calls = 0
        def cancelled() -> bool:
            nonlocal calls
            calls += 1
            return calls > 2
        with self.assertRaises(BeatError) as caught:
            beat_render.render(document, request, kit, 'f' * 32, directory, cancelled=cancelled)
        self.assertEqual(caught.exception.code, 'beat_cancelled')
        self.assertFalse((directory / 'manifest.json').exists())
        self.assertTrue(beat_render.resolve_sample(kit, 'sample').is_file())

    def test_output_symlink_cannot_truncate_a_file_outside_the_managed_render(self) -> None:
        kit = self.kit()
        document = document_fixture(kit)
        request = BeatJobRequest(beat_id=document.id, expected_revision=0, mode='full', submission_key='d' * 32)
        outside = self.root / 'precious.wav'
        original = (self.root / 'source.wav').read_bytes()
        outside.write_bytes(original)
        directory = beat_render.workspace('5' * 32, create=True) / 'output'
        directory.mkdir()
        (directory / 'mix.partial.wav').symlink_to(outside)
        with self.assertRaises((BeatError, OSError)):
            beat_render.render(document, request, kit, '5' * 32, directory)
        self.assertEqual(outside.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
