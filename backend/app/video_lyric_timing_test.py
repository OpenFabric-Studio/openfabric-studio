"""Lyric timing uses the local whisper.cpp binary and saves only matched lines."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


class LyricTimingTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "OPENFABRIC_CONFIG": str(root / "config.json"), "OPENFABRIC_DATA_DIR": str(root / "library"),
            "OPENFABRIC_MODULE_ROOT": str(root / "modules"), "SEED_VC_DIR": str(root / "seed-vc"),
        }))

    def test_an_existing_vocal_stem_is_preferred_over_the_mix(self) -> None:
        from app.video_lyric_timing import timing_audio
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mix = root / "mix.wav"
            vocal = root / "vocals.wav"
            mix.write_bytes(b"mix")
            vocal.write_bytes(b"vocal")
            chosen, source = timing_audio({"audio_path": str(mix), "stems_json": json.dumps({"vocals": str(vocal)})})
            self.assertEqual((chosen, source), (vocal.resolve(), "vocal"))
            chosen, source = timing_audio({"audio_path": str(mix), "stems_json": None})
            self.assertEqual((chosen, source), (mix.resolve(), "mix"))

    def test_sqlite_rows_and_unusable_stem_metadata_fall_back_to_the_mix(self) -> None:
        from app.video_lyric_timing import timing_audio
        with tempfile.TemporaryDirectory() as temporary, sqlite3.connect(":memory:") as connection:
            mix = Path(temporary) / "mix.wav"
            mix.write_bytes(b"mix")
            connection.row_factory = sqlite3.Row
            for raw in (None, "{", "[]", '{"vocals": 12}', json.dumps({"vocals": "\0"})):
                with self.subTest(stems=raw):
                    row = connection.execute("SELECT ? AS audio_path, ? AS stems_json", (str(mix), raw)).fetchone()
                    self.assertEqual(timing_audio(row), (mix.resolve(), "mix"))

    def test_invalid_mix_paths_return_a_stable_error(self) -> None:
        from app.video_lyric_timing import timing_audio
        from app.video_projects import VideoProjectError
        for raw in (None, 12, "", "\0"):
            with self.subTest(path=raw):
                with self.assertRaises(VideoProjectError) as error:
                    timing_audio({"audio_path": raw})
                self.assertEqual(error.exception.code, "track_missing")

    def test_failed_commands_do_not_expose_their_diagnostics(self) -> None:
        from app.video_lyric_timing import _run
        from app.video_projects import VideoProjectError
        with self.assertLogs("app.video_lyric_timing", level="WARNING"), self.assertRaises(VideoProjectError) as error:
            asyncio.run(_run([sys.executable, "-c", "import sys;print('private diagnostic',file=sys.stderr);sys.exit(7)"], 5))
        self.assertEqual(str(error.exception), "lyric_timing_failed")

    def test_oversized_command_diagnostics_fail_without_deadlock(self) -> None:
        from app.video_lyric_timing import _run
        from app.video_projects import VideoProjectError
        with self.assertRaises(VideoProjectError) as error:
            asyncio.run(_run([sys.executable, "-c", "import sys;sys.stderr.buffer.write(b'x' * (2 * 1024**2))"], 5))
        self.assertEqual(error.exception.code, "lyric_timing_failed")

    @unittest.skipIf(sys.platform == "win32", "POSIX descendant status fixture")
    def test_cancellation_reaps_the_command_and_its_descendants(self) -> None:
        asyncio.run(self._assert_command_tree_stops(cancel=True))

    @unittest.skipIf(sys.platform == "win32", "POSIX descendant status fixture")
    def test_timeout_reaps_the_command_and_its_descendants(self) -> None:
        asyncio.run(self._assert_command_tree_stops(cancel=False))

    async def _assert_command_tree_stops(self, *, cancel: bool) -> None:
        from app.job_lifecycle import kill_process_tree
        from app.video_lyric_timing import _run
        from app.video_projects import VideoProjectError
        with tempfile.TemporaryDirectory() as temporary:
            pidfile = Path(temporary) / "child.pid"
            script = (
                "import subprocess,sys,time;from pathlib import Path;"
                "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
                "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);"
                f"Path({str(pidfile)!r}).write_text(str(child.pid));time.sleep(60)"
            )
            processes: list[asyncio.subprocess.Process] = []
            original_spawn = asyncio.create_subprocess_exec

            async def capture(
                *argv: str, stdin: int | None = None, stdout: int | None = None,
                stderr: int | None = None, start_new_session: bool = False,
                env: Mapping[str, str] | None = None,
            ) -> asyncio.subprocess.Process:
                self.assertTrue(start_new_session, "Lyric commands must own an isolated process group")
                proc = await original_spawn(*argv, stdin=stdin, stdout=stdout, stderr=stderr,
                    start_new_session=start_new_session, env=env)
                processes.append(proc)
                return proc

            task: asyncio.Task[None] | None = None
            with patch("asyncio.create_subprocess_exec", side_effect=capture):
                try:
                    task = asyncio.create_task(_run([sys.executable, "-c", script], 60 if cancel else 1))
                    async with asyncio.timeout(5):
                        while not pidfile.is_file():
                            await asyncio.sleep(0.01)
                    if cancel:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                    else:
                        with self.assertRaises(VideoProjectError) as error:
                            await task
                        self.assertEqual(error.exception.code, "lyric_timing_timeout")
                    self.assertIsNotNone(processes[0].returncode)
                    try:
                        async with asyncio.timeout(3):
                            while True:
                                status = subprocess.run(["ps", "-p", pidfile.read_text(), "-o", "stat="],
                                    capture_output=True, text=True, check=False).stdout.strip()
                                if not status or status.startswith("Z"):
                                    break
                                await asyncio.sleep(0.02)
                    except TimeoutError:
                        self.fail("Lyric command descendant survived cleanup")
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    for proc in processes:
                        await kill_process_tree(proc)
                        if proc.stdin is not None:
                            proc.stdin.close()

    def test_whisper_command_asks_for_one_word_per_segment(self) -> None:
        from app.video_lyric_timing import whisper_command
        command = whisper_command("/bin/whisper-cli", Path("/models/ggml.bin"), Path("/tmp/in.wav"), Path("/tmp/out"))
        self.assertEqual(command[:5], ["/bin/whisper-cli", "-m", "/models/ggml.bin", "-f", "/tmp/in.wav"])
        self.assertIn("-oj", command)
        self.assertIn("-sow", command)
        self.assertEqual(command[command.index("-ml") + 1], "1")
        self.assertEqual(command[command.index("-l") + 1], "auto")
        self.assertNotIn("-tr", command)

    def test_transcribe_reads_the_json_whisper_writes(self) -> None:
        from app.video_lyric_timing import transcribe_words
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ffmpeg = root / "ffmpeg"
            ffmpeg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            ffmpeg.chmod(ffmpeg.stat().st_mode | stat.S_IEXEC)
            binary = root / "whisper-cli"
            binary.write_text(
                "#!/bin/sh\n"
                "out=''\n"
                "while [ $# -gt 0 ]; do\n"
                "  if [ \"$1\" = \"-of\" ]; then out=\"$2\"; shift 2; continue; fi\n"
                "  shift\n"
                "done\n"
                "printf '%s\\n' '{\"transcription\":[{\"offsets\":{\"from\":0,\"to\":400},\"text\":\" Hello\"}]}' > \"$out.json\"\n",
                encoding="utf-8",
            )
            binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
            model = root / "model.bin"
            model.write_bytes(b"model")
            audio = root / "song.wav"
            audio.write_bytes(b"audio")
            with patch.dict(os.environ, {"REFERENCE_WHISPER_BIN": str(binary), "REFERENCE_WHISPER_MODEL": str(model)}), \
                    patch("app.video_lyric_timing.tool", return_value=str(ffmpeg)):
                words = asyncio.run(transcribe_words(audio, timeout=5))
            self.assertEqual([(item.text, item.start_sec, item.end_sec) for item in words], [("Hello", 0.0, 0.4)])

    def test_route_saves_matched_lines_and_reports_the_weak_ones(self) -> None:
        from app import video_projects as store
        from app.api.routes_videos import router
        from app.video_lyric_align import TimedWord
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            audio = root / "song.wav"
            audio.write_bytes(b"song")
            app = FastAPI()
            app.include_router(router)
            track = {"id": 1, "title": "Song", "audio_path": str(audio), "duration_ms": 8000,
                "lyrics": "[Verse]\nHello there\nnothing like the audio", "stems_json": None}
            with patch.object(store, "DATA_DIR", root), patch.object(store.db, "get_track", return_value=track), \
                    patch("app.video_jobs._probe_duration", new=AsyncMock(return_value=8)), TestClient(app) as client:
                created = client.post("/api/videos/projects", json={"track_id": 1})
                self.assertEqual(created.status_code, 200, created.text)
                project = created.json()
                titled = client.patch(f"/api/videos/projects/{project['id']}", json={
                    "revision": project["revision"],
                    "overlays": [{"id": "a" * 32, "kind": "title", "text": "Title", "start_sec": 0, "end_sec": 1}],
                })
                self.assertEqual(titled.status_code, 200, titled.text)
                project = titled.json()
                words = [TimedWord("Hello", 0.2, 0.6), TimedWord("there", 0.6, 1.1)]
                with patch("app.video_lyric_timing.transcribe_words", new=AsyncMock(return_value=words)):
                    timed = client.post(f"/api/videos/projects/{project['id']}/align-lyrics", json={"revision": project["revision"]})
                self.assertEqual(timed.status_code, 200, timed.text)
                body = timed.json()
                self.assertEqual([(item["kind"], item["text"]) for item in body["overlays"]], [("title", "Title"), ("lyric", "Hello there")])
                self.assertEqual(body["overlays"][1]["start_sec"], 0.2)
                self.assertEqual([line["matched"] for line in body["lyric_timing"]["lines"]], [True, False])
                self.assertEqual(body["lyric_timing"]["source"], "mix")
                with patch("app.video_lyric_timing.whisper_tools", return_value=(None, None)):
                    missing = client.post(f"/api/videos/projects/{project['id']}/align-lyrics", json={"revision": body["revision"]})
                self.assertEqual(missing.status_code, 400, missing.text)
                self.assertEqual(missing.json()["detail"], "whisper_missing")

    def test_new_lyric_timings_invalidate_motion_approval_and_previous_video(self) -> None:
        from app import video_projects as store
        from app.api.routes_videos import router
        from app.video_contracts import MotionApproval, MotionPreviewRecord, VideoProject
        from app.video_lyric_align import TimedWord
        from app.video_motion import template_fingerprint
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            audio = root / 'song.wav'
            audio.write_bytes(b'song')
            application = FastAPI()
            application.include_router(router)
            track = {'id': 1, 'title': 'Song', 'audio_path': str(audio), 'duration_ms': 8000,
                'lyrics': 'Hello there', 'stems_json': None}
            with patch.object(store, 'DATA_DIR', root), patch.object(store.db, 'get_track', return_value=track), \
                    patch('app.video_jobs._probe_duration', new=AsyncMock(return_value=8)), TestClient(application) as client:
                response = client.post('/api/videos/projects', json={'track_id': 1})
                self.assertEqual(response.status_code, 200, response.text)
                created = VideoProject.model_validate_json(response.content)

                def approve(document: store.StoredVideoProject) -> None:
                    project = document.project
                    project.mode = 'motion'
                    fingerprint = template_fingerprint(document)
                    project.motion_preview = MotionPreviewRecord(fingerprint=fingerprint, start_sec=0,
                        duration_sec=4, sha256='a' * 64, file_url='/old-proof.mp4')
                    project.motion_approval = MotionApproval(fingerprint=fingerprint, preview_start_sec=0,
                        preview_duration_sec=4, approved_at='2026-11-03')
                    project.file_url = '/old-video.mp4'
                    project.poster_url = '/old-poster.jpg'

                approved = store.mutate(created.id, approve, revision=created.revision)
                with patch('app.video_lyric_timing.transcribe_words', new=AsyncMock(return_value=[
                        TimedWord('Hello', 0.2, 0.6), TimedWord('there', 0.6, 1.1)])):
                    result = client.post(f'/api/videos/projects/{approved.id}/align-lyrics', json={'revision': approved.revision})
                self.assertEqual(result.status_code, 200, result.text)
                timed = VideoProject.model_validate_json(result.content)
                self.assertIsNone(timed.motion_preview)
                self.assertIsNone(timed.motion_approval)
                self.assertEqual((timed.file_url, timed.poster_url), ('', ''))
                self.assertEqual(timed.overlays[0].text, 'Hello there')
