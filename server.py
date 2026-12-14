#!/usr/bin/env python3
"""Pocket Archive — a local-first library for Pocket (HeyPocket) recordings.

Runs entirely on your own computer with Python's standard library only.
It syncs recordings, summaries, transcripts, action items, and audio from
Pocket's official public API into ordinary folders you own and can back up.
Local copies are never deleted just because Pocket later expires, hides, or
removes the cloud copy.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_NAME = "Pocket Archive"
VERSION = "1.2.4"
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
CONFIG_PATH = Path(os.environ.get("POCKET_ARCHIVE_CONFIG", APP_DIR / "config.json")).expanduser()
API_BASE = "https://public.heypocketai.com/api/v1"
DEFAULT_ARCHIVE = "~/PocketArchive"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766

CONFIG_LOCK = threading.RLock()
SYNC_LOCK = threading.RLock()
SYNC_STATE: dict[str, Any] = {
    "running": False,
    "phase": "idle",
    "current": 0,
    "total": 0,
    "downloaded": 0,
    "updated": 0,
    "skipped": 0,
    "errors": [],
    "warnings": [],
    "started_at": None,
    "finished_at": None,
    "message": "Not synced yet in this session.",
}

COMPRESSION_STATE: dict[str, Any] = {
    "running": False,
    "current": 0,
    "total": 0,
    "compressed": 0,
    "skipped": 0,
    "saved_bytes": 0,
    "errors": [],
    "message": "Existing audio has not been compressed in this session.",
}

_HTTPS_CONTEXT: ssl.SSLContext | None = None
_HTTPS_CONTEXT_SOURCE = ""


def https_context() -> ssl.SSLContext:
    """Return a verified HTTPS context even when Mac Python lacks a CA bundle.

    Some macOS Python installations cannot find root certificates through
    urllib's defaults. Prefer an explicitly configured bundle, then certifi
    when it is already installed, then the operating system's CA bundle.
    Verification is never disabled: Pocket requests carry an API key, and
    audio URLs are signed.
    """
    global _HTTPS_CONTEXT, _HTTPS_CONTEXT_SOURCE
    if _HTTPS_CONTEXT is not None:
        return _HTTPS_CONTEXT

    candidates: list[tuple[str, str]] = []
    if os.environ.get("SSL_CERT_FILE"):
        candidates.append(("SSL_CERT_FILE", os.environ["SSL_CERT_FILE"]))
    try:
        import certifi  # type: ignore

        candidates.append(("certifi", certifi.where()))
    except Exception:
        pass
    candidates.extend(
        [
            ("macOS system CA bundle", "/etc/ssl/cert.pem"),
            ("Homebrew OpenSSL CA bundle", "/opt/homebrew/etc/openssl@3/cert.pem"),
            ("Homebrew OpenSSL CA bundle", "/usr/local/etc/openssl@3/cert.pem"),
            ("Homebrew CA bundle", "/opt/homebrew/etc/ca-certificates/cert.pem"),
            ("Homebrew CA bundle", "/usr/local/etc/ca-certificates/cert.pem"),
            ("Linux system CA bundle", "/etc/ssl/certs/ca-certificates.crt"),
        ]
    )

    seen: set[str] = set()
    for source, path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        if not Path(path).is_file():
            continue
        try:
            _HTTPS_CONTEXT = ssl.create_default_context(cafile=path)
            _HTTPS_CONTEXT_SOURCE = source
            return _HTTPS_CONTEXT
        except Exception:
            continue

    _HTTPS_CONTEXT = ssl.create_default_context()
    _HTTPS_CONTEXT_SOURCE = "Python default CA bundle"
    return _HTTPS_CONTEXT


def local_network_ip() -> str | None:
    """Best-effort LAN IPv4 address for display in Settings/startup."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def default_config() -> dict[str, Any]:
    return {
        "api_key": "",
        "archive_path": DEFAULT_ARCHIVE,
        "auto_sync_minutes": 0,
        "download_audio": True,
        "compress_audio": True,
        "audio_bitrate_kbps": 32,
        "host": DEFAULT_HOST,
        "port": DEFAULT_PORT,
        "last_sync_at": None,
        "last_sync_result": None,
        "google": {},
    }


def load_config() -> dict[str, Any]:
    cfg = default_config()
    try:
        if CONFIG_PATH.exists():
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update({k: v for k, v in loaded.items() if k in cfg})
    except Exception:
        # A damaged config should not prevent the library from opening.
        pass
    # Environment overrides are handy for testing and headless launches.
    if os.environ.get("POCKET_ARCHIVE_HOME"):
        cfg["archive_path"] = os.environ["POCKET_ARCHIVE_HOME"]
    if os.environ.get("HEYPOCKET_API_KEY"):
        cfg["api_key"] = os.environ["HEYPOCKET_API_KEY"]
    if os.environ.get("POCKET_ARCHIVE_HOST"):
        cfg["host"] = os.environ["POCKET_ARCHIVE_HOST"]
    if os.environ.get("POCKET_ARCHIVE_PORT"):
        try:
            cfg["port"] = int(os.environ["POCKET_ARCHIVE_PORT"])
        except ValueError:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    # Do not persist values that came only from environment overrides. In
    # particular, a key supplied through HEYPOCKET_API_KEY should not be
    # copied into config.json merely because a sync updated its timestamp.
    stored = dict(cfg)
    if os.environ.get("HEYPOCKET_API_KEY") and stored.get("api_key") == os.environ["HEYPOCKET_API_KEY"]:
        stored["api_key"] = ""
    if os.environ.get("POCKET_ARCHIVE_HOME") and stored.get("archive_path") == os.environ["POCKET_ARCHIVE_HOME"]:
        stored["archive_path"] = DEFAULT_ARCHIVE
    if os.environ.get("POCKET_ARCHIVE_HOST") and stored.get("host") == os.environ["POCKET_ARCHIVE_HOST"]:
        stored["host"] = DEFAULT_HOST
    if os.environ.get("POCKET_ARCHIVE_PORT"):
        try:
            if int(stored.get("port") or 0) == int(os.environ["POCKET_ARCHIVE_PORT"]):
                stored["port"] = DEFAULT_PORT
        except ValueError:
            pass
    with CONFIG_LOCK:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(CONFIG_PATH)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass


def archive_root(cfg: dict[str, Any] | None = None) -> Path:
    cfg = cfg or load_config()
    root = Path(str(cfg.get("archive_path") or DEFAULT_ARCHIVE)).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return root


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path, fallback: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return fallback


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        # Accept seconds or milliseconds since epoch.
        ts = float(value)
        if ts > 10_000_000_000:
            ts /= 1000
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def iso_or_none(value: Any) -> str | None:
    dt = parse_datetime(value)
    if not dt:
        return str(value) if value else None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def slugify(text: str, max_len: int = 72) -> str:
    text = re.sub(r"[^A-Za-z0-9]+", "-", (text or "recording").strip()).strip("-").lower()
    return (text[:max_len].strip("-") or "recording")


def safe_folder_name(name: Any, fallback: str = "Inbox") -> str:
    text = str(name or "").strip()
    text = text.replace("/", "-").replace("\\", "-").replace("\0", "")
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text or text in {".", ".."} or text.startswith("."):
        return fallback
    return text[:80]


