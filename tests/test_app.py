import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


DETAIL = {
    "id": "rec_123456789",
    "title": "Quarterly Planning",
    "recording_at": "2026-12-11T18:30:00Z",
    "created_at": "2026-12-11T19:00:00Z",
    "updated_at": "2026-12-11T19:05:00Z",
    "duration": 125,
    "folder_id": "folder-work",
    "tags": [{"id": "tag-1", "name": "work"}],
    "speakers": {"speaker_1": {"speakerId": "speaker_1", "name": "Alex"}},
    "transcript": {
        "segments": [
            {
                "start": 0,
                "end": 4.5,
                "speaker": "speaker_1",
                "speakerName": "Alex",
                "text": "We agreed to ship the archive.",
            },
            {
                "start": 5,
                "end": 9,
                "speaker": "speaker_2",
                "speakerName": "Mina",
                "text": "I will review the folders.",
            },
        ]
    },
    "summarizations": {
        "summary-uuid": {
            "v2": {
                "summary": {"markdown": "## Decisions\n\n- Keep local copies forever."},
                "actionItems": {
                    "items": [
                        {"id": "a1", "task": "Review folders", "assignee": "Mina", "completed": False}
                    ]
                },
                "mindMap": {
                    "type": "mind_map",
                    "nodes": [
                        {"node_id": "root", "parent_node_id": "", "title": "Quarterly Planning", "color": "#ea580c"},
                        {"node_id": "decisions", "parent_node_id": "root", "title": "Decisions", "color": "#2563eb"},
                        {"node_id": "keep", "parent_node_id": "decisions", "title": "Keep local copies", "color": "#16a34a"},
                    ],
                },
            }
        }
    },
}


class FakeClient:
    def __init__(self, detail, folders=None, list_includes_folder_id=True):
        self.detail = detail
        self.folders = folders or [{"id": "folder-work", "name": "Work"}]
        self.list_includes_folder_id = list_includes_folder_id

    def optional_list(self, path):
        if path.endswith("/folders"):
            return list(self.folders)
        return []

    def list_all_recordings(self):
        item = {
            "id": self.detail["id"],
            "title": self.detail["title"],
            "updated_at": self.detail["updated_at"],
        }
        if self.list_includes_folder_id:
            item["folder_id"] = self.detail.get("folder_id")
        return [item]

    def get_recording(self, recording_id):
        return dict(self.detail)

    def get_audio_url(self, recording_id):
        return "https://example.invalid/audio.mp3?signature=secret"


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"success": true, "data": []}'


class PocketArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "PocketArchive"
        self.old_env = os.environ.get("POCKET_ARCHIVE_HOME")
        os.environ["POCKET_ARCHIVE_HOME"] = str(self.root)
        self.old_config_path = server.CONFIG_PATH
        server.CONFIG_PATH = Path(self.tmp.name) / "config.json"
        self.old_download = server.download_audio

        def fake_download(url, destination_without_ext):
            destination = destination_without_ext.with_suffix(".mp3")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"fake mp3 bytes")
            return destination

        server.download_audio = fake_download

    def tearDown(self):
        server.download_audio = self.old_download
        server.CONFIG_PATH = self.old_config_path
        if self.old_env is None:
            os.environ.pop("POCKET_ARCHIVE_HOME", None)
        else:
            os.environ["POCKET_ARCHIVE_HOME"] = self.old_env
        self.tmp.cleanup()

    def test_sync_saves_folder_files_and_preserves_local_state(self):
        result = server.sync_recordings(client=FakeClient(DETAIL))
        self.assertEqual(result["downloaded"], 1)
        records = server.scan_recordings(self.root)
        self.assertEqual(len(records), 1)
        record = records[0]
        record_dir = Path(record["_dir"])
        self.assertEqual(record["local_folder"], "Work")
        self.assertTrue((record_dir / "audio.mp3").exists())
        self.assertIn("Keep local copies", (record_dir / "summary.md").read_text())
        self.assertIn("We agreed", (record_dir / "transcript.txt").read_text())
        self.assertNotIn("signature=secret", (record_dir / "pocket.json").read_text())

        updated = server.update_record(
            record,
            {
                "favorite": True,
                "notes": "My private note",
                "action_completed": {"a1": True},
                "local_tags": "important, follow-up",
            },
            self.root,
        )
        self.assertTrue(updated["favorite"])

        expired_detail = dict(DETAIL)
        expired_detail["updated_at"] = "2027-01-15T00:00:00Z"
        expired_detail["summarizations"] = None
        expired_detail["transcript"] = None
        result = server.sync_recordings(client=FakeClient(expired_detail), full_refresh=True)
        self.assertEqual(result["updated"], 1)
        preserved = server.find_record(DETAIL["id"], self.root)
        preserved_dir = Path(preserved["_dir"])
        self.assertIn("Keep local copies", (preserved_dir / "summary.md").read_text())
        self.assertIn("We agreed", (preserved_dir / "transcript.txt").read_text())
        self.assertEqual((preserved_dir / "notes.md").read_text(), "My private note")
        self.assertTrue(preserved["favorite"])
        self.assertTrue(preserved["action_items"][0]["local_completed"])
        self.assertFalse(preserved["remote_summary_available"])

    def test_sync_creates_empty_pocket_folders_and_follows_moves(self):
        server.sync_recordings(client=FakeClient(DETAIL))
        moved_detail = dict(DETAIL, folder_id="folder-new")
        result = server.sync_recordings(
            client=FakeClient(
                moved_detail,
                folders=[
                    {"id": "folder-work", "name": "Work"},
                    {"id": "folder-new", "name": "New Folder"},
                    {"id": "folder-empty", "name": "Empty Folder"},
                ],
                list_includes_folder_id=False,
            )
        )
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["skipped"], 0)
        self.assertTrue((self.root / "Empty Folder").is_dir())
        records = server.scan_recordings(self.root)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["local_folder"], "New Folder")
        self.assertEqual(records[0]["pocket_folder"], "New Folder")
        self.assertIn("/New Folder/", records[0]["_dir"])
        folder_names = {folder["name"] for folder in server.list_local_folders(self.root, records)}
        self.assertIn("Empty Folder", folder_names)
        self.assertIn("New Folder", folder_names)

    def test_unavailable_audio_is_a_warning_not_an_error(self):
        class NoAudioClient(FakeClient):
            def get_audio_url(self, recording_id):
                raise server.PocketAPIError("recording audio not available", 404)

        result = server.sync_recordings(client=NoAudioClient(DETAIL))
        self.assertEqual(result["downloaded"], 1)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["warnings"]), 1)
        records = server.scan_recordings(self.root)
        self.assertTrue(records[0]["audio_unavailable"])
        self.assertFalse(records[0]["has_audio"])
        self.assertTrue(records[0]["has_summary"])
        self.assertTrue(records[0]["has_transcript"])

    def test_compress_audio_file_to_mono_aac(self):
        if not server.audio_compressor():
            self.skipTest("no audio compressor available")
        source = Path(self.tmp.name) / "audio.wav"
        server.subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                "-i", "sine=frequency=440:duration=3", "-ac", "2", "-ar", "44100",
                str(source),
            ],
            check=True,
        )
        compressed, info = server.compress_audio_file(source, 32)
        self.assertEqual(compressed.suffix, ".m4a")
        self.assertTrue(info["audio_compressed"])
        self.assertLess(info["audio_bytes"], info["audio_original_bytes"])
        self.assertFalse(source.exists())

    def test_https_requests_use_verified_context(self):
        captured = {}
        original_urlopen = server.urllib.request.urlopen

        def fake_urlopen(request, timeout=None, context=None):
            captured["timeout"] = timeout
            captured["context"] = context
            return FakeResponse()

        server.urllib.request.urlopen = fake_urlopen
        try:
            client = server.PocketClient("pk_example")
            self.assertEqual(client.request_json("/public/recordings"), {"success": True, "data": []})
        finally:
            server.urllib.request.urlopen = original_urlopen
        self.assertIsNotNone(captured["context"])
        self.assertEqual(captured["context"].verify_mode, server.ssl.CERT_REQUIRED)
        self.assertTrue(captured["context"].check_hostname)

    def test_move_and_import(self):
        server.sync_recordings(client=FakeClient(DETAIL))
        record = server.find_record(DETAIL["id"], self.root)
        moved = server.update_record(record, {"local_folder": "Clients"}, self.root)
        self.assertEqual(moved["local_folder"], "Clients")
        self.assertIn("Clients", moved["_relative_dir"])

        imported = server.import_recording(
            self.root,
            {
                "title": "Manual Export",
                "recording_at": "2026-12-10T10:00",
                "local_folder": "Imports",
                "summary": "Imported summary",
                "transcript": "Imported transcript",
                "tags": "manual",
            },
            {"audio": ("meeting.m4a", b"audio", "audio/mp4")},
        )
        self.assertTrue(imported["has_audio"])
        self.assertTrue(imported["has_summary"])
        self.assertTrue(imported["has_transcript"])
        metadata = json.loads((Path(imported["_dir"]) / "metadata.json").read_text())
        self.assertEqual(metadata["source"], "import")

    def test_mind_map_and_google_doc_sync(self):
        server.sync_recordings(client=FakeClient(DETAIL))
        record = server.find_record(DETAIL["id"], self.root)
        public = server.public_record(record, self.root, include_content=True)
        self.assertTrue(public["has_mind_map"])
        self.assertEqual(public["mind_map"]["nodes"][1]["title"], "Decisions")
        self.assertIn("Keep local copies", server.mind_map_outline_html(public["mind_map"]))

        class FakeDrive:
            def __init__(self):
                self.paths = []
                self.uploads = []

            def ensure_folder_path(self, parts):
                self.paths.append(parts)
                return "folder-123"

            def upload_google_doc(self, **kwargs):
                self.uploads.append(kwargs)
                return {
                    "id": "doc-123",
                    "webViewLink": "https://docs.google.com/document/d/doc-123/edit",
                    "parents": [kwargs["parent_id"]],
                }

        drive = FakeDrive()
        updated = server.sync_recording_to_google(record, self.root, drive, force=True)
        self.assertEqual(drive.paths[0][1:], ["Work", "2026", "2026-12"])
        self.assertIn("Keep local copies forever", drive.uploads[0]["html_body"])
        self.assertIn("Mind map", drive.uploads[0]["html_body"])
        self.assertEqual(updated["google_doc_id"], "doc-123")
        skipped = server.sync_recording_to_google(updated, self.root, drive)
        self.assertTrue(skipped["_google_skipped"])
        self.assertEqual(len(drive.uploads), 1)


if __name__ == "__main__":
    unittest.main()
