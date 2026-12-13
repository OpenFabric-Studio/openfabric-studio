"""Deterministic schema -> TypeScript generator, with drift checking for CI.

Only the JSON Schema vocabulary emitted by app contracts is supported. New
schema features fail generation rather than silently weakening validation.
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path
from pydantic import BaseModel, TypeAdapter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.contracts import CLIENT_MODELS, JsonObject, JsonValue
from app.ace_lora_contracts import ACE_LORA_CLIENT_MODELS
from app.client_contracts import EXTRA_CLIENT_MODELS
from app.artist_settings import ArtistSettings
from app.tagging import TaggedDownloadOptions
from app.track_activity import TrackActivityResponse
from app.generation_contracts import GENERATION_CLIENT_MODELS
from app.yue_contracts import YUE_CLIENT_MODELS
from app.reference_contracts import REFERENCE_CLIENT_MODELS
from app.module_contracts import MODULE_CLIENT_MODELS
from app.music_terms_contracts import MUSIC_TERMS_CLIENT_MODELS
from app.optional_engine_contracts import OPTIONAL_ENGINE_CLIENT_MODELS
from app.audiobook_review_contracts import AUDIOBOOK_REVIEW_CLIENT_MODELS
from app.openrouter_contracts import OPENROUTER_CLIENT_MODELS
from app.cloud_music_contracts import CLOUD_MUSIC_CLIENT_MODELS
from app.local_music_contracts import LOCAL_MUSIC_CLIENT_MODELS
from app.ace_music_contracts import ACE_MUSIC_CLIENT_MODELS
from app.music_lora_contracts import MUSIC_LORA_CLIENT_MODELS
from app.stable_lora_contracts import STABLE_LORA_CLIENT_MODELS
from app.music_training_contracts import MUSIC_TRAINING_CLIENT_MODELS
from app.training_caption_contracts import TRAINING_CAPTION_CLIENT_MODELS
from app.music_training_source_contracts import MusicLoraSource, MusicLoraDatasetSource
from app.music_queue_contracts import MUSIC_QUEUE_CLIENT_MODELS
from app.music_analysis_contracts import MUSIC_ANALYSIS_CLIENT_MODELS
from app.music_dsp_contracts import MUSIC_DSP_CLIENT_MODELS
from app.music_artifact_contracts import MUSIC_ARTIFACT_CLIENT_MODELS
from app.beat_contracts import BEAT_CLIENT_MODELS
from app.beat_prompt_contracts import BEAT_PROMPT_CLIENT_MODELS
from app.beat_preset_contracts import BEAT_PRESET_CLIENT_MODELS
from app.beat_project_contracts import MUSIC_PROJECT_CLIENT_MODELS
from app.replacement_contracts import REPLACEMENT_CLIENT_MODELS
from app.mashup_contracts import MASHUP_CLIENT_MODELS
from app.regional_dataset_contracts import REGIONAL_DATASET_CLIENT_MODELS
from app.regional_acoustic_contracts import REGIONAL_ACOUSTIC_CLIENT_MODELS
from app.regional_evaluation_contracts import REGIONAL_EVALUATION_CLIENT_MODELS
from app.beat_song_mix_contracts import BEAT_SONG_MIX_CLIENT_MODELS
from app.voice_mix_contracts import VOICE_MIX_CLIENT_MODELS
from app.music_conditioning_contracts import MUSIC_CONDITIONING_CLIENT_MODELS
from app.song_from_beat_contracts import SONG_FROM_BEAT_CLIENT_MODELS
from app.lora_dataset_contracts import LORA_DATASET_CLIENT_MODELS
from app.lora_export_contracts import LORA_EXPORT_CLIENT_MODELS
from app.speaker_review_contracts import SPEAKER_REVIEW_CLIENT_MODELS
from app.export_provenance_contracts import EXPORT_PROVENANCE_CLIENT_MODELS
from app.reading_media_contracts import READING_MEDIA_CLIENT_MODELS
from app.support_contracts import SUPPORT_CLIENT_MODELS
from app.character_swap_contracts import CHARACTER_SWAP_CLIENT_MODELS
from app.video_scene_contracts import VIDEO_SCENE_CLIENT_MODELS
from app.clip_host_contracts import CLIP_HOST_CLIENT_MODELS
from app.artist_contracts import ArtistProfile, CreateArtistRequest, BindArtistVoiceRequest, ArtistsResponse, ArtistConsentRequest, ArtistConsentVersion, ArtistConsentsResponse
from app.artist_production_contracts import ARTIST_PRODUCTION_CLIENT_MODELS
from app.voice_retention_contracts import VoiceDeletionPlan, VoiceDeletionReceipt, ConfirmVoiceDeletionRequest
from app.recording_contracts import RecordingLabels, RecordingSession, RecordingSessionsResponse, RecordingScript, InspectRecordingRequest
from app.royalty_contracts import ROYALTY_CLIENT_MODELS
from app.singer_range_contracts import SingerRangeRequest, SingerRangeProfile, PlannedRangeRequest, RangeAssessment

ALL_MODELS: list[type[BaseModel]] = [*CLIENT_MODELS, *EXTRA_CLIENT_MODELS, ArtistSettings, TaggedDownloadOptions, TrackActivityResponse, *GENERATION_CLIENT_MODELS, *YUE_CLIENT_MODELS, *REFERENCE_CLIENT_MODELS, *MODULE_CLIENT_MODELS, *OPTIONAL_ENGINE_CLIENT_MODELS, *AUDIOBOOK_REVIEW_CLIENT_MODELS, *OPENROUTER_CLIENT_MODELS, *CLOUD_MUSIC_CLIENT_MODELS, *SPEAKER_REVIEW_CLIENT_MODELS, *EXPORT_PROVENANCE_CLIENT_MODELS]
ALL_MODELS.extend(ACE_LORA_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_ANALYSIS_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_DSP_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_ARTIFACT_CLIENT_MODELS)
ALL_MODELS.extend(BEAT_CLIENT_MODELS)
ALL_MODELS.extend(BEAT_PROMPT_CLIENT_MODELS)
ALL_MODELS.extend(BEAT_PRESET_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_PROJECT_CLIENT_MODELS)
ALL_MODELS.extend(REPLACEMENT_CLIENT_MODELS)
ALL_MODELS.extend(MASHUP_CLIENT_MODELS)
ALL_MODELS.extend(REGIONAL_DATASET_CLIENT_MODELS)
ALL_MODELS.extend(REGIONAL_ACOUSTIC_CLIENT_MODELS)
ALL_MODELS.extend(REGIONAL_EVALUATION_CLIENT_MODELS)
ALL_MODELS.extend(BEAT_SONG_MIX_CLIENT_MODELS)
ALL_MODELS.extend(VOICE_MIX_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_CONDITIONING_CLIENT_MODELS)
ALL_MODELS.extend(SONG_FROM_BEAT_CLIENT_MODELS)
ALL_MODELS.extend(READING_MEDIA_CLIENT_MODELS)
ALL_MODELS.extend(LOCAL_MUSIC_CLIENT_MODELS)
ALL_MODELS.extend(ACE_MUSIC_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_LORA_CLIENT_MODELS)
ALL_MODELS.extend(STABLE_LORA_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_TRAINING_CLIENT_MODELS)
ALL_MODELS.extend(TRAINING_CAPTION_CLIENT_MODELS)
ALL_MODELS.extend([MusicLoraSource, MusicLoraDatasetSource])
ALL_MODELS.extend(MUSIC_QUEUE_CLIENT_MODELS)
ALL_MODELS.extend(MUSIC_TERMS_CLIENT_MODELS)
ALL_MODELS.extend(LORA_DATASET_CLIENT_MODELS)
ALL_MODELS.extend(LORA_EXPORT_CLIENT_MODELS)
ALL_MODELS.extend(SUPPORT_CLIENT_MODELS)
ALL_MODELS.extend(CHARACTER_SWAP_CLIENT_MODELS)
ALL_MODELS.extend(VIDEO_SCENE_CLIENT_MODELS)
ALL_MODELS.extend(CLIP_HOST_CLIENT_MODELS)
ALL_MODELS.extend([ArtistProfile, CreateArtistRequest, BindArtistVoiceRequest, ArtistsResponse, ArtistConsentRequest, ArtistConsentVersion, ArtistConsentsResponse,
    VoiceDeletionPlan, VoiceDeletionReceipt, ConfirmVoiceDeletionRequest, RecordingSession, RecordingSessionsResponse, RecordingScript, InspectRecordingRequest,
    *ARTIST_PRODUCTION_CLIENT_MODELS])
ALL_MODELS.extend(ROYALTY_CLIENT_MODELS)
ALL_MODELS.append(RecordingLabels)
ALL_MODELS.extend([SingerRangeRequest, SingerRangeProfile, PlannedRangeRequest, RangeAssessment])

DEST = Path(__file__).resolve().parents[2] / 'frontend/src/api/generated.ts'
SUPPORTED = {'$defs', '$ref', 'title', 'description', 'default', 'type', 'anyOf', 'oneOf', 'discriminator', 'enum', 'const', 'properties', 'required', 'additionalProperties', 'items', 'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'minLength', 'maxLength', 'minItems', 'maxItems', 'pattern'}


def object_of(value: JsonValue) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError('Expected schema object')
    return value


def list_of(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise ValueError('Expected schema array')
    return value


def string_of(value: JsonValue) -> str:
    if not isinstance(value, str):
        raise ValueError('Expected schema string')
    return value


def type_of(schema: JsonObject) -> str:
    unsupported = schema.keys() - SUPPORTED
    if unsupported:
        raise ValueError(f'Unsupported schema: {unsupported}')
    if 'discriminator' in schema:
        if 'oneOf' not in schema:
            raise ValueError('Discriminator requires oneOf')
        discriminator = object_of(schema['discriminator'])
        if discriminator.keys() - {'propertyName', 'mapping'}:
            raise ValueError('Unsupported discriminator metadata')
        string_of(discriminator['propertyName'])
        for reference in object_of(discriminator.get('mapping', {})).values():
            string_of(reference)
    if '$ref' in schema:
        return string_of(schema['$ref']).rsplit('/', 1)[1]
    if 'anyOf' in schema:
        return '(' + ' | '.join(type_of(object_of(s)) for s in list_of(schema['anyOf'])) + ')'
    if 'oneOf' in schema:
        union = '(' + ' | '.join(type_of(object_of(s)) for s in list_of(schema['oneOf'])) + ')'
        if 'discriminator' in schema:
            discriminator = object_of(schema['discriminator'])
            # Tagged-union parsing requires a tag even when a member model
            # defaults it. Preserve that parent-level constraint in TS too.
            name = json.dumps(string_of(discriminator['propertyName']))
            mapping = object_of(discriminator.get('mapping', {}))
            tags = ' | '.join(json.dumps(tag) for tag in mapping) if mapping else 'string'
            return f'({union} & {{ {name}: {tags} }})'
        return union
    if 'enum' in schema:
        return ' | '.join(json.dumps(v) for v in list_of(schema['enum']))
    if 'const' in schema:
        return json.dumps(schema['const'])
    kind = schema.get('type')
    if kind == 'object':
        props = schema.get('properties')
        if props is not None:
            required = list_of(schema.get('required', []))
            return '{\n' + '\n'.join(f'  {json.dumps(k)}{"" if k in required else "?"}: {type_of(object_of(v))}' for k,v in object_of(props).items()) + '\n}'
        additional = schema.get('additionalProperties', True)
        return 'Record<string, ' + (type_of(additional) if isinstance(additional, dict) else 'unknown') + '>'
    if kind == 'array':
        return f'Array<{type_of(object_of(schema["items"]))}>'
    return {'string': 'string', 'integer': 'number', 'number': 'number', 'boolean': 'boolean', 'null': 'null'}[string_of(kind)]


def runtime_schema(schema: JsonObject) -> JsonObject:
    """Omit unused annotations at schema nodes, preserving domain property names."""
    result = {key: value for key, value in schema.items() if key not in {'title', 'description', 'default'}}
    for key in ('properties', '$defs'):
        if key in result:
            result[key] = {name: runtime_schema(object_of(value)) for name, value in object_of(result[key]).items()}
    for key in ('anyOf', 'oneOf'):
        if key in result:
            result[key] = [runtime_schema(object_of(value)) for value in list_of(result[key])]
    for key in ('items', 'additionalProperties'):
        if isinstance(result.get(key), dict):
            result[key] = runtime_schema(object_of(result[key]))
    return result


def generate() -> str:
    definitions: dict[str, JsonObject] = {}
    for model in ALL_MODELS:
        schema = TypeAdapter(JsonObject).validate_python(model.model_json_schema(mode='serialization'))
        definitions.update({name: object_of(value) for name, value in object_of(schema.pop('$defs', {})).items()})
        definitions[model.__name__] = schema
    # Pydantic's JsonValue validates recursively but emits an unconstrained
    # JSON Schema. Encode that built-in JSON vocabulary for browser validation.
    if definitions.get('JsonValue') == {}:
        branches: list[JsonValue] = [
            {'type': kind} for kind in ('string', 'number', 'boolean', 'null')
        ]
        branches.extend([
            {'type': 'array', 'items': {'$ref': '#/$defs/JsonValue'}},
            {'type': 'object', 'additionalProperties': {'$ref': '#/$defs/JsonValue'}},
        ])
        definitions['JsonValue'] = {'anyOf': branches}
    output = '// Generated by backend/scripts/generate_contracts.py. Do not edit.\n'
    output += "import { decodeSchema } from './schemaValidation'\n\n"
    # Pydantic JsonValue is a recursive union and shares this name.
    for name,schema in sorted(definitions.items()):
        if name == 'JsonValue':
            output += 'export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }\n\n'
        else:
            output += f'export type {name} = {type_of(schema)}\n\n'
    output += 'export type JsonObject = Record<string, JsonValue>\n\n'
    runtime = {name: runtime_schema(schema) for name, schema in definitions.items()}
    output += 'const schemas = ' + json.dumps(runtime, ensure_ascii=False, indent=2) + ' as const\n\n'
    if 'JsonValue' in definitions:
        output += 'export function isJsonValue(value: unknown): value is JsonValue {\n  return decodeSchema(schemas.JsonValue, value, schemas)\n}\n\n'
    for model in ALL_MODELS:
        name = model.__name__
        output += f'function is{name}(value: unknown): value is {name} {{\n  return decodeSchema(schemas.{name}, value, schemas)\n}}\n'
        output += f'export function parse{name}(value: unknown): {name} {{\n  if (!is{name}(value)) throw new TypeError("Invalid {name} response")\n  return value\n}}\n\n'
    return output.rstrip('\n') + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = generate()
    if args.check:
        if not DEST.exists() or DEST.read_text() != result:
            sys.exit('API contracts are stale; run python backend/scripts/generate_contracts.py')
    else:
        DEST.write_text(result)
