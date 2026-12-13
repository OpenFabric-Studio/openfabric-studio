# ACE-Music-V1-Flash Integration Design

## Intent and why

Add ACE-Music-V1-Flash as a fourth music generation engine in OpenFabric Studio, alongside ACE-Step 1.5, YuE2, and Stable Audio 3. This gives users a state-of-the-art looped-transformer model that generates whole songs (up to 10 minutes, 48kHz stereo, 30 languages) from text descriptions and optional lyrics.

The model is fast on Apple Silicon (first audio in ~10.7s on M5 Max) and fits the studio's local-first philosophy. In subprocess mode the audio is written when the song is complete; streaming playback requires ACE-Music's web page, which is out of scope here.

## Goals

- Add `ace_music` as a module in the catalog with setup, verification, and status tracking
- Run the model via subprocess (`acemusic run` CLI command), pinned to a specific release
- Manage the ACE-Music background daemon lifecycle owned by the backend
- Publish generated songs to the existing track library (WAV, up to 600s)
- Support text description + optional lyrics input, seed control, duration
- Cancel in-flight generation cleanly, including the client process

## Non-goals

- ACE-Music's desktop app and web UI are not integrated
- Streaming playback during generation (audio is written on completion in CLI mode)
- LoRA training/fine-tuning
- Cover generation and ABC notation editing are deferred to a future iteration
- HTTP API integration (`acemusic service` is used only as the daemon the CLI starts)

## Constraints

- The ACE-Music repo is Apache 2.0 licensed; weights use the ACE Music v1 Flash Community License
- Model requires ~13 GB disk, 8 GB GPU memory minimum
- Apple Silicon (MLX) is the primary target; NVIDIA and CPU also supported
- Must follow existing engine patterns (module catalog, durable jobs, contracts)
- AGENTS.md: "Own every background task and subprocess… Shutdown must drain all job registries."
- Seed reproducibility requires the same daemon config (models, backend, precision, concurrency); the job record captures the daemon state

## Approaches

### Approach 1: Subprocess CLI (chosen)

Run `acemusic run DESCRIPTION --lyrics-file lyrics.txt --seed N -o output.flac` as a subprocess. The backend spawns the process, captures the output file, and publishes it to the track library. The `acemusic` CLI implicitly starts a background service that holds the models in memory; the backend owns that daemon's lifecycle.

**Pros:** Matches existing engine patterns, gives full control over process lifecycle, cancellation, and cleanup. The daemon stays warm between jobs (model loading is slow), so subsequent jobs start fast.

**Cons:** No streaming progress during generation (audio appears only when complete). Daemon lifecycle management adds complexity.

### Approach 2: HTTP API (rejected)

Run `acemusic service start` and POST to its API. Rejected by the user: subprocess approach chosen. Also, the CLI already starts the daemon internally, so the HTTP service would be redundant.

### Approach 3: Direct Python import (rejected)

Import ACE-Music Python code directly. Rejected: heavy ML dependencies (MLX, torch) could conflict with the backend environment. Subprocess isolation is safer.

## Design

### Pinning and setup (clone-and-pin)

Pin to ACE-Music release **v0.1.1** (tag `v0.1.1`, commit resolved at implementation time and recorded in `SOURCE_PINS`).

Setup script (`setup_ace_music.sh` / `.bat`):
1. Clone `https://github.com/ACE-Music/ACE-Music-V1-Flash` at tag `v0.1.1` into `~/.openfabric-studio/runtime/engines/ACE-Music-V1-Flash`
2. Create a Python venv inside the engine directory
3. Install pinned dependencies
4. Download model weights from HuggingFace (`ACE-Music/ACE-Music-V1-Flash`) into the engine directory

The catalog definition uses source markers verified against the pinned checkout, and `SOURCE_PINS` in `module_install.py` records the commit for `approval_scope`.

### Daemon lifecycle

`acemusic run` starts a background service on first invocation that holds models in memory. The backend manages this:

- **Start:** The jobs module runs `acemusic service start` before the first generation job (with pinned backend/precision options captured in the job record).
- **Keep warm:** The daemon stays running between jobs. Subsequent `acemusic run` calls reuse it.
- **Stop:** On backend shutdown, `acemusic service stop` is issued to release GPU memory.
- **Cancel:** Cancelling a job terminates the `acemusic run` client process; the daemon continues running (it holds the models for the next job).
- **Config capture:** The job record stores the daemon's backend, precision, and concurrency settings so seeds are reproducible.

### Module catalog entry

