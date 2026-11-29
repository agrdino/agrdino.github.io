import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from errno import EADDRINUSE
from http.client import HTTPConnection, HTTPException, HTTPResponse
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
from threading import Lock, Thread
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

from progress import ProgressTimeout, stream_command
from storage import Storage, StorageError, folder
from tiktok import CALLBACK, OAUTH_COOKIE, SCOPES, TikTok, TikTokError


ROOT: Path = Path(__file__).resolve().parent
STORAGE: Storage
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
JOB_ROUTE = re.compile(r"/api/jobs/([a-f0-9]{16})(/cut)?")
SOURCE_ROUTE = re.compile(r"/source/([a-f0-9]{16})")
OUTPUT_ROUTE = re.compile(r"/output/([a-f0-9]{16})/(phan-\d{2}\.mp4)")
TIKTOK_CLIP_ROUTE = re.compile(r"/api/tiktok/clip/([a-f0-9]{16})/([1-9][0-9]?)/(prepare|send|status)")
WEB_ROUTES: dict[str, str] = {
    "/": "index.html",
    "/index.html": "index.html",
    "/favicon.ico": "favicon.ico",
    "/web/app.css": "web/app.css",
    "/web/app.js": "web/app.js",
    "/web/tiktok.js": "web/tiktok.js",
    "/docs/": "docs/index.html",
    "/docs/index.html": "docs/index.html",
    "/docs/guide.html": "docs/guide.html",
    "/docs/terms.html": "docs/terms.html",
    "/docs/privacy.html": "docs/privacy.html",
    "/docs/site.css": "docs/site.css",
}
WEB_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".ico": "image/x-icon",
}
PAGE_POLICY: str = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
VIDEO_STREAM = re.compile(r"Stream .* Video: (\w+)")
AUDIO_STREAM = re.compile(r"Stream .* Audio: (\w+)")
LOCK = Lock()
WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yovidtik")
ACTIVE: str | None = None
FFMPEG: str = ""
DOWNLOADER: list[str] = []


class VideoError(Exception):
    pass


