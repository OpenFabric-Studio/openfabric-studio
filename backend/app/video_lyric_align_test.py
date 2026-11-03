"""Known lyric lines accept Whisper word times only when the text matches."""
from __future__ import annotations

import unittest

from app.video_contracts import VideoOverlay, VideoProject
from app.video_lyric_align import TimedWord, align_lyrics, lyric_lines, propose_lyric_overlays, words_from_whisper_json


def word(text: str, start: float, end: float) -> TimedWord:
    return TimedWord(text=text, start_sec=start, end_sec=end)


class LyricAlignTests(unittest.TestCase):
    def test_matching_lines_keep_the_lyric_text_and_the_word_span(self) -> None:
        result = align_lyrics(
            ["Hello there", "Goodbye friend"],
            [word("Hello", 0.0, 0.4), word("there", 0.4, 0.9), word("Goodbye", 2.0, 2.4), word("friend", 2.4, 3.0)],
        )
        self.assertEqual([(cue.text, cue.start_sec, cue.end_sec) for cue in result.cues], [
            ("Hello there", 0.0, 0.9),
            ("Goodbye friend", 2.0, 3.0),
        ])
        self.assertEqual(result.unmatched, [])
        self.assertGreaterEqual(min(cue.similarity for cue in result.cues), 0.8)

    def test_extra_whisper_words_do_not_stretch_a_line(self) -> None:
        result = align_lyrics(["Hello there"], [word("Hello", 0, 0.4), word("there", 0.4, 0.8), word("world", 0.8, 1.2)])
        self.assertEqual(result.cues[0].end_sec, 0.8)

    def test_a_weak_line_stays_manual_and_does_not_consume_the_next_line(self) -> None:
        result = align_lyrics(
            ["Hello there", "completely unrelated phrase", "Goodbye friend"],
            [word("Hello", 0, 0.4), word("there", 0.4, 0.8), word("Goodbye", 2, 2.4), word("friend", 2.4, 3)],
        )
        self.assertEqual([cue.text for cue in result.cues], ["Hello there", "Goodbye friend"])
        self.assertEqual(result.cues[1].start_sec, 2)
        self.assertEqual([item.text for item in result.unmatched], ["completely unrelated phrase"])
        self.assertLess(result.unmatched[0].similarity, 0.8)

    def test_filler_before_a_line_is_skipped(self) -> None:
        result = align_lyrics(["Hello there"], [word("um", 0, 0.2), word("uh", 0.2, 0.4), word("Hello", 0.5, 0.9), word("there", 0.9, 1.3)])
        self.assertEqual((result.cues[0].start_sec, result.cues[0].end_sec), (0.5, 1.3))

    def test_section_tags_and_punctuation_do_not_change_the_line(self) -> None:
        self.assertEqual(lyric_lines("[Verse]\nHello, there!\n\n[Chorus]\nGoodbye friend"), ["Hello, there!", "Goodbye friend"])
        result = align_lyrics(lyric_lines("[Verse]\nHello, there!"), [word("hello", 1, 1.4), word("there", 1.4, 1.8)])
        self.assertEqual(result.cues[0].text, "Hello, there!")
        self.assertEqual(result.cues[0].start_sec, 1)

    def test_whisper_json_uses_word_tokens_when_they_have_times(self) -> None:
        words = words_from_whisper_json({"transcription": [{
            "offsets": {"from": 0, "to": 1800},
            "text": " Hello there",
            "tokens": [
                {"text": "[_BEG_]", "id": 1},
                {"text": " Hello", "offsets": {"from": 0, "to": 400}},
                {"text": " there", "offsets": {"from": 400, "to": 900}},
            ],
        }]})
        self.assertEqual([(item.text, item.start_sec, item.end_sec) for item in words], [("Hello", 0.0, 0.4), ("there", 0.4, 0.9)])

    def test_segment_offsets_are_used_when_tokens_have_no_times(self) -> None:
        words = words_from_whisper_json({"transcription": [
            {"offsets": {"from": 0, "to": 400}, "text": " Hello"},
            {"timestamps": {"from": "00:00:00,400", "to": "00:00:00,900"}, "text": "there"},
        ]})
        self.assertEqual([(item.text, item.start_sec, item.end_sec) for item in words], [("Hello", 0.0, 0.4), ("there", 0.4, 0.9)])

    def test_matched_lines_replace_lyric_captions_and_keep_titles(self) -> None:
        title = VideoOverlay(id="a" * 32, kind="title", text="Title", start_sec=0, end_sec=2)
        old = VideoOverlay(id="b" * 32, kind="lyric", text="Old line", start_sec=0, end_sec=1)
        overlays, report = propose_lyric_overlays(
            [title, old], "Hello there\nno match here",
            [word("Hello", 0.2, 0.5), word("there", 0.5, 1.0)], 8, "vocal", lambda: "c" * 32,
        )
        self.assertEqual([(item.kind, item.text, item.start_sec, item.end_sec) for item in overlays], [
            ("title", "Title", 0, 2),
            ("lyric", "Hello there", 0.2, 1.0),
        ])
        self.assertEqual(report.source, "vocal")
        self.assertEqual([line.matched for line in report.lines], [True, False])
        self.assertIsNone(report.lines[1].start_sec)

    def test_no_match_leaves_existing_lyric_captions_in_place(self) -> None:
        old = VideoOverlay(id="b" * 32, kind="lyric", text="Kept", start_sec=0, end_sec=1)
        overlays, report = propose_lyric_overlays([old], "nothing like this", [word("Hello", 0, 0.4)], 4, "mix", lambda: "c" * 32)
        self.assertEqual(overlays, [old])
        self.assertFalse(report.lines[0].matched)

    def test_a_saved_project_without_timing_still_loads(self) -> None:
        project = VideoProject(id="d" * 32, revision=1, track_title="Song", name="Video", duration_sec=4,
            source_fingerprint="a" * 64, created_at="t", updated_at="t")
        self.assertIsNone(project.lyric_timing)
        self.assertIsNone(VideoProject.model_validate_json(project.model_dump_json()).lyric_timing)

    def test_lines_past_the_song_are_not_added(self) -> None:
        overlays, report = propose_lyric_overlays(
            [], "Hello there", [word("Hello", 9, 9.4), word("there", 9.4, 9.8)], 4, "mix", lambda: "c" * 32,
        )
        self.assertEqual(overlays, [])
        self.assertFalse(report.lines[0].matched)
