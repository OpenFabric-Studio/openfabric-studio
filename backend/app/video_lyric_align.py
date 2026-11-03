"""Snap Whisper word times onto known lyric lines.

The Levenshtein similarity and merge-while-similarity-improves check are adapted
from MoneyPrinterTurbo ``app/services/subtitle.py`` (MIT, Copyright (c) 2024
Harry; full terms in ``COPYING.MoneyPrinterTurbo``). A line below the similarity
floor stays unmatched so it is not burned in as a caption.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .video_contracts import LyricTimingLine, LyricTimingReport, VideoOverlay

SIMILARITY_FLOOR = 0.8
MAX_SKIP = 8
_FILLERS = {"um", "uh", "ah", "er", "erm", "hmm"}
_CLOCK = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")


class LyricAlignError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TimedWord:
    text: str
    start_sec: float
    end_sec: float


@dataclass(frozen=True)
class AlignedLine:
    text: str
    matched: bool
    similarity: float
    start_sec: float | None = None
    end_sec: float | None = None


@dataclass(frozen=True)
class LyricAlignment:
    lines: list[AlignedLine]

    @property
    def cues(self) -> list[AlignedLine]:
        return [line for line in self.lines if line.matched]

    @property
    def unmatched(self) -> list[AlignedLine]:
        return [line for line in self.lines if not line.matched]


def normalize_lyric(text: str) -> str:
    cleaned = text.lower().replace("'", "").replace("’", "").replace("`", "")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned, flags=re.UNICODE)
    return " ".join(cleaned.split())


def lyric_lines(lyrics: str) -> list[str]:
    lines: list[str] = []
    for raw in (lyrics or "").splitlines():
        line = " ".join(raw.split())
        if not line or (line.startswith("[") and line.endswith("]") and len(line) <= 40):
            continue
        if not normalize_lyric(line):
            continue
        lines.append(line[:500])
        if len(lines) == 400:
            break
    return lines


def _levenshtein(left: str, right: str) -> int:
    if len(left) < len(right):
        return _levenshtein(right, left)
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for index, char in enumerate(left, start=1):
        current = [index]
        for other_index, other in enumerate(right):
            current.append(min(previous[other_index + 1] + 1, current[-1] + 1, previous[other_index] + (char != other)))
        previous = current
    return previous[-1]


def similarity(left: str, right: str) -> float:
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return 1 - _levenshtein(left, right) / max(len(left), len(right))


def _best_span(line: str, words: list[TimedWord], begin: int) -> tuple[float, int, int] | None:
    target = normalize_lyric(line)
    if not target or begin >= len(words):
        return None
    budget = max(len(target.split()) + 4, 4)
    best_score = -1.0
    first: int | None = None
    last = begin
    combined = ""
    consumed = 0
    index = begin
    while index < len(words) and consumed < budget:
        piece = normalize_lyric(words[index].text)
        index += 1
        if not piece or piece in _FILLERS:
            continue
        trial = f"{combined} {piece}".strip()
        score = similarity(target, trial)
        if combined and score <= best_score:
            break
        combined = trial
        consumed += 1
        if first is None:
            first = index - 1
        last = index - 1
        best_score = score
    if first is None or best_score < 0:
        return None
    return best_score, first, last


def align_lyrics(lines: list[str], words: list[TimedWord]) -> LyricAlignment:
    decided: list[AlignedLine] = []
    cursor = 0
    for line in lines:
        if not normalize_lyric(line):
            continue
        found: tuple[float, int, int] | None = None
        for skip in range(MAX_SKIP + 1):
            begin = cursor + skip
            if begin >= len(words):
                break
            span = _best_span(line, words, begin)
            if span is not None and span[0] >= SIMILARITY_FLOOR:
                found = span
                break
        if found is None:
            anchor = _best_span(line, words, cursor) if cursor < len(words) else None
            decided.append(AlignedLine(line, False, 0 if anchor is None else anchor[0]))
            continue
        score, first, last = found
        decided.append(AlignedLine(line, True, score, words[first].start_sec, words[last].end_sec))
        cursor = last + 1
    return LyricAlignment(decided)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _digits(value: object) -> str | None:
    return value if isinstance(value, str) and value.isdigit() else None


def _clock(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    match = _CLOCK.fullmatch(value.strip())
    if match is None:
        return None
    hours, minutes, seconds, fraction = (_digits(match.group(1)), _digits(match.group(2)), _digits(match.group(3)), _digits(match.group(4)))
    if hours is None or minutes is None or seconds is None or fraction is None:
        return None
    whole = float(int(hours) * 3600 + int(minutes) * 60 + int(seconds))
    return whole + int(fraction) / (10.0 ** len(fraction))


def _times(piece: dict[str, object]) -> tuple[float, float] | None:
    offsets = piece.get("offsets")
    if isinstance(offsets, dict):
        start = _number(offsets.get("from"))
        end = _number(offsets.get("to"))
        if start is not None and end is not None and end > start:
            return start / 1000, end / 1000
    timestamps = piece.get("timestamps")
    if isinstance(timestamps, dict):
        start = _clock(timestamps.get("from"))
        end = _clock(timestamps.get("to"))
        if start is not None and end is not None and end > start:
            return start, end
    return None


def _spoken(value: object) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = " ".join(value.split())
    if not cleaned or cleaned.startswith("<|") or (cleaned.startswith("[") and cleaned.endswith("]")):
        return ""
    return cleaned


def words_from_whisper_json(payload: object) -> list[TimedWord]:
    if not isinstance(payload, dict):
        raise ValueError("bad_whisper_json")
    segments = payload.get("transcription")
    if not isinstance(segments, list):
        raise ValueError("bad_whisper_json")
    words: list[TimedWord] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        tokens = segment.get("tokens")
        timed: list[TimedWord] = []
        if isinstance(tokens, list):
            for token in tokens:
                if not isinstance(token, dict):
                    continue
                span = _times(token)
                text = _spoken(token.get("text"))
                if span is not None and text:
                    timed.append(TimedWord(text, span[0], span[1]))
        if timed:
            words.extend(timed)
            continue
        span = _times(segment)
        text = _spoken(segment.get("text"))
        if span is not None and text:
            words.append(TimedWord(text, span[0], span[1]))
    return words


def _fit(start: float, end: float, duration_sec: float) -> tuple[float, float] | None:
    start = round(max(0.0, start), 3)
    end = round(min(float(duration_sec), end), 3)
    if start >= duration_sec or end <= start:
        return None
    return start, end


def propose_lyric_overlays(
    overlays: list[VideoOverlay],
    lyrics: str,
    words: list[TimedWord],
    duration_sec: float,
    source: Literal["vocal", "mix"],
    new_id: Callable[[], str],
) -> tuple[list[VideoOverlay], LyricTimingReport]:
    alignment = align_lyrics(lyric_lines(lyrics), words)
    titles = [item for item in overlays if item.kind != "lyric"]
    accepted: list[VideoOverlay] = []
    report_lines: list[LyricTimingLine] = []
    for line in alignment.lines:
        fitted = _fit(line.start_sec, line.end_sec, duration_sec) if line.matched and line.start_sec is not None and line.end_sec is not None else None
        if fitted is None:
            report_lines.append(LyricTimingLine(text=line.text, matched=False, similarity=round(min(1.0, max(0.0, line.similarity)), 4)))
            continue
        start, end = fitted
        accepted.append(VideoOverlay(id=new_id(), kind="lyric", text=line.text, start_sec=start, end_sec=end, position="bottom"))
        report_lines.append(LyricTimingLine(text=line.text, matched=True, similarity=round(min(1.0, line.similarity), 4), start_sec=start, end_sec=end))
    if len(titles) + len(accepted) > 100:
        raise LyricAlignError("too_many_overlays")
    return (titles + accepted if accepted else list(overlays)), LyricTimingReport(source=source, lines=report_lines)