def youtube_url(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        raise VideoError("Hãy nhập link của một video YouTube.")
    raw = raw.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        url = urlsplit(raw)
        if url.scheme not in ("http", "https") or url.username or url.password or url.port:
            raise ValueError
        parts: list[str] = [part for part in url.path.split("/") if part]
        video_id: str = ""
        if url.hostname == "youtu.be" and len(parts) == 1:
            video_id = parts[0]
        elif url.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if parts == ["watch"]:
                video_id = parse_qs(url.query).get("v", [""])[0]
            elif len(parts) == 2 and parts[0] in {"shorts", "live", "embed"}:
                video_id = parts[1]
        if not VIDEO_ID.fullmatch(video_id):
            raise ValueError
    except ValueError:
        raise VideoError("Link YouTube chưa hợp lệ.") from None
    return f"https://www.youtube.com/watch?v={video_id}"


def find_tools() -> tuple[str, list[str]]:
    ffmpeg: str | None = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg")
    if not ffmpeg:
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            raise VideoError("Cần cài FFmpeg hoặc gói imageio-ffmpeg.") from None
    downloader: str | None = os.getenv("YTDLP_BIN") or shutil.which("yt-dlp")
    if downloader:
        return ffmpeg, [downloader]
    if importlib.util.find_spec("yt_dlp"):
        return ffmpeg, [sys.executable, "-m", "yt_dlp"]
    raise VideoError("Cần cài yt-dlp vào môi trường Python của YoVidTik.")


def run(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        raise VideoError("Không tìm thấy công cụ tải hoặc cắt video.") from None
    except subprocess.TimeoutExpired:
        raise VideoError("Quá thời gian chờ xử lý video.") from None


def checked_run(command: list[str], timeout: int, message: str) -> None:
    result = run(command, timeout)
    if result.returncode:
        print(result.stderr.strip(), file=sys.stderr, flush=True)
        raise VideoError(message)


def yt_ffmpeg() -> str | None:
    binary = Path(FFMPEG)
    if binary.stem.lower() == "ffmpeg":
        return FFMPEG
    if os.name != "nt" or not binary.is_file():
        return None
    alias: Path = STORAGE.internal / "ffmpeg.exe"
    if not alias.is_file():
        try:
            os.link(binary, alias)
        except OSError:
            return None
    return str(alias)


def progress_run(command: list[str], report: Callable[[str], bool], message: str) -> None:
    try:
        status, tail = stream_command(command, 2400, report)
    except FileNotFoundError:
        raise VideoError("Không tìm thấy công cụ tải hoặc cắt video.") from None
    except ProgressTimeout:
        raise VideoError("Quá thời gian chờ xử lý video.") from None
    if status:
        print(tail, file=sys.stderr, flush=True)
        raise VideoError(message)


def download_source(job: dict) -> tuple[str, int]:
    job_dir: Path = cache_job(job)
    ffmpeg: str | None = yt_ffmpeg()
    progressive: str = "b[height<=1080][ext=mp4][vcodec^=avc1]/b[height<=1080]/b"
    selection: str = f"bv[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/{progressive}" if ffmpeg else progressive
    command: list[str] = DOWNLOADER + [
        "--ignore-config", "--no-playlist", "--newline", "--progress", "--progress-delta", "0.25",
        "--no-cache-dir", "--no-warnings", "--socket-timeout", "20", "--retries", "2", "--fragment-retries", "2",
        "--match-filters", "!is_live & !is_upcoming", "--format", selection,
        "--progress-template", "download:yovidtik-progress:%(progress)j",
        "--print", "after_move:yovidtik-file:%(filepath)j", "--print", "after_move:yovidtik-title:%(title)j",
        "--output", str(job_dir / "download.%(ext)s"),
    ]
    if ffmpeg:
        command.extend(["--ffmpeg-location", ffmpeg, "--merge-output-format", "mp4"])
    node: str | None = shutil.which("node")
    if node:
        command.extend(["--js-runtimes", f"node:{node}"])

    metadata: dict[str, str] = {}
    streams: dict[str, int] = {}

    def report(line: str) -> bool:
        key, _, value = line.partition(":")
        if key not in {"yovidtik-progress", "yovidtik-file", "yovidtik-title"}:
            return False
        try:
            data = json.loads(value)
        except ValueError:
            return True
        if key != "yovidtik-progress":
            if isinstance(data, str):
                metadata[key] = data
            return True
        if not isinstance(data, dict):
            return True
        stream: str = str(data.get("filename") or "")
        index: int = streams.setdefault(stream, len(streams) + 1)
        total = data.get("total_bytes") or data.get("total_bytes_estimate")
        downloaded = data.get("downloaded_bytes")
        label: str = "Đang tải video…" if index == 1 else f"Đang tải luồng {index}…"
        percent: int | None = None
        if data.get("status") == "finished":
            percent = 100
            label = "Đang chuẩn bị video nguồn…"
        elif isinstance(total, (int, float)) and total > 0 and isinstance(downloaded, (int, float)):
            percent = max(0, min(99, int(downloaded * 100 / total)))
        set_progress(job, percent, label)
        return True

    failure: str = "Không tải được video từ YouTube. Hãy kiểm tra link, quyền xem và kết nối mạng."
    progress_run(command + ["--", job["url"]], report, failure)
    downloaded: Path = Path(metadata.get("yovidtik-file", "")).resolve()
    title: str = metadata.get("yovidtik-title", "Video YouTube")
    if downloaded.parent != job_dir.resolve() or not downloaded.is_file():
        raise VideoError(failure)
    set_progress(job, None, "Đang chuẩn bị video để xem trước…")

    source: Path = job_dir / "source.mp4"
    original = probe(downloaded)
    if downloaded.suffix.lower() == ".mp4" and original[1] == "h264" and original[2] in {None, "aac"}:
        downloaded.replace(source)
        return title, original[0]

    command = [
        FFMPEG, "-nostdin", "-y", "-v", "error", "-i", str(downloaded), "-map", "0:V:0", "-map", "0:a:0?",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(source),
    ]
    checked_run(command, 2400, "Không chuẩn bị được video nguồn để phát trong trình duyệt.")
    downloaded.unlink()
    return title, probe(source)[0]


def probe(path: Path) -> tuple[int, str, str | None]:
    result = run([FFMPEG, "-nostdin", "-hide_banner", "-i", str(path)], timeout=30)
    duration = DURATION.search(result.stderr)
    video = VIDEO_STREAM.search(result.stderr)
    audio = AUDIO_STREAM.search(result.stderr)
    if not duration or not video:
        raise VideoError("Không đọc được thời lượng hoặc hình ảnh của video.")
    hours, minutes, seconds = duration.groups()
    total_ms: int = round((int(hours) * 3600 + int(minutes) * 60 + float(seconds)) * 1000)
    if total_ms <= 0:
        raise VideoError("Video có thời lượng không hợp lệ.")
    return total_ms, video[1], audio[1] if audio else None


def split_ranges(milliseconds: int, count: int) -> list[dict]:
    if milliseconds < count * 250:
        raise VideoError("Video quá ngắn cho số phần đã chọn. Hãy giảm số phần.")
    return [
        {"number": index + 1, "start_ms": round(milliseconds * index / count), "end_ms": round(milliseconds * (index + 1) / count)}
        for index in range(count)
    ]


def clip_name(number: int) -> str:
    return f"phan-{number:02}.mp4"


def cache_job(job: dict) -> Path:
    return Path(job["cache_root"]) / job["id"]


def output_job(job: dict) -> Path:
    return Path(job["output_root"]) / job["id"]


def source_file(job: dict) -> Path:
    return Path(job["cache_root"]) / job.get("source_id", job["id"]) / "source.mp4"


def split_job(job: dict, count: int) -> dict:
    return {
        "status": "ready", "count": count, "parts": split_ranges(job["duration_ms"], count),
        "progress": 100, "error": "", "completed": 0,
    }


def refresh_job(job: dict) -> dict:
    if job["id"] == ACTIVE:
        return job
    if job["status"] == "downloading":
        job.update(status="error", error="Máy chủ đã dừng khi đang tải video. Hãy thử tải lại.")
        STORAGE.write_job(job)
    elif job["status"] == "cutting":
        target: Path = output_job(job)
        finished: bool = job["parts"] and all((target / clip_name(part["number"])).is_file() for part in job["parts"])
        job.update(status="done" if finished else "ready", completed=len(job["parts"]) if finished else 0, progress=100 if finished else None)
        job["error"] = "" if finished else "Máy chủ đã dừng khi đang cắt. Bạn có thể thử lại."
        STORAGE.write_job(job)
    return job


def update_job(job: dict, **changes: object) -> None:
    with LOCK:
        job.update(changes)
        STORAGE.write_job(job)


def set_progress(job: dict, progress: int | None, label: str) -> None:
    if job.get("progress") != progress or job.get("progress_label") != label:
        update_job(job, progress=progress, progress_label=label)


def download_job(job: dict) -> None:
    global ACTIVE
    directory: Path = cache_job(job)
    try:
        title, duration = download_source(job)
        details: dict = {"status": "downloaded", "title": title, "duration_ms": duration, "progress": 100}
        if job["count"]:
            try:
                details.update(split_job({**job, **details}, job["count"]))
            except VideoError as error:
                details.update(count=0, error=str(error))
        update_job(job, **details)
    except Exception as error:
        report_failure(job, error, "error")
        for path in directory.glob("download.*"):
            path.unlink(missing_ok=True)
        (directory / "source.mp4").unlink(missing_ok=True)
    finally:
        with LOCK:
            ACTIVE = None


def report_failure(job: dict, error: Exception, status: str) -> None:
    if not isinstance(error, VideoError):
        import traceback
        traceback.print_exc()
    message: str = str(error) if isinstance(error, VideoError) else "Xử lý video bị lỗi. Hãy kiểm tra log của YoVidTik."
    update_job(job, status=status, error=message, completed=0, progress=None)


def cut_job(job: dict) -> None:
    global ACTIVE
    target: Path = output_job(job)
    staging: Path = target.parent / f".yovidtik-{job['id']}-{secrets.token_hex(4)}"
    try:
        staging.mkdir()
        source: Path = source_file(job)
        speed: float = job["speed"]
        has_audio: bool = probe(source)[2] is not None
        video_filter: str = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        audio_options: list[str] = []
        if speed != 1:
            video_filter += f",setpts=(PTS-STARTPTS)/{speed:g}"
            if has_audio:
                audio_options = ["-af", f"atempo={speed:g}"]
        for part in job["parts"]:
            number: int = part["number"]
            label: str = f"Đang cắt phần {number}/{job['count']}…"
            set_progress(job, job["progress"], label)
            name: str = clip_name(number)
            start: float = part["start_ms"] / 1000
            length: float = (part["end_ms"] - part["start_ms"]) / 1000
            command: list[str] = [
                FFMPEG, "-nostdin", "-y", "-v", "error", "-nostats", "-stats_period", "0.25",
                "-progress", "pipe:1", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(source),
                "-t", f"{length / speed:.6f}", "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
                "-vf", video_filter, *audio_options, "-c:v", "libx264", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(staging / name),
            ]

            def report(line: str) -> bool:
                key, sep, value = line.partition("=")
                if key == "out_time_us" and value.lstrip("-").isdigit():
                    seconds: float = min(length, max(0, int(value) * speed / 1_000_000))
                    percent: int = min(99, int(100_000 * (start + seconds) / job["duration_ms"]))
                    set_progress(job, max(job["progress"], percent), label)
                return bool(sep and re.fullmatch(r"[A-Za-z0-9_]+", key))

            progress_run(command, report, f"Không cắt được phần {number}.")
            probe(staging / name)
            update_job(job, completed=number)
        staging.rename(target)
        update_job(job, status="done", progress=100, output_path=str(target))
    except Exception as error:
        if target.is_dir() and all((target / clip_name(part["number"])).is_file() for part in job["parts"]):
            update_job(job, status="done", error="", completed=len(job["parts"]), progress=100, output_path=str(target))
        else:
            report_failure(job, error, "ready")
    finally:
        try:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        finally:
            with LOCK:
                ACTIVE = None


def pick_directory(initial: Path) -> str:
    script: str = """
import sys
import tkinter as tk
from tkinter import filedialog
root = tk.Tk()
try:
    root.withdraw()
    root.attributes("-topmost", True)
    picked = filedialog.askdirectory(parent=root, initialdir=sys.argv[1], title="Chọn thư mục cho YoVidTik")
    if picked:
        print(picked)
finally:
    root.destroy()
"""
    result = run([sys.executable, "-X", "utf8", "-c", script, str(initial)], timeout=300)
    if result.returncode:
        raise VideoError("Không mở được hộp thoại chọn thư mục. Bạn có thể nhập đường dẫn trực tiếp.")
    picked: str = result.stdout.strip()
    return str(folder(picked)) if picked else ""


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if urlsplit(self.path).path == CALLBACK:
            self.log_message('"%s %s" %s %s', self.command, CALLBACK, code, size)
        else:
            super().log_request(code, size)

    def tiktok(self) -> TikTok:
        service: TikTok | None = self.server.tiktok
        if service is None:
            raise TikTokError("Dịch vụ TikTok chưa được khởi tạo.", 503)
        return service

    def tiktok_callback(self) -> None:
        query: dict = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        result: dict[str, str] = {"tiktok": "connected"}
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            nonce: str = cookies[OAUTH_COOKIE].value if OAUTH_COOKIE in cookies else ""
            self.tiktok().complete(query.get("state", [""])[0], nonce, query.get("code", [""])[0], "error" in query)
        except (CookieError, TikTokError) as error:
            result = {"tiktok": "error", "message": str(error) if isinstance(error, TikTokError) else "Phiên TikTok không hợp lệ."}
        self.send_response(303)
        self.send_header("Location", "/?" + urlencode(result))
        self.send_header("Set-Cookie", f"{OAUTH_COOKIE}=; Path={CALLBACK}; Max-Age=0; HttpOnly; SameSite=Lax")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()

    def tiktok_connect(self) -> None:
        url, nonce = self.tiktok().begin(self.headers.get("Host", "").lower())
        cookie: str = f"{OAUTH_COOKIE}={nonce}; Path={CALLBACK}; Max-Age=600; HttpOnly; SameSite=Lax"
        self.send_data(encode_json({"url": url}), "application/json; charset=utf-8", headers={"Set-Cookie": cookie})

    def tiktok_clip(self, job_id: str, number: int, action: str, payload: dict) -> None:
        mode: object = payload.get("mode")
        if not isinstance(mode, str) or mode not in SCOPES:
            raise TikTokError("Hãy chọn cách gửi clip sang TikTok.")
        service: TikTok = self.tiktok()
        with LOCK:
            job: dict | None = STORAGE.read_job(job_id)
            if not job or job["status"] != "done" or not any(part["number"] == number for part in job["parts"]):
                raise TikTokError("Không tìm thấy clip đã cắt.", 404)
            clip: Path = output_job(job) / clip_name(number)
            if action == "send":
                record: dict = service.queue(job_id, number, mode, clip, payload)
        if action == "send":
            self.json_response(record, 202)
        elif action == "status":
            self.json_response(service.status(job_id, number, mode))
        else:
            if not clip.is_file():
                raise TikTokError("Clip đã xuất không còn trên máy.", 404)
            self.json_response(service.prepare(job_id, number, mode, clip))

    def local_request(self) -> bool:
        port: int = self.server.server_port
        if self.headers.get("Host", "").lower() in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            return True
        self.json_response({"error": "Hãy mở YoVidTik từ địa chỉ localhost."}, 403)
        return False

    def do_GET(self) -> None:
        self.get_resource(head=False)

    def do_HEAD(self) -> None:
        self.get_resource(head=True)

    def get_resource(self, head: bool) -> None:
        if not self.local_request():
            return
        path: str = urlsplit(self.path).path
        if path == CALLBACK and not head:
            self.tiktok_callback()
            return
        if path == "/api/tiktok/account":
            service: TikTok | None = self.server.tiktok
            account: dict = service.account() if service is not None else {"configured": False, "connected": False}
            self.send_data(encode_json(account), "application/json; charset=utf-8", head=head)
            return
        if path == "/docs":
            self.send_response(308)
            self.send_header("Location", "/docs/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if asset := WEB_ROUTES.get(path):
            resource: Path = ROOT / asset
            try:
                content: bytes = resource.read_bytes()
            except FileNotFoundError:
                self.send_data(encode_json({"error": "Không tìm thấy dữ liệu."}), "application/json; charset=utf-8", 404, head=head)
                return
            policy: str = PAGE_POLICY if resource.suffix == ".html" else ""
            self.send_data(content, WEB_TYPES[resource.suffix], head=head, policy=policy)
            return
        if path == "/api/settings":
            with LOCK:
                payload: bytes = encode_json(STORAGE.settings())
            self.send_data(payload, "application/json; charset=utf-8", head=head)
            return
        if match := JOB_ROUTE.fullmatch(path):
            if not match[2]:
                with LOCK:
                    job = STORAGE.read_job(match[1])
                    payload = encode_json(refresh_job(job)) if job and job["status"] != "deleted" else None
                if payload is not None:
                    self.send_data(payload, "application/json; charset=utf-8", head=head)
                    return
        if match := SOURCE_ROUTE.fullmatch(path):
            with LOCK:
                job = STORAGE.read_job(match[1])
                source: Path | None = source_file(job) if job and job["status"] in {"downloaded", "ready", "cutting", "done"} else None
            if source and source.is_file():
                self.serve_file(source, head)
                return
        if match := OUTPUT_ROUTE.fullmatch(path):
            with LOCK:
                job = STORAGE.read_job(match[1])
                clip: Path | None = output_job(job) / match[2] if job and job["status"] == "done" else None
            if clip and clip.is_file():
                preview: bool = parse_qs(urlsplit(self.path).query).get("preview") == ["1"]
                self.serve_file(clip, head, download=not preview)
                return
        self.send_data(encode_json({"error": "Không tìm thấy dữ liệu."}), "application/json; charset=utf-8", 404, head=head)

    def do_POST(self) -> None:
        if not self.local_request():
            return
        if self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            self.json_response({"error": "Hãy gửi yêu cầu từ trang YoVidTik."}, 403)
            return
        path: str = urlsplit(self.path).path
        try:
            payload = self.read_payload()
            if path == "/api/jobs":
                self.create_job(payload)
            elif path == "/api/settings":
                self.save_settings(payload)
            elif path == "/api/settings/pick":
                self.choose_folder(payload)
            elif path == "/api/settings/purge":
                self.purge_videos(payload)
            elif path == "/api/tiktok/connect":
                self.tiktok_connect()
            elif path == "/api/tiktok/disconnect":
                self.tiktok().disconnect()
                self.json_response(self.tiktok().account())
            elif match := TIKTOK_CLIP_ROUTE.fullmatch(path):
                self.tiktok_clip(match[1], int(match[2]), match[3], payload)
            elif (match := JOB_ROUTE.fullmatch(path)) and match[2]:
                self.start_cut(match[1], payload)
            else:
                self.json_response({"error": "Không tìm thấy thao tác."}, 404)
        except TikTokError as error:
            self.json_response({"error": str(error), "code": error.code}, error.status)
        except (StorageError, VideoError) as error:
            self.json_response({"error": str(error)}, 400)

    def save_settings(self, payload: dict) -> None:
        cache: Path = folder(payload.get("cache"))
        output: Path = folder(payload.get("output"))
        with LOCK:
            if ACTIVE is not None:
                self.json_response({"error": "Hãy đợi thao tác tải hoặc cắt hoàn tất trước khi đổi thư mục."}, 409)
                return
            STORAGE.set_paths(cache, output)
            settings: dict = STORAGE.settings()
        self.json_response(settings)

    def choose_folder(self, payload: dict) -> None:
        kind = payload.get("kind")
        if kind not in ("cache", "output"):
            raise StorageError("Hãy chọn loại thư mục cần đổi.")
        with LOCK:
            initial: Path = STORAGE.cache if kind == "cache" else STORAGE.output
        self.json_response({"path": pick_directory(initial)})

    def purge_videos(self, payload: dict) -> None:
        if payload.get("confirm") is not True:
            raise StorageError("Cần xác nhận trước khi xóa video.")
        with LOCK:
            if ACTIVE is not None or (self.server.tiktok is not None and self.server.tiktok.sending):
                self.json_response({"error": "Hãy đợi thao tác tải, cắt hoặc gửi TikTok hoàn tất trước khi xóa."}, 409)
                return
            result: dict = STORAGE.purge()
        self.json_response(result)

    def read_payload(self) -> dict:
        if self.headers.get_content_type() != "application/json":
            raise VideoError("Yêu cầu phải ở định dạng JSON.")
        try:
            length: int = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except ValueError:
            raise VideoError("Dữ liệu gửi lên chưa hợp lệ.") from None

    def create_job(self, payload: dict) -> None:
        global ACTIVE
        mode = payload.get("mode", "split")
        if mode not in ("download", "split"):
            raise VideoError("Thao tác tải hoặc chia video chưa hợp lệ.")
        count = payload.get("count") if mode == "split" else 0
        if mode == "split" and (type(count) is not int or not 1 <= count <= 20):
            raise VideoError("Số phần phải là số nguyên từ 1 đến 20.")
        url: str = youtube_url(payload.get("url"))
        allow_download: bool = mode == "download" or "mode" not in payload or payload.get("allow_download") is True

        with LOCK:
            if ACTIVE is not None:
                self.json_response({"error": "Đang xử lý một video khác. Hãy chờ video đó hoàn tất."}, 409)
                return
            cached: dict | None = STORAGE.find_source(url)
            if cached and mode == "download":
                self.json_response(cached)
                return
            if not cached and not allow_download:
                self.json_response({"code": "download_required", "error": "Video nguồn chưa được tải xuống."}, 409)
                return
            if cached:
                parts: dict = split_job(cached, count)
                if cached["status"] != "done":
                    cached.update(parts)
                    STORAGE.write_job(cached)
                    self.json_response(cached)
                    return

            job_id: str = secrets.token_hex(8)
            job: dict = {
                "id": job_id, "url": url, "count": count, "status": "downloading", "title": "",
                "duration_ms": 0, "parts": [], "error": "", "completed": 0,
                "progress": None, "progress_label": "Đang tìm video trên YouTube…",
                "cache_root": str(STORAGE.cache), "output_root": str(STORAGE.output),
            }
            if cached:
                job.update(parts, title=cached["title"], duration_ms=cached["duration_ms"], cache_root=cached["cache_root"])
                job["source_id"] = cached.get("source_id", cached["id"])
                STORAGE.write_job(job)
                self.json_response(job)
                return
            try:
                cache_job(job).mkdir()
                STORAGE.write_job(job)
            except OSError as error:
                raise StorageError("Không ghi được vào thư mục cache. Hãy kiểm tra Cài đặt.") from error
            ACTIVE = job_id
            response: bytes = encode_json(job)
            WORKER.submit(download_job, job)
        self.send_data(response, "application/json; charset=utf-8", 202)

    def start_cut(self, job_id: str, payload: dict) -> None:
        global ACTIVE
        speed = payload.get("speed", 1)
        if type(speed) not in (int, float) or not 0.5 <= speed <= 2:
            raise VideoError("Tốc độ xuất video phải nằm trong khoảng 0,5× đến 2×.")
        with LOCK:
            job = STORAGE.read_job(job_id)
            if not job or job["status"] == "deleted":
                self.json_response({"error": "Không tìm thấy video để cắt."}, 404)
                return
            refresh_job(job)
            if job["status"] in {"cutting", "done"}:
                self.json_response(job)
                return
            if job["status"] != "ready" or not source_file(job).is_file():
                self.json_response({"error": "Video nguồn chưa sẵn sàng để cắt."}, 409)
                return
            if ACTIVE is not None:
                self.json_response({"error": "Đang xử lý một video khác. Hãy thử lại sau."}, 409)
                return
            job.update(status="cutting", error="", completed=0, progress=0, progress_label="Đang chuẩn bị cắt…", speed=float(speed))
            STORAGE.write_job(job)
            ACTIVE = job_id
            response: bytes = encode_json(job)
            WORKER.submit(cut_job, job)
        self.send_data(response, "application/json; charset=utf-8", 202)

    def serve_file(self, path: Path, head: bool, download: bool = False) -> None:
        try:
            source = path.open("rb")
        except FileNotFoundError:
            self.send_data(encode_json({"error": "Video không còn trên máy."}), "application/json; charset=utf-8", 404, head=head)
            return
        with source as file:
            size: int = os.fstat(file.fileno()).st_size
            start: int = 0
            end: int = size - 1
            requested: str | None = self.headers.get("Range")
            if requested:
                match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", requested)
                if match and match[1]:
                    start = int(match[1])
                    if match[2]:
                        end = min(end, int(match[2]))
                elif match and match[2]:
                    start = max(0, size - int(match[2]))
                if not match or not (match[1] or match[2]) or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            length: int = end - start + 1
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            if requested:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
            self.end_headers()
            if head:
                return
            file.seek(start)
            try:
                while length:
                    chunk: bytes = file.read(min(256 * 1024, length))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    length -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def json_response(self, body: dict, status: int = 200) -> None:
        self.send_data(encode_json(body), "application/json; charset=utf-8", status)

    def send_data(self, content: bytes, content_type: str, status: int = 200, head: bool = False, policy: str = "", headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if policy:
            self.send_header("Content-Security-Policy", policy)
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        if not head:
            self.wfile.write(content)


def encode_json(body: dict) -> bytes:
    return json.dumps(body, ensure_ascii=True).encode("utf-8")


class LocalServer(ThreadingHTTPServer):
    tiktok: TikTok | None = None
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def open_browser(url: str) -> None:
    try:
        if webbrowser.open(url, new=2):
            return
    except (OSError, webbrowser.Error):
        pass
    print(f"Không thể tự mở trình duyệt. Hãy mở {url}", flush=True)


def handle_bind_error(port: int, error: OSError, reopen: bool) -> None:
    if not port:
        raise error
    port_in_use: bool = error.errno == EADDRINUSE or getattr(error, "winerror", None) == 10048
    existing_app: bool = False
    connection: HTTPConnection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.connect()
        port_in_use = True
        if reopen:
            connection.request("GET", "/")
            response: HTTPResponse = connection.getresponse()
            if response.status == 200:
                page: bytes = response.read(4096)
                existing_app = b'src="web/app.js"' in page and b"<title>YoVidTik " in page
    except (OSError, HTTPException):
        pass
    finally:
        connection.close()
    if existing_app:
        url: str = f"http://127.0.0.1:{port}/"
        print(f"YoVidTik đang chạy tại {url}", flush=True)
        open_browser(url)
        return
    if port_in_use:
        raise VideoError(f"Cổng {port} đang được sử dụng. Hãy chạy start.cmd --port <cổng trống>.") from error
    raise error


def main() -> None:
    global STORAGE, FFMPEG, DOWNLOADER
    parser = argparse.ArgumentParser(description="YoVidTik - local YouTube preview and split")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--open-browser", action="store_true", help="Open YoVidTik in the default browser")
    options = parser.parse_args()
    try:
        try:
            server: LocalServer = LocalServer(("127.0.0.1", options.port), Handler)
        except OSError as error:
            handle_bind_error(options.port, error, options.open_browser)
            return
        with server:
            FFMPEG, DOWNLOADER = find_tools()
            STORAGE = Storage(ROOT, options.data_dir, options.output_dir)
            server.tiktok = TikTok(STORAGE.internal, server.server_port, lambda clip: probe(clip)[0])
            url: str = f"http://127.0.0.1:{server.server_port}/"
            print(f"YoVidTik: {url}", flush=True)
            print(f"Cache: {STORAGE.cache}\nOutput: {STORAGE.output}", flush=True)
            if options.open_browser:
                Thread(target=open_browser, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (VideoError, StorageError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