Add `ace_music` to `MODULE_IDS` in `module_catalog.py`:

```python
'ace_music': ModuleDefinition(
    'ace_music', 'ACE-Step Music',
    'Whole-song generation with ACE-Music-V1-Flash. Up to 10 min, 48kHz, 30 languages.',
    ('media',),
    ('pyproject.toml', 'acemusic/__init__.py'),
    ('torch', 'mlx', 'soundfile'),
    None,  # download_bytes set after testing
    'Clone the ACE-Music repository at the pinned release and download the model weights.',
    'https://github.com/ACE-Music/ACE-Music-V1-Flash'
)
```

Add to `ENGINE_FOLDERS`:
```python
'ace_music': 'ACE-Music-V1-Flash'
```

Add to `supported()` for darwin-arm64, linux-x64, win32-x64.

Add to `REINSTALLABLE_MODULES`.

### Jobs module

Create `ace_music_jobs.py` following the `local_music.py` durable-job pattern (NOT `ace_jobs.py`, which is an HTTP poller):

- `ensure_schema()` — create `ace_music_jobs` table (id, payload_json, track_id, worker_json, output_sha256, created_at)
- `record_job()` — persist job to SQLite
- `get_job()` / `list_jobs()` — retrieval with track linking
- `launch()` — spawn subprocess via `spawn_owned()`, track in `_tasks`
- `cancel()` — terminate process tree via `cancel_and_wait()`
- `work_busy()` — check if any job is running or queued
- `_publish()` — validate output, compute sha256, insert into tracks table

### Contracts

Add to `generation_contracts.py`:
```python
class AceMusicGenerationSettings(BaseModel):
    description: str = Field(min_length=1)
    lyrics: str | None = None
    seed: int | None = None
    duration: int | None = None  # seconds, max 600
```

Add to `contracts.py`:
```python
class AceMusicJobResponse(BaseModel):
    task_id: str
    status: str
    created_at: str
    title: str
    description: str
    lyrics: str | None
    seed: int | None
    progress: int
    stage: str
    error: str
    error_code: str
    tracks: list[TrackResponse]
```

### No orchestrator/MODELS entry

Follow the Demucs precedent: `ace_music` is a one-shot CLI engine, not a persistent HTTP server. No `config.MODELS` entry. The jobs module owns the daemon lifecycle directly.

### Output format and validation

The current `local_music._validate_audio` accepts WAV only and caps at 390s. For ACE-Music:
- Request WAV output (`-o output.wav`) if supported, or transcode FLAC→WAV post-generation
- Raise the duration cap to 600s for this engine
- Keep the 600 MB size cap

### Subprocess invocation

```bash
/path/to/engine/.venv/bin/acemusic run "description" \
    --lyrics-file /tmp/lyrics_XXXX.txt \
    --seed 42 \
    --duration 120 \
    -o /path/to/output.wav
```

Spawned via `video_process.spawn_owned()`, which handles process tree ownership and cleanup.

### Frontend

Extend the existing music generation UI to include ACE-Music as a model option. The form would have:
- Description text area (required)
- Lyrics text area (optional)
- Seed input (optional)
- Duration input (optional, max 600)
- Generate button

### File layout

```
backend/app/
  ace_music_jobs.py          # Job management (local_music.py pattern)
  ace_music_contracts.py     # Pydantic models (if needed separately)
  module_catalog.py          # Add ace_music entry
  generation_contracts.py    # Add AceMusicGenerationSettings
  contracts.py               # Add AceMusicJobResponse

setup_ace_music.sh           # Setup script
setup_ace_music.bat          # Windows setup

frontend/src/
  views/                     # Music generation UI update
  api/                       # API client updates
```

## What's left to the builder

- Exact dependency list from ACE-Music's `pyproject.toml` at the pinned tag
- Model weight download mechanism (huggingface-cli or direct download)
- Progress reporting from the CLI's stdout/stderr
- Frontend UI design — extend existing music page or create new view
- Error handling for common failures (OOM, missing deps, etc.)
- Whether `--format wav` exists or FLAC→WAV transcoding is needed

## Risks

- Model weights are large (~13 GB); download time and disk space are concerns
- MLX is Apple Silicon only; NVIDIA support needs separate testing
- ACE-Music is a new model; integration bugs are expected
- The `acemusic` CLI may have different output formats or behaviors than expected
- Daemon lifecycle: orphaned daemon holding GPU memory after crashes needs recovery
- v0.1.1 is very new (published today); API stability is unproven