def short_id(recording_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", str(recording_id))
    return (clean[-8:] or hashlib.sha1(str(recording_id).encode()).hexdigest()[:8]).lower()


def format_timestamp(seconds: Any) -> str:
    try:
        total = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def scrub_signed_urls(value: Any) -> Any:
    """Remove expiring download URLs before saving Pocket's raw response."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            lk = str(key).lower()
            if isinstance(item, str) and item.startswith(("http://", "https://")) and any(
                token in lk for token in ("audio", "download", "signed", "presigned", "upload")
            ):
                continue
            out[key] = scrub_signed_urls(item)
        return out
    if isinstance(value, list):
        return [scrub_signed_urls(item) for item in value]
    return value


class PocketAPIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class PocketClient:
    def __init__(self, api_key: str, base_url: str = API_BASE, timeout: int = 60):
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if not self.api_key:
            raise PocketAPIError("Add your Pocket API key in Settings first.")
        if not self.api_key.startswith("pk_"):
            raise PocketAPIError("That does not look like a Pocket API key. Pocket keys start with pk_.")

    def request_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        last_error: Exception | None = None
        for attempt in range(4):
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                    "User-Agent": f"PocketArchive/{VERSION}",
                },
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout, context=https_context()) as resp:
                    body = resp.read()
                if not body:
                    return {}
                return json.loads(body.decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    raw = exc.read().decode("utf-8", errors="replace")
                    parsed = json.loads(raw) if raw else {}
                    detail = str(parsed.get("error") or parsed.get("message") or "")[:300]
                except Exception:
                    detail = ""
                if exc.code in (401, 403):
                    raise PocketAPIError(
                        detail or "Pocket rejected the API key. Check that it is a read-capable personal key and has not been revoked.",
                        exc.code,
                    ) from exc
                if exc.code == 404:
                    raise PocketAPIError(detail or "Pocket could not find that item.", exc.code) from exc
                if exc.code == 429 or exc.code >= 500:
                    last_error = PocketAPIError(detail or f"Pocket returned HTTP {exc.code}.", exc.code)
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    try:
                        delay = min(30, max(1, float(retry_after))) if retry_after else min(20, 2 ** attempt)
                    except ValueError:
                        delay = min(20, 2 ** attempt)
                    if attempt < 3:
                        time.sleep(delay)
                        continue
                raise PocketAPIError(detail or f"Pocket returned HTTP {exc.code}.", exc.code) from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                    raise PocketAPIError(
                        "Python on this Mac could not verify Pocket's HTTPS certificate because its CA certificate bundle is missing. "
                        "Install certifi with `python3 -m pip install --user certifi`, restart Pocket Archive, and test again. "
                        "Pocket Archive will not send your API key over an unverified connection."
                    ) from exc
                last_error = exc
                if attempt < 3:
                    time.sleep(min(10, 2 ** attempt))
                    continue
        raise PocketAPIError(f"Could not reach Pocket: {last_error}")

    @staticmethod
    def unwrap(payload: Any) -> Any:
        if isinstance(payload, dict) and "data" in payload:
            if payload.get("success") is False:
                raise PocketAPIError(str(payload.get("error") or "Pocket returned an error."))
            return payload.get("data")
        return payload

    def list_recordings_page(self, page: int = 1, limit: int = 100) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        payload = self.request_json("/public/recordings", {"page": page, "limit": limit})
        data = self.unwrap(payload)
        pagination = payload.get("pagination") if isinstance(payload, dict) else {}
        if isinstance(data, dict):
            items = data.get("recordings") or data.get("items") or []
        else:
            items = data or []
        return [x for x in items if isinstance(x, dict)], pagination or {}

    def list_all_recordings(self) -> list[dict[str, Any]]:
        recordings: list[dict[str, Any]] = []
        page = 1
        while page <= 1000:
            items, pagination = self.list_recordings_page(page=page, limit=100)
            recordings.extend(items)
            has_more = pagination.get("has_more")
            total_pages = pagination.get("total_pages")
            if has_more is False:
                break
            if isinstance(total_pages, int) and page >= total_pages:
                break
            if not items or len(items) < 100:
                break
            page += 1
        # De-duplicate while preserving Pocket's order.
        seen: set[str] = set()
        unique = []
        for item in recordings:
            rid = str(item.get("id") or "")
            if rid and rid not in seen:
                seen.add(rid)
                unique.append(item)
        return unique

    def get_recording(self, recording_id: str) -> dict[str, Any]:
        payload = self.request_json(f"/public/recordings/{urllib.parse.quote(recording_id, safe='')}")
        data = self.unwrap(payload)
        if not isinstance(data, dict):
            raise PocketAPIError("Pocket returned an unexpected recording format.")
        return data

    def get_audio_url(self, recording_id: str) -> str | None:
        payload = self.request_json(
            f"/public/recordings/{urllib.parse.quote(recording_id, safe='')}/audio-url",
            {"expires_in": 3600},
        )
        return extract_url(self.unwrap(payload)) or extract_url(payload)

    def optional_list(self, path: str) -> list[dict[str, Any]]:
        try:
            data = self.unwrap(self.request_json(path))
        except PocketAPIError as exc:
            if exc.status in (400, 403, 404):
                return []
            raise
        return flatten_named_items(data)


def extract_url(value: Any) -> str | None:
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return value
    if isinstance(value, dict):
        for key in ("url", "audio_url", "audioUrl", "download_url", "downloadUrl", "signed_url", "signedUrl", "href"):
            found = extract_url(value.get(key))
            if found:
                return found
        for item in value.values():
            found = extract_url(item)
            if found:
                return found
    if isinstance(value, list):
        for item in value:
            found = extract_url(item)
            if found:
                return found
    return None


def flatten_named_items(value: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(value, dict):
        if value.get("id") and (value.get("name") or value.get("title")):
            out.append(value)
        for key in ("data", "items", "folders", "spaces", "children", "tags"):
            if key in value:
                out.extend(flatten_named_items(value[key]))
    elif isinstance(value, list):
        for item in value:
            out.extend(flatten_named_items(item))
    # De-duplicate by id.
    seen = set()
    unique = []
    for item in out:
        ident = str(item.get("id"))
        if ident not in seen:
            seen.add(ident)
            unique.append(item)
    return unique


def first_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        # Summarizations are usually keyed by summarization UUID.
        if any(k in value for k in ("v2", "summary", "actionItems", "action_items")):
            return value
        for item in value.values():
            if isinstance(item, dict):
                return item
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                return item
    return {}


def nested_get(data: Any, *keys: str) -> Any:
    cur = data
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def normalize_tags(raw: Any) -> list[dict[str, Any]]:
    tags = []
    if isinstance(raw, list):
        for tag in raw:
            if isinstance(tag, dict):
                name = str(tag.get("name") or tag.get("title") or "").strip()
                if name:
                    tags.append({"id": str(tag.get("id") or name), "name": name, "color": tag.get("color")})
            elif str(tag).strip():
                tags.append({"id": str(tag), "name": str(tag).strip(), "color": None})
    return tags


def normalize_speakers(raw: Any, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    speakers: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(value, dict):
                sid = str(value.get("speakerId") or value.get("id") or key)
                name = str(value.get("name") or value.get("speakerName") or sid)
            else:
                sid, name = str(key), str(value)
            speakers[sid] = {"id": sid, "name": name}
    elif isinstance(raw, list):
        for value in raw:
            if isinstance(value, dict):
                sid = str(value.get("speakerId") or value.get("id") or value.get("speaker") or "")
                name = str(value.get("name") or value.get("speakerName") or sid)
                if sid:
                    speakers[sid] = {"id": sid, "name": name}
    for seg in segments:
        sid = str(seg.get("speaker") or "")
        name = str(seg.get("speaker_name") or sid)
        if sid and sid not in speakers:
            speakers[sid] = {"id": sid, "name": name}
    return list(speakers.values())


def normalize_segments(detail: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = [
        nested_get(detail, "transcript", "segments"),
        detail.get("transcript") if isinstance(detail.get("transcript"), list) else None,
        nested_get(detail, "transcription", "segments"),
        nested_get(detail, "transcription", "transcription", "segments"),
        detail.get("segments"),
    ]
    raw_segments: list[Any] = []
    for candidate in candidates:
        if isinstance(candidate, list) and candidate:
            raw_segments = candidate
            break
    segments = []
    for raw in raw_segments:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or raw.get("originalText") or raw.get("content") or "").strip()
        if not text:
            continue
        try:
            start = float(raw.get("start") or raw.get("start_time") or raw.get("startTime") or 0)
        except (TypeError, ValueError):
            start = 0
        try:
            end = float(raw.get("end") or raw.get("end_time") or raw.get("endTime") or start)
        except (TypeError, ValueError):
            end = start
        # Some APIs express segment times in milliseconds.
        if start > 100000 or end > 100000:
            start /= 1000
            end /= 1000
        speaker = str(raw.get("speaker") or raw.get("speakerId") or raw.get("speaker_id") or "")
        speaker_name = str(raw.get("speakerName") or raw.get("speaker_name") or speaker or "Speaker")
        segments.append(
            {
                "start": round(start, 3),
                "end": round(end, 3),
                "speaker": speaker,
                "speaker_name": speaker_name,
                "text": text,
            }
        )
    if segments:
        return segments
    # Plain-text transcript fallback.
    plain = (
        nested_get(detail, "transcript", "text")
        or nested_get(detail, "transcription", "transcription", "text")
        or nested_get(detail, "transcription", "text")
        or detail.get("plain_transcript")
        or detail.get("transcript_text")
    )
    if isinstance(plain, str) and plain.strip():
        return [{"start": 0, "end": 0, "speaker": "", "speaker_name": "Transcript", "text": plain.strip()}]
    return []


def normalize_summary(detail: dict[str, Any]) -> tuple[str, list[dict[str, Any]], Any]:
    summ = first_dict(detail.get("summarizations") or detail.get("summarization") or detail.get("summary"))
    body = summ.get("v2") if isinstance(summ.get("v2"), dict) else summ
    summary_obj = body.get("summary") if isinstance(body, dict) else None
    markdown = ""
    if isinstance(summary_obj, dict):
        markdown = str(summary_obj.get("markdown") or summary_obj.get("text") or summary_obj.get("content") or "")
        bullets = summary_obj.get("bulletPoints") or summary_obj.get("bullet_points")
        if not markdown and isinstance(bullets, list):
            markdown = "\n".join(f"- {item}" for item in bullets if str(item).strip())
    elif isinstance(summary_obj, str):
        markdown = summary_obj
    if not markdown:
        markdown = str(
            detail.get("markdown_summary")
            or detail.get("summary_markdown")
            or (detail.get("summary") if isinstance(detail.get("summary"), str) else "")
            or ""
        )

    raw_actions = None
    if isinstance(body, dict):
        raw_actions = body.get("actionItems") or body.get("action_items") or body.get("actions")
    if raw_actions is None:
        raw_actions = detail.get("action_items") or detail.get("actionItems")
    if isinstance(raw_actions, dict):
        raw_actions = raw_actions.get("items") or raw_actions.get("actionItems") or []
    actions = []
    if isinstance(raw_actions, list):
        for index, raw in enumerate(raw_actions):
            if isinstance(raw, dict):
                text = str(raw.get("task") or raw.get("text") or raw.get("title") or raw.get("description") or "").strip()
                if not text:
                    continue
                actions.append(
                    {
                        "id": str(raw.get("id") or f"action-{index + 1}"),
                        "text": text,
                        "assignee": raw.get("assignee") or raw.get("owner") or raw.get("assigned_to"),
                        "due_date": raw.get("dueDate") or raw.get("due_date") or raw.get("due"),
                        "completed": bool(raw.get("completed") or raw.get("done") or raw.get("is_completed")),
                        "priority": raw.get("priority"),
                    }
                )
            elif str(raw).strip():
                actions.append(
                    {"id": f"action-{index + 1}", "text": str(raw).strip(), "assignee": None, "due_date": None, "completed": False, "priority": None}
                )
    mind_map = None
    if isinstance(body, dict):
        mind_map = body.get("mindMap") or body.get("mind_map") or body.get("mindMaps")
    return markdown.strip(), actions, mind_map


def normalize_duration(detail: dict[str, Any], segments: list[dict[str, Any]]) -> float:
    try:
        duration = float(detail.get("duration") or detail.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        duration = 0
    max_segment = max((float(s.get("end") or 0) for s in segments), default=0)
    if duration > 0 and max_segment > 0 and duration > max_segment * 100:
        duration /= 1000
    elif duration > 200000:  # >55 hours is almost certainly milliseconds here.
        duration /= 1000
    return round(duration or max_segment, 3)


def transcript_markdown(title: str, segments: list[dict[str, Any]]) -> str:
    lines = [f"# {title}", "", "## Transcript", ""]
    for seg in segments:
        speaker = seg.get("speaker_name") or seg.get("speaker") or "Speaker"
        lines.append(f"**[{format_timestamp(seg.get('start'))}] {speaker}:** {seg.get('text', '')}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def transcript_text(segments: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[{format_timestamp(seg.get('start'))}] {seg.get('speaker_name') or 'Speaker'}: {seg.get('text', '')}"
        for seg in segments
    ) + ("\n" if segments else "")


def summary_markdown(title: str, recording_at: str | None, markdown: str, actions: list[dict[str, Any]]) -> str:
    lines = [f"# {title}", ""]
    if recording_at:
        lines.extend([f"Recorded: {recording_at}", ""])
    lines.extend(["## Summary", "", markdown.strip(), ""])
    if actions:
        lines.extend(["## Action items", ""])
        for action in actions:
            mark = "x" if action.get("completed") else " "
            suffix = ""
            if action.get("assignee"):
                suffix += f" — {action['assignee']}"
            if action.get("due_date"):
                suffix += f" (due {action['due_date']})"
            lines.append(f"- [{mark}] {action.get('text', '')}{suffix}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def scan_recordings(root: Path | None = None) -> list[dict[str, Any]]:
    root = root or archive_root()
    records = []
    if not root.exists():
        return records
    for metadata_path in root.rglob("metadata.json"):
        # Ignore app-internal temp folders, but include .trash so sync does
        # not resurrect a recording the user deliberately removed locally.
        if ".tmp" in metadata_path.parts:
            continue
        meta = read_json(metadata_path, {})
        if not isinstance(meta, dict) or not meta.get("id"):
            continue
        meta = dict(meta)
        meta["_dir"] = str(metadata_path.parent)
        meta["_metadata_path"] = str(metadata_path)
        try:
            meta["_relative_dir"] = str(metadata_path.parent.relative_to(root))
        except ValueError:
            meta["_relative_dir"] = str(metadata_path.parent)
        records.append(meta)
    records.sort(key=lambda r: str(r.get("recording_at") or r.get("created_at") or ""), reverse=True)
    return records


def public_record(meta: dict[str, Any], root: Path, include_content: bool = False) -> dict[str, Any]:
    record_dir = Path(meta["_dir"])
    files = dict(meta.get("files") or {})
    file_info = {}
    for kind, filename in files.items():
        if not filename:
            continue
        path = record_dir / str(filename)
        if path.exists() and path.is_file():
            file_info[kind] = {"name": path.name, "size": path.stat().st_size}
    out = {k: v for k, v in meta.items() if not k.startswith("_")}
    out["path"] = str(record_dir)
    out["relative_path"] = meta.get("_relative_dir")
    out["file_info"] = file_info
    out["has_audio"] = "audio" in file_info
    out["has_summary"] = bool(meta.get("has_summary")) and "summary" in file_info
    out["has_transcript"] = bool(meta.get("has_transcript")) and "transcript" in file_info
    out["has_mind_map"] = "mind_map" in file_info
    if include_content:
        out["summary_markdown"] = str(meta.get("summary_markdown") or "") or read_text_file(
            record_dir / str(files.get("summary") or "summary.md")
        )
        out["transcript_text"] = read_text_file(record_dir / str(files.get("transcript_text") or "transcript.txt"))
        out["notes"] = read_text_file(record_dir / "notes.md")
        mind_map_path = record_dir / str(files.get("mind_map") or "mind-map.json")
        out["mind_map"] = normalize_mind_map(read_json(mind_map_path, None)) if mind_map_path.exists() else None
    return out


def read_text_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    except OSError:
        return ""


def find_record(recording_id: str, root: Path | None = None) -> dict[str, Any] | None:
    for meta in scan_recordings(root):
        if str(meta.get("id")) == str(recording_id):
            return meta
    return None


def recording_folder(root: Path, local_folder: str, recording_at: str | None, title: str, recording_id: str) -> Path:
    dt = parse_datetime(recording_at) or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone()
    dirname = f"{local_dt:%Y-%m-%d_%H%M}_{slugify(title)}__{short_id(recording_id)}"
    return root / safe_folder_name(local_folder) / f"{local_dt:%Y}" / f"{local_dt:%Y-%m}" / dirname


def merge_local_state(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    if not old:
        return new
    for key in ("favorite", "local_folder", "local_tags", "local_title", "trashed_at", "original_local_folder",
                "google_doc_id", "google_doc_url", "google_folder_id", "google_folder_path",
                "google_content_hash", "google_synced_at"):
        if key in old:
            new[key] = old[key]
    if new.get("local_title"):
        new["title"] = new["local_title"]
    # Preserve local action-item completion choices.
    old_actions = {
        str(a.get("id") or a.get("text")): a
        for a in (old.get("action_items") or [])
        if isinstance(a, dict)
    }
    for action in new.get("action_items") or []:
        previous = old_actions.get(str(action.get("id") or action.get("text")))
        if previous and "local_completed" in previous:
            action["local_completed"] = previous["local_completed"]
    return new


def download_audio(url: str, destination_without_ext: Path) -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": f"PocketArchive/{VERSION}"})
    with urllib.request.urlopen(req, timeout=300, context=https_context()) as resp:
        content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        final_url = resp.geturl()
        ext = Path(urllib.parse.urlparse(final_url).path).suffix.lower()
        if ext not in {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac", ".webm", ".mp4"}:
            ext = mimetypes.guess_extension(content_type) or ".mp3"
            if ext == ".mpga":
                ext = ".mp3"
        destination = destination_without_ext.with_suffix(ext)
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp = destination.with_name(destination.name + ".part")
        total = 0
        with tmp.open("wb") as fh:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                fh.write(chunk)
                total += len(chunk)
        if total == 0:
            tmp.unlink(missing_ok=True)
            raise PocketAPIError("Pocket returned an empty audio file.")
        tmp.replace(destination)
        return destination


def audio_compressor() -> str | None:
    """Return the available local speech-audio compressor, if any."""
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    if shutil.which("afconvert"):
        return "afconvert"
    return None


def compress_audio_file(path: Path, bitrate_kbps: int = 32) -> tuple[Path, dict[str, Any]]:
    """Transcode speech audio to mono AAC (.m4a), keeping the original on failure."""
    bitrate_kbps = max(16, min(128, int(bitrate_kbps or 32)))
    original_bytes = path.stat().st_size
    tmp = path.with_name("audio.compressed.m4a")
    tmp.unlink(missing_ok=True)
    compressor = audio_compressor()
    if not compressor:
        raise PocketAPIError("No audio compressor found. Install ffmpeg (required on Windows/Linux), or use macOS afconvert.")
    if compressor == "ffmpeg":
        command = [
            "ffmpeg", "-y", "-v", "error", "-i", str(path),
            "-vn", "-ac", "1", "-ar", "22050",
            "-c:a", "aac", "-b:a", f"{bitrate_kbps}k",
            "-movflags", "+faststart", str(tmp),
        ]
    else:
        command = [
            "afconvert", "-f", "m4af", "-d", "aac@22050",
            "-b", str(bitrate_kbps * 1000), "--mix",
            str(path), str(tmp),
        ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=1800)
        if completed.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            detail = (completed.stderr or completed.stdout or "compression failed").strip()[-300:]
            raise PocketAPIError(detail)
        compressed_bytes = tmp.stat().st_size
        if compressed_bytes >= original_bytes:
            tmp.unlink(missing_ok=True)
            return path, {
                "audio_compressed": False,
                "audio_codec": path.suffix.lower().lstrip("."),
                "audio_bitrate_kbps": None,
                "audio_original_bytes": original_bytes,
                "audio_bytes": original_bytes,
                "audio_saved_bytes": 0,
            }
        destination = path.with_name("audio.m4a")
        tmp.replace(destination)
        if destination.resolve() != path.resolve():
            path.unlink(missing_ok=True)
        return destination, {
            "audio_compressed": True,
            "audio_codec": "aac",
            "audio_bitrate_kbps": bitrate_kbps,
            "audio_original_bytes": original_bytes,
            "audio_bytes": compressed_bytes,
            "audio_saved_bytes": original_bytes - compressed_bytes,
        }
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def recording_folder_id(value: dict[str, Any]) -> Any:
    folder = value.get("folder")
    return (
        value.get("folder_id")
        or value.get("folderId")
        or (folder.get("id") if isinstance(folder, dict) else None)
    )


def save_recording(
    root: Path,
    detail: dict[str, Any],
    client: PocketClient | None,
    folder_names: dict[str, str],
    download_audio_enabled: bool = True,
    compress_audio_enabled: bool = True,
    audio_bitrate_kbps: int = 32,
    force_audio: bool = False,
    existing: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    recording_id = str(detail.get("id") or "")
    if not recording_id:
        raise PocketAPIError("A Pocket recording was missing its ID.")
    title = str(detail.get("title") or "Untitled recording").strip() or "Untitled recording"
    recording_at = iso_or_none(detail.get("recording_at") or detail.get("recorded_at") or detail.get("created_at"))
    created_at = iso_or_none(detail.get("created_at"))
    updated_at = iso_or_none(detail.get("updated_at"))
    segments = normalize_segments(detail)
    summary, actions, mind_map = normalize_summary(detail)
    pocket_folder = folder_names.get(str(recording_folder_id(detail) or ""), "")
    existing_local = safe_folder_name((existing or {}).get("local_folder") or "")
    existing_pocket = safe_folder_name((existing or {}).get("pocket_folder") or "")
    # Follow Pocket when a recording is moved/renamed there, unless the user
    # has deliberately organized it into a different local folder.
    if pocket_folder and (not existing_local or existing_local in {existing_pocket, "Inbox"}):
        local_folder = safe_folder_name(pocket_folder)
    else:
        local_folder = safe_folder_name(existing_local or pocket_folder or "Inbox")

    if existing and existing.get("_dir"):
        record_dir = Path(existing["_dir"])
        desired_dir = recording_folder(root, local_folder, recording_at, title, recording_id).with_name(record_dir.name)
        if record_dir.resolve() != desired_dir.resolve():
            if desired_dir.exists():
                desired_dir = desired_dir.with_name(
                    desired_dir.name + "-" + hashlib.sha1(recording_id.encode()).hexdigest()[:6]
                )
            desired_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(record_dir), str(desired_dir))
            record_dir = desired_dir
    else:
        record_dir = recording_folder(root, local_folder, recording_at, title, recording_id)
        if record_dir.exists():
            # Same title/time but a different ID: keep both.
            record_dir = record_dir.with_name(record_dir.name + "-" + hashlib.sha1(recording_id.encode()).hexdigest()[:6])
    record_dir.mkdir(parents=True, exist_ok=True)

    old_files = dict((existing or {}).get("files") or {})
    files: dict[str, str | None] = {
        "audio": old_files.get("audio"),
        "summary": old_files.get("summary"),
        "transcript": old_files.get("transcript"),
        "transcript_text": old_files.get("transcript_text"),
        "action_items": old_files.get("action_items"),
        "metadata": "metadata.json",
        "pocket_raw": "pocket.json",
        "notes": "notes.md",
    }
    errors: list[str] = []
    warnings: list[str] = []
    audio_unavailable = bool((existing or {}).get("audio_unavailable")) and not force_audio
    audio_unavailable_reason = str((existing or {}).get("audio_unavailable_reason") or "") if audio_unavailable else ""

    # Retention protection: never erase a good local summary/transcript just
    # because a later Pocket response no longer includes it.
    if summary:
        atomic_write_text(record_dir / "summary.md", summary_markdown(title, recording_at, summary, actions))
        files["summary"] = "summary.md"
    elif files.get("summary") and not (record_dir / str(files["summary"])).exists():
        files["summary"] = None

    if segments:
        atomic_write_text(record_dir / "transcript.md", transcript_markdown(title, segments))
        atomic_write_text(record_dir / "transcript.txt", transcript_text(segments))
        atomic_write_json(record_dir / "transcript.json", {"segments": segments})
        files["transcript"] = "transcript.md"
        files["transcript_text"] = "transcript.txt"
        files["transcript_json"] = "transcript.json"
    elif existing and existing.get("transcript_segments"):
        segments = existing["transcript_segments"]
    else:
        if files.get("transcript") and not (record_dir / str(files["transcript"])).exists():
            files["transcript"] = None
        if files.get("transcript_text") and not (record_dir / str(files["transcript_text"])).exists():
            files["transcript_text"] = None

    if actions:
        action_lines = [f"# Action items — {title}", ""]
        for action in actions:
            mark = "x" if action.get("completed") else " "
            suffix = f" — {action['assignee']}" if action.get("assignee") else ""
            if action.get("due_date"):
                suffix += f" (due {action['due_date']})"
            action_lines.append(f"- [{mark}] {action['text']}{suffix}")
        atomic_write_text(record_dir / "action-items.md", "\n".join(action_lines) + "\n")
        files["action_items"] = "action-items.md"
    elif existing and existing.get("action_items"):
        actions = existing["action_items"]

    if mind_map:
        atomic_write_json(record_dir / "mind-map.json", mind_map)
        files["mind_map"] = "mind-map.json"

    audio_path = record_dir / str(files["audio"]) if files.get("audio") else None
    compression_info: dict[str, Any] = {
        "audio_compressed": bool((existing or {}).get("audio_compressed")),
        "audio_codec": (existing or {}).get("audio_codec"),
        "audio_bitrate_kbps": (existing or {}).get("audio_bitrate_kbps"),
        "audio_original_bytes": (existing or {}).get("audio_original_bytes"),
        "audio_bytes": audio_path.stat().st_size if audio_path and audio_path.exists() else None,
        "audio_saved_bytes": (existing or {}).get("audio_saved_bytes") or 0,
    }
    need_audio = download_audio_enabled and client is not None and not audio_unavailable and (force_audio or not audio_path or not audio_path.exists())
    if need_audio:
        try:
            audio_url = client.get_audio_url(recording_id)
            if not audio_url:
                audio_unavailable = True
                audio_unavailable_reason = "Pocket did not return an audio download URL."
                warnings.append("Pocket does not make audio available for this recording; its summary and transcript were kept.")
            else:
                downloaded = download_audio(audio_url, record_dir / "audio")
                # Remove a stale audio file with a different extension.
                if audio_path and audio_path.exists() and audio_path != downloaded:
                    audio_path.unlink(missing_ok=True)
                files["audio"] = downloaded.name
                if compress_audio_enabled:
                    try:
                        compressed_path, compression_info = compress_audio_file(downloaded, audio_bitrate_kbps)
                        files["audio"] = compressed_path.name
                    except Exception as exc:
                        warnings.append(f"Audio was kept uncompressed because compression failed: {exc}")
                audio_unavailable = False
                audio_unavailable_reason = ""
        except Exception as exc:
            if "audio not available" in str(exc).lower() or getattr(exc, "status", None) == 404:
                audio_unavailable = True
                audio_unavailable_reason = str(exc)
                warnings.append("Pocket does not make audio available for this recording; its summary and transcript were kept.")
            else:
                errors.append(f"Audio download failed: {exc}")
    elif files.get("audio") and not (record_dir / str(files["audio"])).exists():
        files["audio"] = None

    if not (record_dir / "notes.md").exists():
        atomic_write_text(record_dir / "notes.md", "")

    meta: dict[str, Any] = {
        "id": recording_id,
        "source": "pocket",
        "title": title,
        "recording_at": recording_at,
        "created_at": created_at,
        "updated_at": updated_at,
        "duration": normalize_duration(detail, segments),
        "language": detail.get("language"),
        "state": detail.get("state"),
        "folder_id": recording_folder_id(detail),
        "pocket_folder": pocket_folder or None,
        "local_folder": local_folder,
        "tags": normalize_tags(detail.get("tags")),
        "local_tags": [],
        "speakers": normalize_speakers(detail.get("speakers"), segments),
        "action_items": actions,
        "summary_markdown": summary or str((existing or {}).get("summary_markdown") or ""),
        "transcript_segments": segments,
        "has_summary": bool(files.get("summary")),
        "has_transcript": bool(segments and files.get("transcript")),
        "has_audio": bool(files.get("audio")),
        "files": files,
        "favorite": False,
        "synced_at": now_iso(),
        "sync_errors": errors,
        "sync_warnings": warnings,
        "audio_unavailable": audio_unavailable and not files.get("audio"),
        "audio_unavailable_reason": audio_unavailable_reason if audio_unavailable and not files.get("audio") else "",
        **compression_info,
        "transcript_error": detail.get("transcript_error"),
        "summarizations_errors": detail.get("summarizations_errors") or [],
    }
    meta = merge_local_state(existing, meta)
    meta["local_folder"] = local_folder
    # If Pocket's summary vanished after retention expiry, keep the local one
    # and make that state visible instead of pretending it is still in Pocket.
    meta["remote_summary_available"] = bool(summary)
    meta["remote_transcript_available"] = bool(normalize_segments(detail))
    atomic_write_json(record_dir / "pocket.json", scrub_signed_urls(detail))
    atomic_write_json(record_dir / "metadata.json", meta)
    meta["_dir"] = str(record_dir)
    meta["_relative_dir"] = str(record_dir.relative_to(root)) if record_dir.is_relative_to(root) else str(record_dir)
    return meta, ("updated" if existing else "downloaded")


def set_sync_state(**updates: Any) -> None:
    with SYNC_LOCK:
        SYNC_STATE.update(updates)


def reconcile_pocket_folder(
    root: Path,
    existing: dict[str, Any] | None,
    folder_id: Any,
    folder_names: dict[str, str],
) -> tuple[dict[str, Any] | None, bool]:
    """Apply a Pocket folder move without re-downloading an unchanged recording."""
    if not existing or existing.get("trashed_at") or not existing.get("_dir"):
        return existing, False
    old_pocket_folder = safe_folder_name(existing.get("pocket_folder") or "")
    local_folder = safe_folder_name(existing.get("local_folder") or "Inbox")
    if folder_id is None:
        # Explicitly unfiled in Pocket (only call this with a detail
        # response, never with a list item that merely omits folder_id).
        if not old_pocket_folder and not existing.get("folder_id"):
            return existing, False
        updated = dict(existing)
        updated["folder_id"] = None
        updated["pocket_folder"] = None
        if local_folder == old_pocket_folder and local_folder != "Inbox":
            return move_record_to_folder(updated, "Inbox", root), True
        record_dir = Path(updated["_dir"])
        stored = {key: value for key, value in updated.items() if not key.startswith("_")}
        atomic_write_json(record_dir / "metadata.json", stored)
        return updated, True

    new_pocket_folder = safe_folder_name(folder_names.get(str(folder_id or ""), ""))
    if not new_pocket_folder:
        return existing, False
    if new_pocket_folder == old_pocket_folder and str(existing.get("folder_id") or "") == str(folder_id or ""):
        return existing, False

    updated = dict(existing)
    updated["folder_id"] = folder_id
    updated["pocket_folder"] = new_pocket_folder
    follow_pocket = local_folder in {old_pocket_folder, "Inbox"} or not old_pocket_folder
    if follow_pocket and local_folder != new_pocket_folder:
        return move_record_to_folder(updated, new_pocket_folder, root), True

    record_dir = Path(updated["_dir"])
    stored = {key: value for key, value in updated.items() if not key.startswith("_")}
    atomic_write_json(record_dir / "metadata.json", stored)
    return updated, True


def sync_recordings(
    client: PocketClient | None = None,
    force_audio: bool = False,
    full_refresh: bool = False,
    include_trashed: bool = False,
) -> dict[str, Any]:
    cfg = load_config()
    root = archive_root(cfg)
    set_sync_state(
        running=True,
        phase="listing",
        current=0,
        total=0,
        downloaded=0,
        updated=0,
        skipped=0,
        errors=[],
        warnings=[],
        started_at=now_iso(),
        finished_at=None,
        message="Asking Pocket for your recordings…",
    )
    try:
        client = client or PocketClient(str(cfg.get("api_key") or ""))
        folder_items = client.optional_list("/public/folders")
        folder_names = {
            str(item.get("id")): str(item.get("name") or item.get("title"))
            for item in folder_items
            if item.get("id") and (item.get("name") or item.get("title"))
        }
        # Pocket folders should appear locally even before a recording is
        # moved into them.
        for folder_name in folder_names.values():
            (root / safe_folder_name(folder_name)).mkdir(parents=True, exist_ok=True)
        remote = client.list_all_recordings()
        existing_by_id = {str(r.get("id")): r for r in scan_recordings(root)}
        set_sync_state(total=len(remote), phase="downloading", message=f"Found {len(remote)} recording(s) in Pocket.")
        downloaded = updated = skipped = 0
        errors: list[str] = []
        warnings: list[str] = []
        for index, item in enumerate(remote, start=1):
            recording_id = str(item.get("id") or "")
            title = str(item.get("title") or "Untitled recording")
            set_sync_state(current=index, message=f"Syncing {index} of {len(remote)}: {title}")
            existing = existing_by_id.get(recording_id)
            if existing and existing.get("trashed_at") and not include_trashed:
                skipped += 1
                continue
            folder_changed = False
            if recording_folder_id(item) is not None:
                existing, folder_changed = reconcile_pocket_folder(
                    root, existing, recording_folder_id(item), folder_names
                )
            if existing:
                existing_by_id[recording_id] = existing
            remote_updated = iso_or_none(item.get("updated_at"))
            remote_duration = normalize_duration(item, [])
            existing_duration = float((existing or {}).get("duration") or 0)
            duration_changed = bool(
                existing
                and remote_duration > 0
                and existing_duration > 0
                and abs(remote_duration - existing_duration) > 60
            )
            existing_files = existing.get("files") or {} if existing else {}
            existing_dir = Path(existing["_dir"]) if existing and existing.get("_dir") else None
            complete_enough = bool(
                existing
                and existing.get("has_summary")
                and existing.get("has_transcript")
                and (not cfg.get("download_audio", True) or existing.get("has_audio") or existing.get("audio_unavailable"))
                and existing_dir
                and all(not name or (existing_dir / str(name)).exists() for name in existing_files.values())
            )
            if (
                existing
                and not full_refresh
                and not force_audio
                and complete_enough
                and not duration_changed
                and remote_updated
                and existing.get("updated_at") == remote_updated
            ):
                # Pocket's recording list may omit folder_id even though the
                # detail response includes it. Check the detail before
                # skipping, or a folder move in Pocket would never be seen.
                if not folder_changed and recording_folder_id(item) is None:
                    try:
                        detail = client.get_recording(recording_id)
                        existing, folder_changed = reconcile_pocket_folder(
                            root, existing, recording_folder_id(detail), folder_names
                        )
                        if existing:
                            existing_by_id[recording_id] = existing
                    except Exception as exc:
                        errors.append(f"{title}: could not check Pocket folder: {exc}")
                if folder_changed:
                    updated += 1
                else:
                    skipped += 1
                continue
            try:
                detail = client.get_recording(recording_id)
                # The list response sometimes carries fields the detail omits.
                merged = dict(item)
                merged.update({k: v for k, v in detail.items() if v is not None})
                detail_duration = normalize_duration(merged, normalize_segments(merged))
                if existing and detail_duration > 0 and existing_duration > 0 and abs(detail_duration - existing_duration) > 60:
                    duration_changed = True
                meta, outcome = save_recording(
                    root,
                    merged,
                    client,
                    folder_names,
                    download_audio_enabled=bool(cfg.get("download_audio", True)),
                    compress_audio_enabled=bool(cfg.get("compress_audio", True)),
                    audio_bitrate_kbps=int(cfg.get("audio_bitrate_kbps") or 32),
                    force_audio=force_audio or duration_changed,
                    existing=existing,
                )
                if outcome == "downloaded":
                    downloaded += 1
                else:
                    updated += 1
                for err in meta.get("sync_errors") or []:
                    errors.append(f"{title}: {err}")
                for warning in meta.get("sync_warnings") or []:
                    warnings.append(f"{title}: {warning}")
            except Exception as exc:
                errors.append(f"{title}: {exc}")
            set_sync_state(downloaded=downloaded, updated=updated, skipped=skipped, errors=errors[-50:], warnings=warnings[-50:])
        result = {
            "ok": not errors,
            "remote_total": len(remote),
            "downloaded": downloaded,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
            "warnings": warnings,
            "finished_at": now_iso(),
        }
        cfg = load_config()
        cfg["last_sync_at"] = result["finished_at"]
        cfg["last_sync_result"] = {
            **{k: result[k] for k in ("ok", "remote_total", "downloaded", "updated", "skipped")},
            "error_count": len(errors),
            "errors": errors[-50:],
            "warning_count": len(warnings),
            "warnings": warnings[-50:],
        }
        save_config(cfg)
        if google_settings(cfg)["auto_sync"] and google_settings(cfg)["refresh_token"]:
            start_google_sync_async()
        set_sync_state(
            running=False,
            phase="done",
            warnings=warnings[-50:],
            finished_at=result["finished_at"],
            message=(
                f"Sync complete: {downloaded} new, {updated} updated, {skipped} already current"
                + (f", {len(errors)} error(s)" if errors else "")
                + (f", {len(warnings)} warning(s)." if warnings else ".")
            ),
        )
        return result
    except Exception as exc:
        set_sync_state(running=False, phase="error", finished_at=now_iso(), message=str(exc), errors=[str(exc)])
        raise


def set_compression_state(**updates: Any) -> None:
    with SYNC_LOCK:
        COMPRESSION_STATE.update(updates)


def refresh_recording_from_pocket(recording_id: str, client: PocketClient | None = None) -> dict[str, Any]:
    cfg = load_config()
    root = archive_root(cfg)
    existing = find_record(recording_id, root)
    if not existing:
        raise ValueError("Recording not found.")
    client = client or PocketClient(str(cfg.get("api_key") or ""))
    folder_items = client.optional_list("/public/folders")
    folder_names = {
        str(item.get("id")): str(item.get("name") or item.get("title"))
        for item in folder_items
        if item.get("id") and (item.get("name") or item.get("title"))
    }
    detail = client.get_recording(recording_id)
    meta, _outcome = save_recording(
        root,
        detail,
        client,
        folder_names,
        download_audio_enabled=bool(cfg.get("download_audio", True)),
        compress_audio_enabled=bool(cfg.get("compress_audio", True)),
        audio_bitrate_kbps=int(cfg.get("audio_bitrate_kbps") or 32),
        force_audio=True,
        existing=existing,
    )
    return public_record(meta, root, include_content=True)


def compress_existing_audio() -> dict[str, Any]:
    cfg = load_config()
    root = archive_root(cfg)
    bitrate = int(cfg.get("audio_bitrate_kbps") or 32)
    records = [record for record in scan_recordings(root) if not record.get("trashed_at")]
    candidates = []
    for record in records:
        filename = (record.get("files") or {}).get("audio")
        if not filename:
            continue
        path = Path(record["_dir"]) / str(filename)
        if path.exists():
            candidates.append((record, path))
    set_compression_state(
        running=True,
        current=0,
        total=len(candidates),
        compressed=0,
        skipped=0,
        saved_bytes=0,
        errors=[],
        message=f"Compressing existing audio to {bitrate} kbps mono AAC…",
    )
    compressed = skipped = saved_bytes = 0
    errors: list[str] = []
    try:
        for index, (record, path) in enumerate(candidates, start=1):
            title = str(record.get("title") or "Untitled recording")
            set_compression_state(current=index, message=f"Compressing {index} of {len(candidates)}: {title}")
            if record.get("audio_compressed") and int(record.get("audio_bitrate_kbps") or 999) <= bitrate:
                skipped += 1
                continue
            try:
                new_path, info = compress_audio_file(path, bitrate)
                if info.get("audio_compressed"):
                    compressed += 1
                    saved_bytes += int(info.get("audio_saved_bytes") or 0)
                else:
                    skipped += 1
                updated = dict(record)
                updated.setdefault("files", {})["audio"] = new_path.name
                updated.update(info)
                stored = {key: value for key, value in updated.items() if not key.startswith("_")}
                atomic_write_json(Path(record["_dir"]) / "metadata.json", stored)
            except Exception as exc:
                errors.append(f"{title}: {exc}")
            set_compression_state(
                compressed=compressed,
                skipped=skipped,
                saved_bytes=saved_bytes,
                errors=errors[-50:],
            )
        message = (
            f"Audio compression complete: {compressed} compressed, {skipped} already small/current, "
            f"{saved_bytes / (1024 * 1024):.1f} MB saved"
            + (f", {len(errors)} error(s)." if errors else ".")
        )
        set_compression_state(running=False, message=message, errors=errors[-50:])
        return {
            "ok": not errors,
            "compressed": compressed,
            "skipped": skipped,
            "saved_bytes": saved_bytes,
            "errors": errors,
        }
    except Exception as exc:
        set_compression_state(running=False, message=str(exc), errors=[str(exc)])
        raise


def start_compression_async() -> bool:
    with SYNC_LOCK:
        if COMPRESSION_STATE.get("running") or SYNC_STATE.get("running"):
            return False
        COMPRESSION_STATE["running"] = True
        COMPRESSION_STATE["message"] = "Starting audio compression…"

    def run() -> None:
        try:
            compress_existing_audio()
        except Exception:
            traceback.print_exc()

    threading.Thread(target=run, daemon=True, name="pocket-audio-compression").start()
    return True


def start_sync_async(**kwargs: Any) -> bool:
    with SYNC_LOCK:
        if SYNC_STATE.get("running"):
            return False
        SYNC_STATE["running"] = True
        SYNC_STATE["phase"] = "starting"
        SYNC_STATE["message"] = "Starting sync…"

    def run() -> None:
        try:
            sync_recordings(**kwargs)
        except Exception:
            traceback.print_exc()

    threading.Thread(target=run, daemon=True, name="pocket-sync").start()
    return True


def auto_sync_loop() -> None:
    last_attempt = 0.0
    while True:
        time.sleep(30)
        try:
            cfg = load_config()
            minutes = int(cfg.get("auto_sync_minutes") or 0)
            if minutes <= 0 or not cfg.get("api_key"):
                continue
            if time.time() - last_attempt >= minutes * 60:
                last_attempt = time.time()
                start_sync_async()
        except Exception:
            traceback.print_exc()


def list_local_folders(root: Path, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    folders: dict[str, dict[str, Any]] = {}

    def entry(name: str) -> dict[str, Any]:
        return folders.setdefault(
            name,
            {"name": name, "count": 0, "audio_count": 0, "audio_bytes": 0, "total_bytes": 0},
        )

    for record in records:
        if record.get("trashed_at"):
            continue
        folder = entry(safe_folder_name(record.get("local_folder") or "Inbox"))
        folder["count"] += 1
        audio_name = (record.get("files") or {}).get("audio")
        if audio_name and record.get("_dir"):
            audio_path = Path(record["_dir"]) / str(audio_name)
            if audio_path.exists() and audio_path.is_file():
                folder["audio_count"] += 1
                folder["audio_bytes"] += audio_path.stat().st_size
    if root.exists():
        for child in root.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                folder = entry(child.name)
                folder["total_bytes"] = sum(
                    path.stat().st_size for path in child.rglob("*") if path.is_file()
                )
    entry("Inbox")
    return [folders[name] for name in sorted(folders, key=str.lower)]


def move_record_to_folder(meta: dict[str, Any], folder_name: str, root: Path) -> dict[str, Any]:
    folder = safe_folder_name(folder_name)
    old_dir = Path(meta["_dir"])
    dt = parse_datetime(meta.get("recording_at") or meta.get("created_at")) or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone()
    new_dir = root / folder / f"{local_dt:%Y}" / f"{local_dt:%Y-%m}" / old_dir.name
    if old_dir.resolve() != new_dir.resolve():
        if new_dir.exists():
            raise ValueError("A recording folder with that name already exists in the destination.")
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_dir), str(new_dir))
    meta["local_folder"] = folder
    meta.pop("trashed_at", None)
    stored = {k: v for k, v in meta.items() if not k.startswith("_")}
    atomic_write_json(new_dir / "metadata.json", stored)
    return find_record(str(meta["id"]), root) or meta


def update_record(meta: dict[str, Any], updates: dict[str, Any], root: Path) -> dict[str, Any]:
    record_dir = Path(meta["_dir"])
    if "favorite" in updates:
        meta["favorite"] = bool(updates["favorite"])
    if "local_tags" in updates:
        raw = updates["local_tags"]
        if isinstance(raw, str):
            raw = [part.strip() for part in raw.split(",")]
        meta["local_tags"] = [str(x).strip() for x in (raw or []) if str(x).strip()][:30]
    if "title" in updates:
        title = str(updates["title"] or "").strip()
        if title:
            meta["local_title"] = title
            meta["title"] = title
    if "notes" in updates:
        atomic_write_text(record_dir / "notes.md", str(updates["notes"] or ""))
    if "action_completed" in updates and isinstance(updates["action_completed"], dict):
        wanted = updates["action_completed"]
        for action in meta.get("action_items") or []:
            key = str(action.get("id") or action.get("text"))
            if key in wanted:
                action["local_completed"] = bool(wanted[key])
    stored = {k: v for k, v in meta.items() if not k.startswith("_")}
    atomic_write_json(record_dir / "metadata.json", stored)
    if "local_folder" in updates:
        return move_record_to_folder(meta, str(updates["local_folder"]), root)
    return find_record(str(meta["id"]), root) or meta


def extract_docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
        xml = re.sub(r"</w:p>", "\n\n", xml)
        xml = re.sub(r"<w:tab[^>]*/>", "\t", xml)
        text = re.sub(r"<[^>]+>", "", xml)
        return re.sub(r"\n{3,}", "\n\n", text).strip()
    except Exception:
        return ""


def import_recording(
    root: Path,
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
) -> dict[str, Any]:
    title = (fields.get("title") or "Imported recording").strip() or "Imported recording"
    recording_at = iso_or_none(fields.get("recording_at")) or now_iso()
    local_folder = safe_folder_name(fields.get("local_folder") or "Imports")
    recording_id = "import-" + uuid.uuid4().hex[:16]
    record_dir = recording_folder(root, local_folder, recording_at, title, recording_id)
    record_dir.mkdir(parents=True, exist_ok=False)

    stored_files: dict[str, str | None] = {
        "audio": None,
        "summary": None,
        "transcript": None,
        "transcript_text": None,
        "action_items": None,
        "metadata": "metadata.json",
        "notes": "notes.md",
    }
    segments: list[dict[str, Any]] = []
    summary = (fields.get("summary") or "").strip()
    transcript = (fields.get("transcript") or "").strip()

    if "audio" in files:
        filename, data, _ctype = files["audio"]
        ext = Path(filename).suffix.lower()
        if ext not in {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac", ".webm", ".mp4"}:
            ext = ".mp3"
        audio_name = "audio" + ext
        (record_dir / audio_name).write_bytes(data)
        stored_files["audio"] = audio_name

    for field, target in (("summary_file", "summary"), ("transcript_file", "transcript")):
        if field not in files:
            continue
        filename, data, _ctype = files[field]
        ext = Path(filename).suffix.lower()
        if ext == ".docx":
            text = extract_docx_text(data)
        elif ext in {".txt", ".md", ".markdown", ""}:
            text = data.decode("utf-8", errors="replace").strip()
        else:
            # Keep the original export beside the recording even if we cannot
            # render it inline (for example, a PDF).
            original_name = f"{target}-original{ext or '.bin'}"
            (record_dir / original_name).write_bytes(data)
            stored_files[target + "_original"] = original_name
            continue
        if target == "summary" and text:
            summary = text
        if target == "transcript" and text:
            transcript = text

    if summary:
        atomic_write_text(record_dir / "summary.md", summary_markdown(title, recording_at, summary, []))
        stored_files["summary"] = "summary.md"
    if transcript:
        segments = [{"start": 0, "end": 0, "speaker": "", "speaker_name": "Transcript", "text": transcript}]
        atomic_write_text(record_dir / "transcript.md", transcript_markdown(title, segments))
        atomic_write_text(record_dir / "transcript.txt", transcript + "\n")
        atomic_write_json(record_dir / "transcript.json", {"segments": segments})
        stored_files["transcript"] = "transcript.md"
        stored_files["transcript_text"] = "transcript.txt"
        stored_files["transcript_json"] = "transcript.json"
    atomic_write_text(record_dir / "notes.md", fields.get("notes") or "")

    meta = {
        "id": recording_id,
        "source": "import",
        "title": title,
        "recording_at": recording_at,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "duration": 0,
        "language": None,
        "state": "imported",
        "folder_id": None,
        "pocket_folder": None,
        "local_folder": local_folder,
        "tags": [],
        "local_tags": [x.strip() for x in (fields.get("tags") or "").split(",") if x.strip()],
        "speakers": [],
        "action_items": [],
        "summary_markdown": summary,
        "transcript_segments": segments,
        "has_summary": bool(stored_files["summary"]),
        "has_transcript": bool(stored_files["transcript"]),
        "has_audio": bool(stored_files["audio"]),
        "files": stored_files,
        "favorite": False,
        "synced_at": now_iso(),
        "sync_errors": [],
    }
    atomic_write_json(record_dir / "metadata.json", meta)
    return find_record(recording_id, root) or meta


def parse_multipart(body: bytes, content_type: str) -> tuple[dict[str, str], dict[str, tuple[str, bytes, str]]]:
    match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
    if not match:
        raise ValueError("Missing multipart boundary.")
    boundary = (match.group(1) or match.group(2)).strip().encode()
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes, str]] = {}
    for part in body.split(b"--" + boundary):
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        if not part or part in {b"--", b"--\r\n", b"--\n"}:
            continue
        if part.endswith(b"--\r\n"):
            part = part[:-4]
        elif part.endswith(b"--\n"):
            part = part[:-3]
        elif part.endswith(b"--"):
            part = part[:-2]
        header_blob, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            header_blob, sep, data = part.partition(b"\n\n")
        if not sep:
            continue
        headers = header_blob.decode("utf-8", errors="replace")
        disposition = ""
        ctype = "application/octet-stream"
        for line in headers.splitlines():
            if line.lower().startswith("content-disposition:"):
                disposition = line.split(":", 1)[1].strip()
            elif line.lower().startswith("content-type:"):
                ctype = line.split(":", 1)[1].strip()
        name_match = re.search(r'name="([^"]+)"', disposition)
        if not name_match:
            continue
        name = name_match.group(1)
        filename_match = re.search(r'filename="([^"]*)"', disposition)
        # Remove exactly the delimiter CRLF, preserving any CRLF bytes that
        # are genuinely at the end of an uploaded binary file.
        if data.endswith(b"\r\n"):
            data = data[:-2]
        elif data.endswith(b"\n"):
            data = data[:-1]
        if filename_match and filename_match.group(1):
            files[name] = (filename_match.group(1), data, ctype)
        else:
            fields[name] = data.decode("utf-8", errors="replace")
    return fields, files



# Request only the Drive scope. Mixing Sign-In scopes (openid/email) with a
# Drive scope triggers Google's granular-consent screen, where Drive access
# is an optional checkbox that can be left unticked while sign-in succeeds.
GOOGLE_SCOPES = "https://www.googleapis.com/auth/drive.file"
GOOGLE_SYNC_STATE: dict[str, Any] = {
    "running": False, "current": 0, "total": 0, "synced": 0, "skipped": 0,
    "errors": [], "message": "Google Docs sync has not run in this session.",
    "finished_at": None,
}
_GOOGLE_OAUTH_PENDING: dict[str, Any] = {}


def google_settings(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    google = cfg.get("google") if isinstance(cfg.get("google"), dict) else {}
    return {
        "client_id": str(google.get("client_id") or ""),
        "client_secret": str(google.get("client_secret") or ""),
        "refresh_token": str(google.get("refresh_token") or ""),
        "access_token": str(google.get("access_token") or ""),
        "access_token_expires_at": float(google.get("access_token_expires_at") or 0),
        "email": str(google.get("email") or ""),
        "root_folder_name": str(google.get("root_folder_name") or "Pocket Archive"),
        "root_folder_id": str(google.get("root_folder_id") or ""),
        "folder_ids": dict(google.get("folder_ids") or {}),
        "auto_sync": bool(google.get("auto_sync")),
        "include_transcript": bool(google.get("include_transcript")),
        "last_sync_at": google.get("last_sync_at"),
        "last_sync_result": google.get("last_sync_result"),
        "granted_scopes": str(google.get("granted_scopes") or ""),
    }


def save_google_settings(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    google = google_settings(cfg)
    google.update(updates)
    cfg["google"] = google
    save_config(cfg)
    return google


def public_google_status(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    google = google_settings(cfg)
    return {
        "configured": bool(google["client_id"] and google["client_secret"]),
        "connected": bool(google["refresh_token"]),
        "email": google["email"],
        "client_id": google["client_id"],
        "client_secret_saved": bool(google["client_secret"]),
        "root_folder_name": google["root_folder_name"],
        "root_folder_id": google["root_folder_id"],
        "root_folder_url": (
            f"https://drive.google.com/drive/folders/{google['root_folder_id']}"
            if google["root_folder_id"] else ""
        ),
        "auto_sync": google["auto_sync"],
        "include_transcript": google["include_transcript"],
        "last_sync_at": google["last_sync_at"],
        "last_sync_result": google["last_sync_result"],
        "granted_scopes": google["granted_scopes"],
        "drive_scope_granted": "https://www.googleapis.com/auth/drive.file" in google["granted_scopes"].split(),
        "sync": GOOGLE_SYNC_STATE,
        "redirect_uri": google_redirect_uri(cfg),
    }


def google_redirect_uri(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_config()
    return f"http://127.0.0.1:{int(cfg.get('port') or DEFAULT_PORT)}/oauth/google/callback"


def google_auth_url() -> str:
    cfg = load_config()
    google = google_settings(cfg)
    if not google["client_id"] or not google["client_secret"]:
        raise ValueError("Add your Google OAuth client ID and client secret first.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(32)
    _GOOGLE_OAUTH_PENDING.clear()
    _GOOGLE_OAUTH_PENDING.update({"state": state, "verifier": verifier, "created_at": time.time()})
    params = {
        "client_id": google["client_id"],
        "redirect_uri": google_redirect_uri(cfg),
        "response_type": "code",
        "scope": GOOGLE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)


def http_json_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=https_context()) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            payload = {}
        message = (
            payload.get("error_description")
            or (payload.get("error") or {}).get("message")
            or payload.get("error")
            or raw.decode("utf-8", errors="replace")[:500]
            or str(exc)
        )
        raise PocketAPIError(f"Google request failed: {message}", status=exc.code) from exc
    if not raw:
        return {}
    payload = json.loads(raw.decode("utf-8"))
    return payload if isinstance(payload, dict) else {"items": payload}


def google_token_request(form: dict[str, str]) -> dict[str, Any]:
    return http_json_request(
        "https://oauth2.googleapis.com/token",
        method="POST",
        data=urllib.parse.urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def complete_google_oauth(code: str, state: str) -> dict[str, Any]:
    if not code:
        raise ValueError("Google did not return an authorization code.")
    if not _GOOGLE_OAUTH_PENDING or state != _GOOGLE_OAUTH_PENDING.get("state"):
        raise ValueError("Google sign-in state did not match. Start Connect Google again from Settings.")
    if time.time() - float(_GOOGLE_OAUTH_PENDING.get("created_at") or 0) > 900:
        raise ValueError("Google sign-in expired. Start Connect Google again from Settings.")
    cfg = load_config()
    google = google_settings(cfg)
    token = google_token_request({
        "code": code,
        "client_id": google["client_id"],
        "client_secret": google["client_secret"],
        "redirect_uri": google_redirect_uri(cfg),
        "grant_type": "authorization_code",
        "code_verifier": str(_GOOGLE_OAUTH_PENDING.get("verifier") or ""),
    })
    _GOOGLE_OAUTH_PENDING.clear()
    access_token = str(token.get("access_token") or "")
    refresh_token = str(token.get("refresh_token") or google["refresh_token"])
    if not access_token or not refresh_token:
        raise ValueError("Google did not return the tokens Pocket Archive needs. Try Connect Google again and approve access.")
    email = google["email"]
    try:
        profile = http_json_request(
            "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress,displayName)",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        email = str((profile.get("user") or {}).get("emailAddress") or email)
    except Exception:
        pass
    granted_scopes = str(token.get("scope") or "")
    saved = save_google_settings({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "access_token_expires_at": time.time() + int(token.get("expires_in") or 3600),
        "email": email,
        "granted_scopes": granted_scopes,
    })
    if granted_scopes and "https://www.googleapis.com/auth/drive.file" not in granted_scopes.split():
        raise ValueError(
            "Google connected, but did not grant Drive access. In Google Cloud, enable the Google Drive API, "
            "open Google Auth Platform → Data Access, add https://www.googleapis.com/auth/drive.file, save, "
            "then Disconnect and Connect Google again in Pocket Archive."
        )
    return saved


def google_access_token() -> str:
    google = google_settings()
    if not google["client_id"] or not google["client_secret"] or not google["refresh_token"]:
        raise ValueError("Connect Google in Settings first.")
    if google["access_token"] and google["access_token_expires_at"] > time.time() + 60:
        return google["access_token"]
    token = google_token_request({
        "client_id": google["client_id"],
        "client_secret": google["client_secret"],
        "refresh_token": google["refresh_token"],
        "grant_type": "refresh_token",
    })
    access_token = str(token.get("access_token") or "")
    if not access_token:
        raise ValueError("Google did not return an access token. Reconnect Google in Settings.")
    updates = {
        "access_token": access_token,
        "access_token_expires_at": time.time() + int(token.get("expires_in") or 3600),
    }
    if token.get("scope"):
        updates["granted_scopes"] = str(token["scope"])
    save_google_settings(updates)
    return access_token


class GoogleDriveClient:
    def __init__(self, access_token: str | None = None):
        self.access_token = access_token or google_access_token()

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        content_type: str = "application/json",
    ) -> dict[str, Any]:
        return http_json_request(
            url,
            method=method,
            data=data,
            headers={"Authorization": f"Bearer {self.access_token}", "Content-Type": content_type},
            timeout=120,
        )

    def find_folder(self, name: str, parent_id: str | None) -> str | None:
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"name = '{escaped}' and mimeType = 'application/vnd.google-apps.folder' "
            "and trashed = false"
        )
        if parent_id:
            query += f" and '{parent_id}' in parents"
        params = urllib.parse.urlencode({
            "q": query, "fields": "files(id,name,parents)", "pageSize": "10",
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
        })
        payload = self.request(f"https://www.googleapis.com/drive/v3/files?{params}")
        files = payload.get("files") or []
        return str(files[0]["id"]) if files else None

    def create_folder(self, name: str, parent_id: str | None) -> str:
        metadata: dict[str, Any] = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent_id:
            metadata["parents"] = [parent_id]
        payload = self.request(
            "https://www.googleapis.com/drive/v3/files?fields=id,name,webViewLink&supportsAllDrives=true",
            method="POST",
            data=json.dumps(metadata).encode(),
        )
        return str(payload["id"])

    def ensure_folder_path(self, parts: list[str]) -> str:
        google = google_settings()
        folder_ids = dict(google["folder_ids"])
        parent_id: str | None = None
        path_key = ""
        for part in parts:
            clean = safe_folder_name(part, fallback="Untitled")
            path_key = f"{path_key}/{clean}" if path_key else clean
            cached = folder_ids.get(path_key)
            if cached:
                parent_id = str(cached)
                continue
            found = self.find_folder(clean, parent_id)
            parent_id = found or self.create_folder(clean, parent_id)
            folder_ids[path_key] = parent_id
        save_google_settings({
            "folder_ids": folder_ids,
            "root_folder_id": folder_ids.get(parts[0], "") if parts else "",
        })
        return str(parent_id or "")

    def upload_google_doc(
        self,
        *,
        title: str,
        html_body: str,
        parent_id: str,
        existing_id: str | None = None,
    ) -> dict[str, Any]:
        boundary = "pocket-archive-" + secrets.token_hex(16)
        metadata: dict[str, Any] = {"name": title, "mimeType": "application/vnd.google-apps.document"}
        if not existing_id:
            metadata["parents"] = [parent_id]
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata)}\r\n"
            f"--{boundary}\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n"
            f"{html_body}\r\n--{boundary}--\r\n"
        ).encode()
        if existing_id:
            url = (
                f"https://www.googleapis.com/upload/drive/v3/files/{urllib.parse.quote(existing_id)}"
                "?uploadType=multipart&fields=id,name,webViewLink,parents&supportsAllDrives=true"
            )
            method = "PATCH"
        else:
            url = (
                "https://www.googleapis.com/upload/drive/v3/files"
                "?uploadType=multipart&fields=id,name,webViewLink,parents&supportsAllDrives=true"
            )
            method = "POST"
        result = self.request(
            url, method=method, data=body,
            content_type=f"multipart/related; boundary={boundary}",
        )
        if existing_id:
            parents = [str(p) for p in result.get("parents") or []]
            if parent_id and parent_id not in parents:
                remove = ",".join(parents)
                move_url = (
                    f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(existing_id)}"
                    f"?addParents={urllib.parse.quote(parent_id)}"
                    + (f"&removeParents={urllib.parse.quote(remove)}" if remove else "")
                    + "&fields=id,name,webViewLink,parents&supportsAllDrives=true"
                )
                result = self.request(move_url, method="PATCH", data=b"{}")
        return result


def normalize_mind_map(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, list):
        raw = {"nodes": raw}
    if not isinstance(raw, dict):
        return None
    nodes = raw.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return None
    clean = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        title = str(node.get("title") or node.get("label") or node.get("text") or "").strip()
        if not title:
            continue
        clean.append({
            "node_id": str(node.get("node_id") or node.get("id") or len(clean) + 1),
            "parent_node_id": str(node.get("parent_node_id") or node.get("parent_id") or ""),
            "title": title,
            "color": str(node.get("color") or ""),
        })
    return {"type": str(raw.get("type") or "mind_map"), "nodes": clean} if clean else None


def mind_map_tree(mind_map: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not mind_map:
        return []
    nodes = {str(n["node_id"]): {**n, "children": []} for n in mind_map.get("nodes") or []}
    roots = []
    for node in nodes.values():
        parent = nodes.get(str(node.get("parent_node_id") or ""))
        if parent and parent is not node:
            parent["children"].append(node)
        else:
            roots.append(node)
    return roots


def mind_map_outline_html(mind_map: dict[str, Any] | None) -> str:
    roots = mind_map_tree(mind_map)
    if not roots:
        return ""

    def render(nodes: list[dict[str, Any]]) -> str:
        items = []
        for node in nodes:
            children = render(node.get("children") or [])
            items.append(f"<li>{html.escape(str(node.get('title') or ''))}{children}</li>")
        return "<ul>" + "".join(items) + "</ul>"

    return "<h2>Mind map</h2>" + render(roots)


def markdown_to_html(markdown: str) -> str:
    lines = markdown.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    in_list = False
    list_tag = "ul"

    def inline(text: str) -> str:
        text = html.escape(text)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", text)
        text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
        text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<a href="\2">\1</a>', text)
        return text

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append(f"</{list_tag}>")
            in_list = False

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            close_list()
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading:
            close_list()
            level = min(6, len(heading.group(1)) + 1)
            out.append(f"<h{level}>{inline(heading.group(2).strip())}</h{level}>")
            continue
        bullet = re.match(r"^\s*[-*+]\s+(?:\[( |x|X)\]\s+)?(.+)$", line)
        numbered = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if bullet or numbered:
            tag = "ol" if numbered else "ul"
            if not in_list or list_tag != tag:
                close_list()
                list_tag = tag
                out.append(f"<{tag}>")
                in_list = True
            text = (numbered.group(1) if numbered else bullet.group(2)).strip()
            prefix = ""
            if bullet and bullet.group(1) is not None:
                prefix = "☑ " if bullet.group(1).lower() == "x" else "☐ "
            out.append(f"<li>{prefix}{inline(text)}</li>")
            continue
        close_list()
        if line.strip().startswith(">"):
            out.append(f"<blockquote>{inline(line.strip().lstrip('>').strip())}</blockquote>")
        else:
            out.append(f"<p>{inline(line.strip())}</p>")
    close_list()
    return "\n".join(out)


def recording_google_html(meta: dict[str, Any], root: Path, include_transcript: bool) -> str:
    record = public_record(meta, root, include_content=True)
    title = str(record.get("title") or "Untitled recording")
    recorded = str(record.get("recording_at") or record.get("created_at") or "")
    folder = str(record.get("local_folder") or "Inbox")
    duration = float(record.get("duration") or 0)
    duration_text = f"{int(duration // 60)}m {int(duration % 60):02d}s" if duration else ""
    summary = str(record.get("summary_markdown") or "").strip()
    # summary.md starts with title/recorded/summary headings; the Doc gets its
    # own title and metadata, so remove that duplicated preamble when present.
    summary = re.sub(r"^# .+?\n+(?:Recorded: .+?\n+)?## Summary\s*\n+", "", summary, flags=re.S)
    parts = [
        "<!doctype html><html><head><meta charset=\"utf-8\"></head><body>",
        f"<h1>{html.escape(title)}</h1>",
        "<p>"
        + " · ".join(html.escape(x) for x in [recorded, duration_text, folder] if x)
        + "</p>",
        "<h2>Summary</h2>",
        markdown_to_html(summary) if summary else "<p>No summary downloaded.</p>",
    ]
    actions = record.get("action_items") or []
    if actions:
        parts.append("<h2>Action items</h2><ul>")
        for action in actions:
            done = bool(action.get("local_completed", action.get("completed")))
            suffix = ""
            if action.get("assignee"):
                suffix += f" — {action['assignee']}"
            if action.get("due_date"):
                suffix += f" (due {action['due_date']})"
            parts.append(f"<li>{'☑' if done else '☐'} {html.escape(str(action.get('text') or ''))}{html.escape(suffix)}</li>")
        parts.append("</ul>")
    parts.append(mind_map_outline_html(record.get("mind_map")))
    notes = str(record.get("notes") or "").strip()
    if notes:
        parts.extend(["<h2>My notes</h2>", markdown_to_html(notes)])
    if include_transcript:
        transcript = str(record.get("transcript_text") or "").strip()
        if transcript:
            parts.extend(["<h2>Transcript</h2>", markdown_to_html(transcript)])
    parts.append("<hr><p><em>Synced from Pocket Archive. The local archive remains the source of truth.</em></p>")
    parts.append("</body></html>")
    return "\n".join(part for part in parts if part)


def google_doc_title(meta: dict[str, Any]) -> str:
    dt = parse_datetime(str(meta.get("recording_at") or meta.get("created_at") or ""))
    prefix = dt.astimezone().strftime("%Y-%m-%d") if dt else "Undated"
    return f"{prefix} — {meta.get('title') or 'Untitled recording'}"


def sync_recording_to_google(
    meta: dict[str, Any],
    root: Path,
    client: GoogleDriveClient | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    google = google_settings()
    client = client or GoogleDriveClient()
    dt = parse_datetime(str(meta.get("recording_at") or meta.get("created_at") or "")) or datetime.now(timezone.utc)
    local_dt = dt.astimezone()
    parts = [
        google["root_folder_name"] or "Pocket Archive",
        safe_folder_name(meta.get("local_folder") or "Inbox"),
        f"{local_dt:%Y}",
        f"{local_dt:%Y-%m}",
    ]
    html_body = recording_google_html(meta, root, google["include_transcript"])
    content_hash = hashlib.sha256(html_body.encode()).hexdigest()
    folder_path = "/".join(parts)
    if (
        not force
        and meta.get("google_doc_id")
        and meta.get("google_content_hash") == content_hash
        and meta.get("google_folder_path") == folder_path
    ):
        return {**meta, "_google_skipped": True}
    parent_id = client.ensure_folder_path(parts)
    result = client.upload_google_doc(
        title=google_doc_title(meta),
        html_body=html_body,
        parent_id=parent_id,
        existing_id=str(meta.get("google_doc_id") or "") or None,
    )
    updated = dict(meta)
    updated.update({
        "google_doc_id": str(result.get("id") or meta.get("google_doc_id") or ""),
        "google_doc_url": str(result.get("webViewLink") or meta.get("google_doc_url") or ""),
        "google_folder_id": parent_id,
        "google_folder_path": folder_path,
        "google_content_hash": content_hash,
        "google_synced_at": now_iso(),
    })
    stored = {k: v for k, v in updated.items() if not k.startswith("_")}
    atomic_write_json(Path(updated["_dir"]) / "metadata.json", stored)
    return updated


def set_google_sync_state(**updates: Any) -> None:
    with SYNC_LOCK:
        GOOGLE_SYNC_STATE.update(updates)


def sync_all_to_google(folder: str | None = None) -> dict[str, Any]:
    root = archive_root()
    records = [
        record for record in scan_recordings(root)
        if not record.get("trashed_at")
        and (not folder or safe_folder_name(record.get("local_folder") or "Inbox") == folder)
    ]
    client = GoogleDriveClient()
    google = google_settings()
    if google["granted_scopes"] and "https://www.googleapis.com/auth/drive.file" not in google["granted_scopes"].split():
        message = (
            "Google did not grant Drive access. Enable the Google Drive API, add "
            "https://www.googleapis.com/auth/drive.file under Google Auth Platform → Data Access, "
            "then Disconnect and Connect Google again."
        )
        set_google_sync_state(running=False, current=0, total=len(records), synced=0, skipped=0,
                              errors=[message], message=message, finished_at=now_iso())
        return {"ok": False, "total": len(records), "synced": 0, "skipped": 0,
                "errors": [message], "finished_at": now_iso()}
    set_google_sync_state(
        running=True, current=0, total=len(records), synced=0, skipped=0,
        errors=[], message=f"Syncing {len(records)} recording(s) to Google Docs…",
        finished_at=None,
    )
    synced = skipped = 0
    errors: list[str] = []
    try:
        for index, meta in enumerate(records, start=1):
            set_google_sync_state(current=index, message=f"Google Docs {index} of {len(records)}: {meta.get('title')}")
            try:
                updated = sync_recording_to_google(meta, root, client)
                if updated.get("_google_skipped"):
                    skipped += 1
                else:
                    synced += 1
            except Exception as exc:
                errors.append(f"{meta.get('title')}: {exc}")
                if "insufficient authentication scopes" in str(exc).lower() or "has not been used in project" in str(exc).lower():
                    errors.append(
                        "Stopped early: enable the Google Drive API in the OAuth client's project. "
                        "If the drive.file scope was missing, also add it under Google Auth Platform → Data Access, "
                        "then Disconnect and Connect Google again."
                    )
                    break
            set_google_sync_state(synced=synced, skipped=skipped, errors=errors[-50:])
        result = {
            "ok": not errors, "total": len(records), "synced": synced,
            "skipped": skipped, "errors": errors, "finished_at": now_iso(),
        }
        save_google_settings({"last_sync_at": result["finished_at"], "last_sync_result": result})
        set_google_sync_state(
            running=False, finished_at=result["finished_at"], errors=errors[-50:],
            message=(
                f"Google Docs sync complete: {synced} synced, {skipped} already current"
                + (f", {len(errors)} error(s)." if errors else ".")
            ),
        )
        return result
    except Exception as exc:
        set_google_sync_state(running=False, message=str(exc), errors=[str(exc)], finished_at=now_iso())
        raise


def start_google_sync_async(folder: str | None = None) -> bool:
    with SYNC_LOCK:
        if GOOGLE_SYNC_STATE.get("running"):
            return False
        GOOGLE_SYNC_STATE["running"] = True
        GOOGLE_SYNC_STATE["message"] = "Starting Google Docs sync…"

    def run() -> None:
        try:
            sync_all_to_google(folder)
        except Exception:
            traceback.print_exc()

    threading.Thread(target=run, daemon=True, name="pocket-google-sync").start()
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = f"PocketArchive/{VERSION}"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[{datetime.now():%H:%M:%S}] {self.address_string()} {fmt % args}\n")

    def send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, message: str, status: int = 400) -> None:
        self.send_json({"ok": False, "error": message}, status=status)

    def read_json_body(self, max_bytes: int = 2_000_000) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > max_bytes:
            raise ValueError("Request is too large.")
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        return data

    def check_mutation_request(self) -> bool:
        # The UI sends this header; it blocks ordinary cross-site form posts.
        if self.headers.get("X-Pocket-Archive") != "1":
            self.send_error_json("Missing local app request header.", 403)
            return False
        return True

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/" or path == "/index.html":
                return self.serve_static("index.html")
            if path.startswith("/static/"):
                return self.serve_static(path.removeprefix("/static/"))
            if path == "/oauth/google/callback":
                return self.api_google_callback(query)
            if path == "/api/status":
                return self.api_status()
            if path == "/api/recordings":
                return self.api_recordings(query)
            match = re.fullmatch(r"/api/recordings/([^/]+)", path)
            if match:
                return self.api_recording(urllib.parse.unquote(match.group(1)))
            match = re.fullmatch(r"/api/recordings/([^/]+)/(audio|download|bundle)", path)
            if match:
                return self.api_recording_file(
                    urllib.parse.unquote(match.group(1)), match.group(2), query
                )
            self.send_error_json("Not found.", 404)
        except BrokenPipeError:
            pass
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(str(exc), 500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if not self.check_mutation_request():
                return
            if path == "/api/settings":
                return self.api_settings()
            if path == "/api/test-connection":
                return self.api_test_connection()
            if path == "/api/sync":
                body = self.read_json_body()
                cfg = load_config()
                if not cfg.get("api_key"):
                    return self.send_error_json("Add your Pocket API key in Settings first.", 400)
                started = start_sync_async(
                    force_audio=bool(body.get("force_audio")),
                    full_refresh=bool(body.get("full_refresh")),
                    include_trashed=bool(body.get("include_trashed")),
                )
                return self.send_json({"ok": True, "started": started, "sync": SYNC_STATE})
            if path == "/api/google/auth-url":
                try:
                    return self.send_json({"ok": True, "url": google_auth_url()})
                except Exception as exc:
                    return self.send_error_json(str(exc), 400)
            if path == "/api/google/disconnect":
                google = google_settings()
                token_to_revoke = google["refresh_token"] or google["access_token"]
                if token_to_revoke:
                    try:
                        http_json_request(
                            "https://oauth2.googleapis.com/revoke",
                            method="POST",
                            data=urllib.parse.urlencode({"token": token_to_revoke}).encode(),
                            headers={"Content-Type": "application/x-www-form-urlencoded"},
                        )
                    except Exception:
                        pass
                save_google_settings({"refresh_token": "", "access_token": "", "access_token_expires_at": 0, "email": "", "granted_scopes": ""})
                return self.send_json({"ok": True, "message": "Google disconnected. Docs already created in Drive were not deleted."})
            if path == "/api/google/sync":
                body = self.read_json_body()
                try:
                    google_access_token()
                except Exception as exc:
                    return self.send_error_json(str(exc), 400)
                started = start_google_sync_async(str(body.get("folder") or "") or None)
                return self.send_json({"ok": True, "started": started, "google_sync": GOOGLE_SYNC_STATE})
            if path == "/api/compress-audio":
                started = start_compression_async()
                return self.send_json({"ok": True, "started": started, "compression": COMPRESSION_STATE})
            if path == "/api/folders":
                body = self.read_json_body()
                root = archive_root()
                folder = safe_folder_name(body.get("name"), fallback="")
                if not folder:
                    return self.send_error_json("Enter a folder name.")
                (root / folder).mkdir(parents=True, exist_ok=True)
                return self.send_json({"ok": True, "folder": folder})
            if path == "/api/folders/rename":
                return self.api_rename_folder()
            if path == "/api/import":
                return self.api_import()
            match = re.fullmatch(r"/api/recordings/([^/]+)/(update|trash|restore|delete|reveal|refresh|google-sync)", path)
            if match:
                return self.api_recording_action(urllib.parse.unquote(match.group(1)), match.group(2))
            self.send_error_json("Not found.", 404)
        except BrokenPipeError:
            pass
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(str(exc), 500)

    def serve_static(self, name: str) -> None:
        safe = Path(name)
        if safe.is_absolute() or ".." in safe.parts:
            return self.send_error_json("Not found.", 404)
        path = STATIC_DIR / safe
        if not path.exists() or not path.is_file():
            return self.send_error_json("Not found.", 404)
        data = path.read_bytes()
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix in {".html", ".css", ".js"}:
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def api_status(self) -> None:
        cfg = load_config()
        root = archive_root(cfg)
        records = scan_recordings(root)
        active = [r for r in records if not r.get("trashed_at")]
        total_bytes = 0
        for record in active:
            record_dir = Path(record["_dir"])
            for filename in (record.get("files") or {}).values():
                if filename:
                    path = record_dir / str(filename)
                    if path.exists():
                        total_bytes += path.stat().st_size
        tags: dict[str, int] = {}
        for record in active:
            names = [t.get("name") for t in record.get("tags") or [] if isinstance(t, dict)]
            names += list(record.get("local_tags") or [])
            for name in names:
                if name:
                    tags[str(name)] = tags.get(str(name), 0) + 1
        self.send_json(
            {
                "ok": True,
                "app": APP_NAME,
                "version": VERSION,
                "configured": bool(cfg.get("api_key")),
                "api_key_masked": ("pk_…" + str(cfg["api_key"])[-4:]) if cfg.get("api_key") else "",
                "archive_path": str(root),
                "archive_path_setting": cfg.get("archive_path"),
                "auto_sync_minutes": cfg.get("auto_sync_minutes"),
                "download_audio": bool(cfg.get("download_audio", True)),
                "compress_audio": bool(cfg.get("compress_audio", True)),
                "audio_bitrate_kbps": int(cfg.get("audio_bitrate_kbps") or 32),
                "audio_compressor": audio_compressor(),
                "compression": COMPRESSION_STATE,
                "google": public_google_status(cfg),
                "host": cfg.get("host"),
                "port": cfg.get("port"),
                "local_url": f"http://127.0.0.1:{int(cfg.get('port') or DEFAULT_PORT)}",
                "network_url": (
                    f"http://{local_network_ip()}:{int(cfg.get('port') or DEFAULT_PORT)}"
                    if local_network_ip() else None
                ),
                "last_sync_at": cfg.get("last_sync_at"),
                "last_sync_result": cfg.get("last_sync_result"),
                "sync": SYNC_STATE,
                "stats": {
                    "recordings": len(active),
                    "trashed": len(records) - len(active),
                    "hours": round(sum(float(r.get("duration") or 0) for r in active) / 3600, 2),
                    "bytes": total_bytes,
                    "audio_bytes": sum(
                        int(folder.get("audio_bytes") or 0)
                        for folder in list_local_folders(root, records)
                    ),
                    "missing_audio": sum(1 for r in active if not r.get("has_audio")),
                    "missing_summary": sum(1 for r in active if not r.get("has_summary")),
                    "missing_transcript": sum(1 for r in active if not r.get("has_transcript")),
                    "favorites": sum(1 for r in active if r.get("favorite")),
                },
                "folders": list_local_folders(root, records),
                "tags": [{"name": k, "count": v} for k, v in sorted(tags.items(), key=lambda x: x[0].lower())],
            }
        )

    def api_recordings(self, query: dict[str, list[str]]) -> None:
        root = archive_root()
        records = scan_recordings(root)
        q = (query.get("q") or [""])[0].strip().lower()
        folder = (query.get("folder") or [""])[0]
        tag = (query.get("tag") or [""])[0].lower()
        view = (query.get("view") or ["all"])[0]
        sort = (query.get("sort") or ["newest"])[0]
        filtered = []
        for meta in records:
            if view == "trash":
                if not meta.get("trashed_at"):
                    continue
            elif meta.get("trashed_at"):
                continue
            if view == "favorites" and not meta.get("favorite"):
                continue
            if view == "missing" and meta.get("has_audio") and meta.get("has_summary") and meta.get("has_transcript"):
                continue
            if folder and safe_folder_name(meta.get("local_folder") or "Inbox") != folder:
                continue
            tag_names = [str(t.get("name", "")).lower() for t in meta.get("tags") or [] if isinstance(t, dict)]
            tag_names += [str(x).lower() for x in meta.get("local_tags") or []]
            if tag and tag not in tag_names:
                continue
            record = public_record(meta, root)
            if q:
                record_dir = Path(meta["_dir"])
                haystack_parts = [
                    str(meta.get("title") or ""),
                    " ".join(tag_names),
                    " ".join(str(a.get("text") or "") for a in meta.get("action_items") or []),
                    " ".join(str(s.get("text") or "") for s in meta.get("transcript_segments") or []),
                    read_text_file(record_dir / "summary.md"),
                    read_text_file(record_dir / "notes.md"),
                ]
                haystack = "\n".join(haystack_parts)
                if q not in haystack.lower():
                    continue
                pos = haystack.lower().find(q)
                start = max(0, pos - 90)
                record["snippet"] = re.sub(r"\s+", " ", haystack[start : pos + len(q) + 140]).strip()
            # The list does not need every transcript segment or full summary.
            record.pop("transcript_segments", None)
            record.pop("summary_markdown", None)
            filtered.append(record)
        if sort == "oldest":
            filtered.sort(key=lambda r: str(r.get("recording_at") or ""))
        elif sort == "title":
            filtered.sort(key=lambda r: str(r.get("title") or "").lower())
        elif sort == "longest":
            filtered.sort(key=lambda r: float(r.get("duration") or 0), reverse=True)
        else:
            filtered.sort(key=lambda r: str(r.get("recording_at") or ""), reverse=True)
        self.send_json({"ok": True, "recordings": filtered, "count": len(filtered)})

    def api_recording(self, recording_id: str) -> None:
        root = archive_root()
        meta = find_record(recording_id, root)
        if not meta:
            return self.send_error_json("Recording not found in the local archive.", 404)
        self.send_json({"ok": True, "recording": public_record(meta, root, include_content=True)})

    def api_recording_file(self, recording_id: str, action: str, query: dict[str, list[str]]) -> None:
        root = archive_root()
        meta = find_record(recording_id, root)
        if not meta:
            return self.send_error_json("Recording not found.", 404)
        record_dir = Path(meta["_dir"])
        files = meta.get("files") or {}
        if action == "bundle":
            return self.send_bundle(meta, record_dir)
        kind = "audio" if action == "audio" else (query.get("kind") or ["summary"])[0]
        filename = files.get(kind)
        if kind == "notes":
            filename = "notes.md"
        if not filename:
            return self.send_error_json(f"No local {kind} file for this recording.", 404)
        path = record_dir / str(filename)
        if not path.exists() or not path.is_file():
            return self.send_error_json(f"The local {kind} file is missing.", 404)
        download = action == "download"
        self.send_file(path, download=download)

    def send_bundle(self, meta: dict[str, Any], record_dir: Path) -> None:
        tmp_dir = archive_root() / ".tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = tmp_dir / f"bundle-{uuid.uuid4().hex}.zip"
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(record_dir.iterdir()):
                    if path.is_file() and not path.name.endswith(".part"):
                        zf.write(path, arcname=f"{record_dir.name}/{path.name}")
            download_name = slugify(str(meta.get("title") or "recording")) + ".zip"
            self.send_file(tmp, download=True, download_name=download_name)
        finally:
            tmp.unlink(missing_ok=True)

    def send_file(self, path: Path, download: bool = False, download_name: str | None = None) -> None:
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".md":
            ctype = "text/markdown; charset=utf-8"
        elif path.suffix == ".txt":
            ctype = "text/plain; charset=utf-8"
        range_header = self.headers.get("Range") or ""
        start, end, status = 0, size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if match and size:
            if match.group(1):
                start = int(match.group(1))
            if match.group(2):
                end = min(size - 1, int(match.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = 206
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            name = download_name or path.name
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        with path.open("rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(1024 * 256, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def api_google_callback(self, query: dict[str, list[str]]) -> None:
        error = (query.get("error") or [""])[0]
        if error:
            message = (query.get("error_description") or [error])[0]
            return self.send_google_callback_page(False, f"Google sign-in was not completed: {message}")
        try:
            google = complete_google_oauth(
                (query.get("code") or [""])[0],
                (query.get("state") or [""])[0],
            )
        except Exception as exc:
            return self.send_google_callback_page(False, str(exc))
        return self.send_google_callback_page(
            True,
            f"Connected to Google as {google.get('email') or 'your Google account'}. You can close this tab and return to Pocket Archive Settings.",
        )

    def send_google_callback_page(self, ok: bool, message: str) -> None:
        title = "Google connected" if ok else "Google connection failed"
        body = f"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
        <style>body{{font-family:system-ui,sans-serif;background:#f3eee7;color:#231c18;padding:48px}}main{{max-width:640px;margin:auto;background:#fffcf7;border:1px solid #ded3c7;padding:32px}}a{{color:#c2410c;font-weight:700}}</style></head>
        <body><main><h1>{title}</h1><p>{html.escape(message)}</p><p><a href="/">Return to Pocket Archive</a></p></main></body></html>""".encode()
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def api_settings(self) -> None:
        body = self.read_json_body()
        cfg = load_config()
        if body.get("remove_api_key"):
            cfg["api_key"] = ""
        elif str(body.get("api_key") or "").strip():
            key = str(body["api_key"]).strip()
            if not key.startswith("pk_"):
                return self.send_error_json("Pocket API keys start with pk_.")
            cfg["api_key"] = key
        if "archive_path" in body and str(body["archive_path"]).strip():
            cfg["archive_path"] = str(body["archive_path"]).strip()
        if "auto_sync_minutes" in body:
            try:
                cfg["auto_sync_minutes"] = max(0, min(10080, int(body["auto_sync_minutes"])))
            except (TypeError, ValueError):
                return self.send_error_json("Auto-sync must be a number of minutes.")
        if "download_audio" in body:
            cfg["download_audio"] = bool(body["download_audio"])
        if "compress_audio" in body:
            cfg["compress_audio"] = bool(body["compress_audio"])
        if "audio_bitrate_kbps" in body:
            try:
                cfg["audio_bitrate_kbps"] = max(16, min(128, int(body["audio_bitrate_kbps"])))
            except (TypeError, ValueError):
                return self.send_error_json("Audio bitrate must be a number.")
        if "host" in body:
            host = str(body["host"]).strip()
            if host not in {"127.0.0.1", "0.0.0.0"}:
                return self.send_error_json("Host must be 127.0.0.1 (this Mac only) or 0.0.0.0 (home network).")
            cfg["host"] = host
        if "port" in body:
            try:
                port = int(body["port"])
            except (TypeError, ValueError):
                return self.send_error_json("Port must be a number.")
            if not 1024 <= port <= 65535:
                return self.send_error_json("Port must be between 1024 and 65535.")
            cfg["port"] = port
        if any(k in body for k in ("google_client_id", "google_client_secret", "google_root_folder_name",
                                    "google_auto_sync", "google_include_transcript", "remove_google_client_secret")):
            google = google_settings(cfg)
            if "google_client_id" in body:
                google["client_id"] = str(body.get("google_client_id") or "").strip()
            if str(body.get("google_client_secret") or "").strip():
                google["client_secret"] = str(body["google_client_secret"]).strip()
            if body.get("remove_google_client_secret"):
                google["client_secret"] = ""
                google["refresh_token"] = ""
                google["access_token"] = ""
            if "google_root_folder_name" in body:
                new_root = safe_folder_name(body.get("google_root_folder_name"), fallback="Pocket Archive")
                if new_root != google["root_folder_name"]:
                    google["root_folder_name"] = new_root
                    google["root_folder_id"] = ""
                    google["folder_ids"] = {}
            if "google_auto_sync" in body:
                google["auto_sync"] = bool(body["google_auto_sync"])
            if "google_include_transcript" in body:
                google["include_transcript"] = bool(body["google_include_transcript"])
            cfg["google"] = google
        save_config(cfg)
        archive_root(cfg)
        self.send_json({"ok": True, "configured": bool(cfg.get("api_key")), "restart_required": True})

    def api_test_connection(self) -> None:
        body = self.read_json_body()
        cfg = load_config()
        key = str(body.get("api_key") or cfg.get("api_key") or "").strip()
        try:
            client = PocketClient(key)
            items, pagination = client.list_recordings_page(page=1, limit=1)
            total = pagination.get("total")
            self.send_json(
                {
                    "ok": True,
                    "message": f"Connected to Pocket. {total if isinstance(total, int) else 'Your'} recording(s) are visible to this key.",
                    "total": total,
                    "sample_title": items[0].get("title") if items else None,
                }
            )
        except PocketAPIError as exc:
            self.send_error_json(str(exc), exc.status or 400)

    def api_rename_folder(self) -> None:
        body = self.read_json_body()
        old = safe_folder_name(body.get("old"), fallback="")
        new = safe_folder_name(body.get("new"), fallback="")
        if not old or not new or old == new:
            return self.send_error_json("Enter a different folder name.")
        root = archive_root()
        old_path, new_path = root / old, root / new
        if not old_path.exists():
            return self.send_error_json("Folder not found.", 404)
        if new_path.exists():
            return self.send_error_json("That folder already exists.")
        old_path.rename(new_path)
        for meta in scan_recordings(root):
            if safe_folder_name(meta.get("local_folder") or "") == old:
                meta["local_folder"] = new
                stored = {k: v for k, v in meta.items() if not k.startswith("_")}
                atomic_write_json(Path(meta["_dir"]) / "metadata.json", stored)
        self.send_json({"ok": True, "folder": new})

    def api_import(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 750_000_000:
            return self.send_error_json("That import is too large.", 413)
        body = self.rfile.read(length)
        fields, files = parse_multipart(body, self.headers.get("Content-Type") or "")
        meta = import_recording(archive_root(), fields, files)
        self.send_json({"ok": True, "recording": public_record(meta, archive_root(), include_content=True)})

    def api_recording_action(self, recording_id: str, action: str) -> None:
        root = archive_root()
        meta = find_record(recording_id, root)
        if not meta:
            return self.send_error_json("Recording not found.", 404)
        body = self.read_json_body() if int(self.headers.get("Content-Length") or 0) else {}
        if action == "refresh":
            try:
                refreshed = refresh_recording_from_pocket(recording_id)
            except Exception as exc:
                return self.send_error_json(str(exc), 502)
            return self.send_json({"ok": True, "recording": refreshed, "message": "Refreshed from Pocket; local audio was replaced with Pocket's current version."})
        if action == "google-sync":
            try:
                updated = sync_recording_to_google(meta, root, force=bool(body.get("force", True)))
            except Exception as exc:
                return self.send_error_json(str(exc), 502)
            return self.send_json({
                "ok": True,
                "recording": public_record(updated, root, include_content=True),
                "message": "Synced to Google Docs.",
            })
        if action == "update":
            updated = update_record(meta, body, root)
            return self.send_json({"ok": True, "recording": public_record(updated, root, include_content=True)})
        if action == "trash":
            record_dir = Path(meta["_dir"])
            trash_dir = root / ".trash"
            trash_dir.mkdir(parents=True, exist_ok=True)
            destination = trash_dir / f"{datetime.now():%Y%m%d-%H%M%S}_{record_dir.name}"
            shutil.move(str(record_dir), str(destination))
            meta["original_local_folder"] = meta.get("local_folder") or "Inbox"
            meta["trashed_at"] = now_iso()
            stored = {k: v for k, v in meta.items() if not k.startswith("_")}
            atomic_write_json(destination / "metadata.json", stored)
            return self.send_json({"ok": True, "message": "Moved to local trash. Pocket was not changed."})
        if action == "restore":
            if not meta.get("trashed_at"):
                return self.send_error_json("This recording is not in trash.")
            meta.pop("trashed_at", None)
            restored = move_record_to_folder(meta, str(meta.get("original_local_folder") or "Inbox"), root)
            return self.send_json({"ok": True, "recording": public_record(restored, root, include_content=True)})
        if action == "delete":
            if not meta.get("trashed_at"):
                return self.send_error_json("Move the recording to trash before permanently deleting the local copy.")
            if body.get("confirm") != "DELETE":
                return self.send_error_json("Permanent deletion was not confirmed.")
            shutil.rmtree(Path(meta["_dir"]))
            return self.send_json({"ok": True, "message": "Local copy permanently deleted. Pocket was not changed."})
        if action == "reveal":
            record_dir = Path(meta["_dir"])
            try:
                if sys.platform == "darwin":
                    subprocess.Popen(["open", str(record_dir)])
                elif sys.platform == "win32":
                    subprocess.Popen(["explorer", str(record_dir)])
                elif sys.platform.startswith("linux"):
                    subprocess.Popen(["xdg-open", str(record_dir)])
                else:
                    return self.send_json({"ok": True, "message": str(record_dir), "path": str(record_dir)})
            except Exception as exc:
                return self.send_error_json(f"Could not open the folder: {exc}", 500)
            return self.send_json({"ok": True, "message": "Opened the recording folder.", "path": str(record_dir)})
        self.send_error_json("Unknown action.", 404)


def main() -> None:
    cfg = load_config()
    root = archive_root(cfg)
    host = str(cfg.get("host") or DEFAULT_HOST)
    port = int(cfg.get("port") or DEFAULT_PORT)
    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=auto_sync_loop, daemon=True, name="pocket-auto-sync").start()
    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    print(f"{APP_NAME} {VERSION}")
    print(f"Open: http://{display_host}:{port}")
    if host == "0.0.0.0" and local_network_ip():
        print(f"Home network: http://{local_network_ip()}:{port}")
    print(f"Archive: {root}")
    https_context()
    print(f"HTTPS certificates: {_HTTPS_CONTEXT_SOURCE}")
    if host == "0.0.0.0":
        print("Warning: home-network access is on and there is no login. Anyone on your LAN can open the archive.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
