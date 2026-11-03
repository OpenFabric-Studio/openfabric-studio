"""One CPU compositor for a motion-template proof and its full-song export."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from collections.abc import Iterable, Iterator
from pydantic import Field

from PIL import Image, ImageDraw

from .video_contracts import VideoContract, VideoEnergyPoint, VideoOverlay, VideoProject, VideoProjectShot
from .export_provenance_contracts import ProvenanceComponent
from .video_media import VideoMediaError, tool
from .video_projects import VideoProjectError, StoredVideoProject

FrameSize = tuple[int, int]


def proof_path(project_id: str) -> Path:
    from .video_projects import artifact

    return artifact(project_id, "motion-preview.mp4")


def output_size(project: VideoProject) -> FrameSize:
    from .video_render import aspect_size

    return aspect_size(project.export_settings, project.settings.width, project.settings.height)


def _frame_aligned(value: float) -> bool:
    return math.isfinite(value) and math.isclose(value * 24, round(value * 24), abs_tol=1e-5)


def ordered_sections(project: VideoProject) -> list[VideoProjectShot]:
    if not project.shots:
        raise VideoProjectError("no_shots")
    shots = sorted(project.shots, key=lambda shot: (shot.start_sec, shot.seconds))
    if not math.isclose(shots[0].start_sec, 0, abs_tol=1e-5):
        raise VideoProjectError("motion_gap")
    for previous, nxt in zip(shots, shots[1:]):
        end = previous.start_sec + previous.seconds
        if nxt.start_sec < end - 1e-6 or not math.isclose(nxt.start_sec, end, abs_tol=1e-4):
            raise VideoProjectError("motion_gap")
    return shots


def proof_span(start_sec: float, duration_sec: float) -> tuple[float, int]:
    if not _frame_aligned(start_sec) or start_sec < 0 or start_sec >= duration_sec:
        raise VideoProjectError("motion_window")
    remaining = math.floor((duration_sec - start_sec) * 24 + 1e-6)
    if remaining < 1:
        raise VideoProjectError("motion_window")
    return start_sec, min(96, int(remaining))


def motion_components(document: StoredVideoProject) -> list[ProvenanceComponent]:
    from .export_provenance import track_component
    from .video_projects import file_hash, reference_file

    project = document.project
    components: list[ProvenanceComponent] = []
    if project.track_id is not None and document.source is not None:
        components.append(track_component(project.track_id, "original", document.source.sha256))
    if project.references:
        reference = project.references[0]
        components.append(
            ProvenanceComponent(
                role="conditioning_reference",
                content_origin="unknown",
                classification_basis="unverified",
                source_id=f"reference:{reference.id}",
                source_sha256=file_hash(reference_file(project.id, reference.id)),
            )
        )
    return components


def visible_label_text(document: StoredVideoProject) -> str:
    settings = document.project.export_settings
    if not settings.visible_ai_label:
        return ""
    from .export_provenance import origin

    components = motion_components(document)
    if not any(
        item.role != "conditioning_reference"
        and item.content_origin in {"generated", "mixed"}
        for item in components
    ):
        return ""
    if origin(components) == "generated":
        return "AI-generated"
    return "Contains AI-generated content"


def _font_identity(include_text: bool) -> str:
    if not include_text:
        return ""
    from .video_text import font_identity

    try:
        return font_identity()
    except VideoProjectError as exc:
        return exc.code


def template_fingerprint(document: StoredVideoProject, project: VideoProject | None = None) -> str:
    project = project or document.project
    from .video_projects import file_hash, reference_file

    cover = ""
    if project.references:
        try:
            cover = file_hash(reference_file(project.id, project.references[0].id))
        except (OSError, VideoProjectError):
            cover = ""
    sections = [
        {"start_sec": shot.start_sec, "seconds": shot.seconds, "seed": shot.seed}
        for shot in sorted(project.shots, key=lambda shot: (shot.start_sec, shot.seconds))
    ]
    cues = [
        {
            "kind": overlay.kind,
            "text": overlay.text,
            "start_sec": overlay.start_sec,
            "end_sec": overlay.end_sec,
            "position": overlay.position,
            "font_size": overlay.font_size,
            "color": overlay.color,
        }
        for overlay in project.overlays
    ]
    beats = sorted(marker.time_sec for marker in project.markers if marker.kind == "beat")
    energy = [{"time_sec": point.time_sec, "value": point.value} for point in (project.analysis.energy if project.analysis else [])]
    label = visible_label_text(document) if project is document.project else ""
    if project is not document.project:
        label = visible_label_text(document.model_copy(update={"project": project}))
    include_text = bool(project.export_settings.include_overlays and project.overlays) or bool(label)
    payload = {
        "cover_sha256": cover,
        "sections": sections,
        "cues": cues,
        "beats": beats,
        "energy": energy,
        "width": project.settings.width,
        "height": project.settings.height,
        "aspect": project.export_settings.aspect,
        "include_overlays": project.export_settings.include_overlays,
        "font_identity": _font_identity(include_text),
        "ai_label": label,
        "song_sha256": document.source.sha256 if document.source is not None else "",
    }
    encoded = json.dumps(payload, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def motion_filter(width: int, height: int, frames: int, seed: int, offset: int) -> str:
    span = "0.2+0.6" if seed % 2 else "0.8-0.6"
    index = f"(on+{offset})" if offset else "on"
    x = f"(iw-iw/zoom)*({span}*{index}/{frames})"
    zoom = f"min(1+{index}*0.0008,1.08)"
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
        f"zoompan=z='{zoom}':x='{x}':y='(ih-ih/zoom)/2':d=1:s={width}x{height}:fps=24,format=rgba"
    )


def _run_ffmpeg(argv: list[str]) -> None:
    try:
        ffmpeg = tool("ffmpeg")
    except VideoMediaError as exc:
        raise VideoProjectError("ffmpeg_missing") from exc
    completed = subprocess.run([ffmpeg, *argv], capture_output=True)
    if completed.returncode != 0:
        raise VideoProjectError("processing_failed")


def _slice_frames(
    cover: Path, width: int, height: int, section_frames: int, seed: int, offset: int, count: int
) -> list[Image.Image]:
    directory = Path(tempfile.mkdtemp())
    try:
        _run_ffmpeg(
            [
                "-v", "error", "-y",
                "-loop", "1", "-framerate", "24", "-i", str(cover),
                "-vf", motion_filter(width, height, section_frames, seed, offset),
                "-frames:v", str(count),
                str(directory / "%05d.png"),
            ]
        )
        frames = []
        for index in range(1, count + 1):
            path = directory / f"{index:05d}.png"
            if not path.is_file():
                raise VideoProjectError("processing_failed")
            with Image.open(path) as image:
                frames.append(image.convert("RGBA"))
        return frames
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _section_at(sections: list[VideoProjectShot], time_sec: float) -> tuple[VideoProjectShot, bool]:
    for shot in sections:
        if shot.start_sec <= time_sec < shot.start_sec + shot.seconds - 1e-9:
            return shot, False
    return sections[-1], True


def _nearest_energy(points: list[VideoEnergyPoint], beat: float) -> float | None:
    if not points:
        return None
    best = min(points, key=lambda point: (abs(point.time_sec - beat), point.time_sec))
    return best.value


def _draw_bars(
    image: Image.Image,
    time_sec: float,
    section: VideoProjectShot,
    beats: list[float],
    energy: list[VideoEnergyPoint],
) -> None:
    start = section.start_sec
    end = start + section.seconds
    local = [beat for beat in beats if start <= beat < end]
    if not local:
        return
    width, height = image.size
    band = height // 4
    if band <= 0:
        return
    draw = ImageDraw.Draw(image)
    bar_width = max(2, int(width / max(len(local), 1) * 0.5))
    for beat in local:
        center = (beat - start) / section.seconds * width
        left = max(0, min(width - bar_width, int(center - bar_width / 2)))
        if abs(time_sec - beat) <= (1 / 48) + 1e-9:
            sample = _nearest_energy(energy, beat)
            if sample is None:
                bar_height = max(1, int(0.5 * band))
            elif sample == 0:
                bar_height = 2
            else:
                bar_height = max(2, int(sample * band))
        else:
            bar_height = max(1, int(0.15 * band))
        draw.rectangle((left, height - bar_height, left + bar_width - 1, height - 1), fill=(255, 255, 255, 255))


def _text_layers(overlays: list[VideoOverlay], width: int, height: int) -> dict[int, Image.Image]:
    from .video_text import render_text

    layers: dict[int, Image.Image] = {}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for index, overlay in enumerate(overlays):
            target = root / f"{index}.png"
            render_text(overlay, width, height, target)
            with Image.open(target) as image:
                layers[index] = image.convert("RGBA")
    return layers


def render_frames(
    *,
    cover: Path,
    sections: list[VideoProjectShot],
    beats: list[float],
    energy: list[VideoEnergyPoint],
    overlays: list[VideoOverlay],
    include_overlays: bool,
    label: str,
    width: int,
    height: int,
    start_sec: float,
    frame_count: int,
) -> Iterator[Image.Image]:
    if frame_count < 1:
        raise VideoProjectError("motion_window")
    if not sections:
        raise VideoProjectError("no_shots")
    from .video_text import validate_text

    drawn = list(overlays) if include_overlays else []
    if label:
        drawn.append(
            VideoOverlay(
                id="a" * 32,
                kind="title",
                text=label,
                start_sec=0,
                end_sec=21600,
                position="top",
                font_size=max(14, min(28, round(width * 0.035))),
            )
        )
    for overlay in drawn:
        validate_text(overlay, width, height)
    layers = _text_layers(drawn, width, height)
    index = 0
    while index < frame_count:
        time_sec = start_sec + index / 24
        section, holding = _section_at(sections, time_sec)
        local = section.seconds * 24 - 1 if holding else int(round((time_sec - section.start_sec) * 24))
        local = max(0, min(section.seconds * 24 - 1, local))
        count = min(24, frame_count - index, section.seconds * 24 - local if not holding else 24)
        bases = _slice_frames(cover, width, height, section.seconds * 24, section.seed, local, 1 if holding else count)
        for offset in range(count):
            time_sec = start_sec + (index + offset) / 24
            frame = bases[0 if holding else offset].copy()
            _draw_bars(frame, time_sec, section, beats, energy)
            for overlay_index, overlay in enumerate(drawn):
                if overlay.start_sec - 1e-6 <= time_sec <= overlay.end_sec + 1e-6:
                    frame.alpha_composite(layers[overlay_index])
            yield frame
        index += count


def encode_frames(
    frames: Iterable[Image.Image],
    audio: Path | None,
    audio_start: float,
    dest: Path,
    *,
    crf: int,
) -> None:
    iterator = iter(frames)
    first = next(iterator, None)
    if first is None:
        raise VideoProjectError("motion_window")
    width, height = first.size
    partial = dest.with_name(dest.stem + ".partial.mp4")
    argv = [tool("ffmpeg"), "-v", "error", "-nostdin", "-y",
            "-f", "rawvideo", "-pixel_format", "rgba", "-video_size", f"{width}x{height}",
            "-framerate", "24", "-i", "pipe:0"]
    if audio is not None:
        argv += ["-ss", f"{audio_start:.6f}", "-i", str(audio)]
    argv += ["-map", "0:v:0", "-c:v", "libx264", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    argv += ["-map", "1:a:0", "-c:a", "aac", "-shortest"] if audio is not None else ["-an"]
    argv += [str(partial)]
    try:
        # This synchronous pipeline runs only inside the parent's owned worker group.
        with tempfile.TemporaryFile() as errors, subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors) as encoder:
            try:
                if encoder.stdin is None:
                    raise VideoProjectError("processing_failed")
                encoder.stdin.write(first.convert("RGBA").tobytes())
                for frame in iterator:
                    encoder.stdin.write(frame.convert("RGBA").tobytes())
                encoder.stdin.close()
                if encoder.wait() != 0:
                    raise VideoProjectError("processing_failed")
            except BaseException:
                encoder.kill()
                encoder.wait()
                raise
        partial.replace(dest)
    except (BrokenPipeError, OSError) as exc:
        raise VideoProjectError("processing_failed") from exc
    finally:
        partial.unlink(missing_ok=True)


class MotionRenderInput(VideoContract):
    project: VideoProject
    cover: Path
    dest: Path
    width: int = Field(ge=2, le=4096)
    height: int = Field(ge=2, le=4096)
    start_sec: float = Field(ge=0, le=21600)
    frame_count: int = Field(ge=1, le=518400)
    label: str = Field(max_length=100)


def render_worker(request: MotionRenderInput) -> None:
    """Render under the existing supervisor so cancellation drains every codec child."""
    project = request.project
    frames = render_frames(
        cover=request.cover, sections=ordered_sections(project),
        beats=[marker.time_sec for marker in project.markers if marker.kind == "beat"],
        energy=list(project.analysis.energy) if project.analysis is not None else [],
        overlays=project.overlays, include_overlays=project.export_settings.include_overlays,
        label=request.label, width=request.width, height=request.height,
        start_sec=request.start_sec, frame_count=request.frame_count,
    )
    encode_frames(frames, None, 0, request.dest, crf=crf_for(project.export_settings.quality))


def crf_for(quality: str) -> int:
    return {"fast": 28, "standard": 20, "high": 16}[quality]


def sync_motion_approval(document: StoredVideoProject, before: VideoProject) -> None:
    """Drop a motion proof and approval when the picture inputs change."""
    project = document.project
    leaving = before.mode == "motion" and project.mode != "motion"
    changed = (before.mode == "motion" or project.mode == "motion") and (
        template_fingerprint(document, before) != template_fingerprint(document)
    )
    if leaving or changed:
        project.motion_preview = None
        project.motion_approval = None
        project.file_url = ""
        project.poster_url = ""
        proof_path(project.id).unlink(missing_ok=True)
        return
    if project.mode == "motion" and before.mode == "motion":
        project.file_url = before.file_url
        project.poster_url = before.poster_url


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    request = MotionRenderInput.model_validate_json(args.request.read_bytes())
    # All scratch data belongs to this run; the parent removes it after exit or cancellation.
    tempfile.tempdir = str(args.request.parent)
    render_worker(request)
