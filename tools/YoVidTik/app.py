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
from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit
from urllib.request import url2pathname
import webbrowser

from progress import ProgressTimeout, stream_command
from storage import MEDIA_FILES, Storage, StorageError, folder
from tiktok import CALLBACK, OAUTH_COOKIE, SCOPES, TikTok, TikTokError


ROOT: Path = Path(__file__).resolve().parent
STORAGE: Storage
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
JOB_ROUTE = re.compile(r"/api/jobs/([a-f0-9]{16})(/cut|/split)?")
SOURCE_ROUTE = re.compile(r"/source/([a-f0-9]{16})")
OUTPUT_ROUTE = re.compile(r"/output/([a-f0-9]{16})/(phan-\d{2}\.mp4|am-thanh\.m4a|video-ghep-am-thanh\.mp4)")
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
LOCAL_VIDEO_FILTER: str = "*.mp4 *.mov *.m4v *.mkv *.webm *.avi *.mpeg *.mpg *.ts *.mts *.m2ts *.flv *.wmv *.ogv *.3gp"
LOCAL_VIDEO_FORMATS: str = "mov,matroska,webm,avi,mpeg,mpegts,flv,asf,ogg"
LOCAL_AUDIO_FILTER: str = LOCAL_VIDEO_FILTER + " *.m4a *.aac *.mp3 *.wav *.flac *.ogg *.opus *.aif *.aiff *.wma *.mka"
LOCAL_AUDIO_FORMATS: str = LOCAL_VIDEO_FORMATS + ",aac,mp3,wav,flac,aiff"
YOUTUBE_HOST: re.Pattern[str] = re.compile(r"(?:youtube\.com|www\.youtube\.com|m\.youtube\.com|youtu\.be)(?:[/:?#]|$)", re.IGNORECASE)
URL_SCHEME: re.Pattern[str] = re.compile(r"[a-z][a-z0-9+.-]+://", re.IGNORECASE)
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
    return ffmpeg, []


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


def download_media(job: dict, url: str, audio_only: bool = False) -> tuple[Path, str]:
    if not DOWNLOADER:
        raise VideoError("Cần cài yt-dlp vào môi trường Python của YoVidTik để tải từ YouTube.")
    job_dir: Path = cache_job(job)
    ffmpeg: str | None = yt_ffmpeg() if not audio_only else None
    progressive: str = "b[height<=1080][ext=mp4][vcodec^=avc1]/b[height<=1080]/b"
    selection: str = f"bv[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/{progressive}" if ffmpeg else progressive
    if audio_only:
        selection = "ba[ext=m4a]/ba/b"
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
        label: str = "Đang tải âm thanh từ YouTube…" if audio_only else "Đang tải video…"
        if index > 1:
            label = f"Đang tải luồng {index}…"
        percent: int | None = None
        if data.get("status") == "finished":
            percent = 100
            label = "Đang chuẩn bị âm thanh nguồn…" if audio_only else "Đang chuẩn bị video nguồn…"
        elif isinstance(total, (int, float)) and total > 0 and isinstance(downloaded, (int, float)):
            percent = max(0, min(99, int(downloaded * 100 / total)))
        set_progress(job, percent, label)
        return True

    failure: str = "Không tải được âm thanh từ YouTube." if audio_only else "Không tải được video từ YouTube."
    failure += " Hãy kiểm tra link, quyền xem và kết nối mạng."
    progress_run(command + ["--", url], report, failure)
    downloaded: Path = Path(metadata.get("yovidtik-file", "")).resolve()
    if downloaded.parent != job_dir.resolve() or not downloaded.is_file():
        raise VideoError(failure)
    return downloaded, metadata.get("yovidtik-title", "Video YouTube")


def prepare_source(job: dict, local: Path | None) -> tuple[str, int]:
    if local is None:
        original, title = download_media(job, job["url"])
    else:
        original, title = local, local.name
    set_progress(job, None, "Đang chuẩn bị video để xem trước…")

    source: Path = source_file(job)
    duration, video_codec, audio_codec = probe(original, LOCAL_VIDEO_FORMATS if local is not None else "")
    if local is None and original.suffix.lower() == ".mp4" and video_codec == "h264" and audio_codec in {None, "aac"}:
        original.replace(source)
        return title, duration

    input_options: list[str] = ["-format_whitelist", LOCAL_VIDEO_FORMATS] if local is not None else []
    command: list[str] = [
        FFMPEG, "-nostdin", "-y", "-v", "error", "-protocol_whitelist", "file", *input_options,
        "-i", str(original), "-map", "0:V:0", "-map", "0:a:0?",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(source),
    ]
    checked_run(command, 2400, "Không chuẩn bị được video nguồn để phát trong trình duyệt.")
    if local is None:
        original.unlink()
    return title, probe(source)[0]


def inspect_media(path: Path, formats: str = "") -> tuple[int, str | None, str | None]:
    input_options: list[str] = ["-format_whitelist", formats] if formats else []
    result = run([FFMPEG, "-nostdin", "-hide_banner", "-protocol_whitelist", "file", *input_options, "-i", str(path)], timeout=30)
    duration = DURATION.search(result.stderr)
    video = VIDEO_STREAM.search(result.stderr)
    audio = AUDIO_STREAM.search(result.stderr)
    if not duration:
        raise VideoError("Không đọc được thời lượng của tệp.")
    hours, minutes, seconds = duration.groups()
    total_ms: int = round((int(hours) * 3600 + int(minutes) * 60 + float(seconds)) * 1000)
    if total_ms <= 0:
        raise VideoError("Tệp có thời lượng không hợp lệ.")
    return total_ms, video[1] if video else None, audio[1] if audio else None


def probe(path: Path, formats: str = "") -> tuple[int, str, str | None]:
    duration, video, audio = inspect_media(path, formats)
    if not video:
        raise VideoError("Không đọc được hình ảnh của video.")
    return duration, video, audio


def part_count(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 20:
        raise VideoError("Số phần phải là số nguyên từ 1 đến 20.")
    return value


def split_ranges(milliseconds: int, count: int) -> list[dict]:
    if count > 1 and milliseconds < count * 250:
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
    parts: list[dict] = split_ranges(job["duration_ms"], count)
    if adjustment := job.get("adjustment"):
        if adjustment["kind"].endswith("_cut"):
            parts[-1]["adjustment"] = adjustment
        else:
            for part in parts:
                if part["end_ms"] > adjustment["from_ms"]:
                    part["adjustment"] = adjustment
    return {
        "status": "ready", "count": count, "parts": parts,
        "progress": 100, "error": "", "completed": 0,
    }


def refresh_job(job: dict) -> dict:
    if job["id"] == ACTIVE:
        return job
    if job["status"] == "processing":
        media: Path = output_job(job) / MEDIA_FILES[job["kind"]]
        if "basis" not in job and media.is_file():
            job.update(status="exported", progress=100, output_path=str(media))
        else:
            job.update(status="error", progress=None, error="Máy chủ đã dừng khi đang xử lý. Hãy thử lại.")
        STORAGE.write_job(job)
    elif job["status"] == "downloading":
        job.update(status="error", error="Máy chủ đã dừng khi đang chuẩn bị video. Hãy thử lại.")
        STORAGE.write_job(job)
    elif job["status"] == "cutting":
        target: Path = output_job(job)
        finished: bool = job["parts"] and all((target / clip_name(part["number"])).is_file() for part in job["parts"])
        job.update(status="done" if finished else "ready", completed=len(job["parts"]) if finished else 0, progress=100 if finished else None)
        if finished:
            job["output_path"] = str(target)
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


def prepare_video_job(job: dict, local: Path | None) -> None:
    global ACTIVE
    directory: Path = cache_job(job)
    try:
        title, duration = prepare_source(job, local)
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


def failure_details(error: Exception, status: str) -> dict:
    if not isinstance(error, VideoError):
        import traceback
        traceback.print_exc()
    message: str = str(error) if isinstance(error, VideoError) else "Xử lý video bị lỗi. Hãy kiểm tra log của YoVidTik."
    return {"status": status, "error": message, "completed": 0, "progress": None}


def report_failure(job: dict, error: Exception, status: str) -> None:
    update_job(job, **failure_details(error, status))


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


def read_local_path(raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048 or "\0" in raw:
        raise VideoError("Hãy nhập đường dẫn đầy đủ hoặc chọn tệp trên máy.")
    try:
        value: str = raw.strip().strip('"')
        if value.lower().startswith("file:"):
            url: SplitResult = urlsplit(value)
            if url.netloc.lower() not in {"", "localhost"} or url.query or url.fragment:
                raise ValueError
            value = url2pathname(url.path)
        else:
            value = os.path.expandvars(value)
        if "\0" in value:
            raise ValueError
        path: Path = Path(value).expanduser()
    except (RuntimeError, ValueError) as error:
        raise VideoError("Đường dẫn tệp không hợp lệ.") from error
    if not path.is_absolute() or (os.name == "nt" and path.drive.startswith("\\\\")):
        raise VideoError(r"Hãy dùng đường dẫn trên ổ đĩa của máy, ví dụ D:\Video\clip.mp4.")
    return path


def local_media(raw: object, kind: str) -> Path:
    path: Path = read_local_path(raw)
    extensions: str = LOCAL_AUDIO_FILTER if kind == "audio" else LOCAL_VIDEO_FILTER
    try:
        if path.is_dir():
            raise VideoError("Đường dẫn này là thư mục. Bấm nút chọn tệp để mở thư mục đó.")
        if "*" + path.suffix.lower() in extensions.split() and path.is_file():
            return path
    except OSError as error:
        raise VideoError("Không mở được tệp đã nhập.") from error
    example: str = "MP3, WAV, M4A hoặc MP4" if kind == "audio" else "MP4, MOV, MKV hoặc WebM"
    raise VideoError(f"Không tìm thấy tệp được hỗ trợ. Hãy chọn một tệp như {example}.")


def media_source(raw: object, kind: str) -> tuple[str, Path | None]:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048 or "\0" in raw:
        raise VideoError("Hãy nhập link YouTube hoặc đường dẫn đầy đủ đến tệp trên máy.")
    source: str = raw.strip()
    if not source.lower().startswith("file:") and (YOUTUBE_HOST.match(source) or URL_SCHEME.match(source)):
        return youtube_url(source), None
    return source, local_media(source, kind)


def file_version(path: Path | None) -> list[int] | None:
    if path is None:
        return None
    try:
        info: os.stat_result = path.stat()
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    except OSError as error:
        raise VideoError("Không đọc được tệp nguồn. Hãy kiểm tra đường dẫn đã nhập.") from error


def prepare_merge(job: dict, audio: Path, video: Path | None) -> None:
    cache: Path = cache_job(job)
    silent: Path = cache / "download.video.mp4"
    partial: Path = cache / "download.merge.mp4"
    created_cache: bool = False
    details: dict = {}
    try:
        cache.mkdir()
        created_cache = True
        if video is None:
            video, title = download_media(job, job["video_source"])
            details["title"] = title
        set_progress(job, None, "Đang chuẩn bị hình ảnh từ video nguồn…")
        details.update(merge_audio(job, video, audio, silent, partial))
        details.update(status="downloaded", count=0, progress=100)
        try:
            details.update(split_job(details, job["count"]))
        except VideoError as error:
            details["error"] = str(error)
        partial.rename(source_file(job))
    except Exception as error:
        details = failure_details(error, "error")
    finally:
        try:
            if created_cache:
                for path in cache.glob("download.*"):
                    path.unlink(missing_ok=True)
        finally:
            finish_media(job, details)


def merge_audio(job: dict, video: Path, audio: Path, silent: Path, partial: Path) -> dict:
    command: list[str] = [FFMPEG, "-nostdin", "-y", "-v", "error", "-protocol_whitelist", "file"]
    audio_ms, _, audio_codec = inspect_media(audio)
    if not audio_codec:
        raise VideoError("Không tìm thấy luồng âm thanh. Hãy thử tách lại.")
    # Measure the video alone so a longer original audio track cannot extend the export.
    video_encode: list[str] = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    checked_run(command + [
        "-format_whitelist", LOCAL_VIDEO_FORMATS, "-i", str(video), "-map", "0:V:0", "-map_chapters", "-1",
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", *video_encode, str(silent),
    ], 2400, "Không đọc được hình ảnh. Hãy kiểm tra tệp video đã chọn.")
    video_ms: int = probe(silent)[0]
    set_progress(job, None, "Đang đồng bộ hình ảnh và âm thanh…")
    basis: str = job["basis"]
    duration_ms: int = video_ms if basis == "video" else audio_ms
    duration: str = f"{duration_ms / 1000:.3f}"
    adjustment: dict | None = None
    options: list[str] = []
    if basis == "video":
        options.extend(["-c:v", "copy", "-af", f"apad,atrim=duration={duration}", "-c:a", "aac", "-b:a", "192k"])
        if audio_ms != video_ms:
            adjustment = {"kind": "audio_pad" if audio_ms < video_ms else "audio_cut", "from_ms": min(audio_ms, video_ms)}
    else:
        options.extend(["-c:a", "copy"])
        if video_ms != audio_ms:
            adjustment = {"kind": "video_pad" if video_ms < audio_ms else "video_cut", "from_ms": min(video_ms, audio_ms)}
            # Re-encode when changing picture length to cut at an exact frame or append black.
            if video_ms < audio_ms:
                options.extend(["-vf", f"tpad=stop_mode=add:color=black:stop_duration={duration}"])
            options.extend([*video_encode, "-t", duration])
        else:
            options.extend(["-c:v", "copy"])
    checked_run(command + [
        "-i", str(silent), "-protocol_whitelist", "file", "-i", str(audio), "-map", "0:V:0", "-map", "1:a:0",
        *options, "-movflags", "+faststart", str(partial),
    ], 2400, "Không ghép được âm thanh vào video đã chọn.")
    probe(partial)
    return {"duration_ms": duration_ms, "video_ms": video_ms, "audio_ms": audio_ms, "adjustment": adjustment}


def export_audio(job: dict, source: Path | None, local: bool) -> None:
    directory: Path = output_job(job)
    target: Path = directory / MEDIA_FILES["audio"]
    partial: Path = directory / (target.name + ".partial")
    cache: Path = cache_job(job)
    created_cache: bool = False
    created_output: bool = False
    details: dict = {}
    try:
        if source is None:
            cache.mkdir()
            created_cache = True
            source, _ = download_media(job, job["url"], audio_only=True)
        directory.mkdir()
        created_output = True
        command: list[str] = [FFMPEG, "-nostdin", "-y", "-v", "error", "-protocol_whitelist", "file"]
        set_progress(job, None, "Đang tách âm thanh…")
        formats: str = LOCAL_AUDIO_FORMATS if local else ""
        _, _, codec = inspect_media(source, formats)
        if not codec:
            raise VideoError("Nguồn đã chọn không có luồng âm thanh.")
        input_options: list[str] = ["-format_whitelist", formats] if local else []
        audio_options: list[str] = ["-c:a", "copy"] if codec == "aac" else ["-c:a", "aac", "-b:a", "192k"]
        checked_run(command + [
            *input_options, "-i", str(source), "-map", "0:a:0", "-vn", *audio_options, "-movflags", "+faststart", "-f", "ipod", str(partial),
        ], 2400, "Không tách được âm thanh từ nguồn đã chọn.")
        partial.rename(target)
        details = {"status": "exported", "progress": 100, "output_path": str(target)}
    except Exception as error:
        details = failure_details(error, "error")
    finally:
        try:
            if created_output:
                partial.unlink(missing_ok=True)
                if not target.is_file():
                    directory.rmdir()
        finally:
            try:
                if created_cache:
                    shutil.rmtree(cache, ignore_errors=True)
            finally:
                finish_media(job, details)


def finish_media(job: dict, details: dict) -> None:
    global ACTIVE
    with LOCK:
        try:
            job.update(details)
            STORAGE.write_job(job)
        finally:
            ACTIVE = None


def pick_path(initial: Path, kind: str = "") -> str:
    script: str = """
import sys
import tkinter as tk
from tkinter import filedialog
root = tk.Tk()
try:
    root.withdraw()
    root.attributes("-topmost", True)
    if sys.argv[2]:
        picked = filedialog.askopenfilename(parent=root, initialdir=sys.argv[1], title="Chọn tệp nguồn", filetypes=[("Tệp được hỗ trợ", sys.argv[2])])
    else:
        picked = filedialog.askdirectory(parent=root, initialdir=sys.argv[1], title="Chọn thư mục cho YoVidTik")
    if picked:
        print(picked)
finally:
    root.destroy()
"""
    extensions: str = {"video": LOCAL_VIDEO_FILTER, "audio": LOCAL_AUDIO_FILTER}.get(kind, "")
    result = run([sys.executable, "-X", "utf8", "-c", script, str(initial), extensions], timeout=300)
    if result.returncode:
        raise VideoError("Không mở được hộp thoại. Bạn có thể nhập đường dẫn trực tiếp.")
    picked: str = result.stdout.strip()
    return str(local_media(picked, kind) if kind else folder(picked)) if picked else ""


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
                name: str = match[2]
                output: Path | None = None
                if job and job["status"] == "done" and name.startswith("phan-"):
                    output = output_job(job) / name
                elif job and job["status"] == "exported" and name == MEDIA_FILES.get(job.get("kind")):
                    output = output_job(job) / name
            if output and output.is_file():
                preview: bool = parse_qs(urlsplit(self.path).query).get("preview") == ["1"]
                self.serve_file(output, head, download=not preview)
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
            elif path == "/api/media":
                self.start_media(payload)
            elif path == "/api/media/pick":
                self.choose_media(payload)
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
            elif (match := JOB_ROUTE.fullmatch(path)) and match[2] == "/cut":
                self.start_cut(match[1], payload)
            elif match and match[2] == "/split":
                self.resplit_merge(match[1], payload)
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
                self.json_response({"error": "Hãy đợi thao tác xử lý hoàn tất trước khi đổi thư mục."}, 409)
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
        self.json_response({"path": pick_path(initial)})

    def choose_media(self, payload: dict) -> None:
        kind: object = payload.get("kind", "video")
        if kind not in ("video", "audio"):
            raise VideoError("Hãy chọn loại tệp cần mở.")
        raw: object = payload.get("path", "")
        initial: Path = read_local_path(raw) if raw else Path.home()
        try:
            initial = initial if initial.is_dir() else initial.parent
            if not initial.is_dir():
                raise VideoError("Không tìm thấy thư mục. Hãy kiểm tra đường dẫn hoặc để trống để mở hộp thoại.")
        except OSError as error:
            raise VideoError("Không mở được thư mục chứa tệp.") from error
        self.json_response({"path": pick_path(initial, kind)})

    def purge_videos(self, payload: dict) -> None:
        if payload.get("confirm") is not True:
            raise StorageError("Cần xác nhận trước khi xóa video.")
        with LOCK:
            if ACTIVE is not None or (self.server.tiktok is not None and self.server.tiktok.sending):
                self.json_response({"error": "Hãy đợi thao tác xử lý hoặc gửi TikTok hoàn tất trước khi xóa."}, 409)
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
        count: int = part_count(payload.get("count")) if mode == "split" else 0
        source, local = media_source(payload.get("source", payload.get("url")), "video")
        version: list[int] | None = file_version(local)
        allow_download: bool = local is not None or mode == "download" or "mode" not in payload or payload.get("allow_download") is True

        with LOCK:
            if ACTIVE is not None:
                self.json_response({"error": "Đang xử lý một video khác. Hãy chờ video đó hoàn tất."}, 409)
                return
            cached: dict | None = STORAGE.find_source(source, version)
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
                "id": job_id, "source": source, "source_version": version, "count": count, "status": "downloading", "title": "",
                "duration_ms": 0, "parts": [], "error": "", "completed": 0,
                "progress": None, "progress_label": "Đang đọc tệp video…" if local is not None else "Đang tìm video trên YouTube…",
                "cache_root": str(STORAGE.cache), "output_root": str(STORAGE.output),
            }
            if local is None:
                job["url"] = source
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
            WORKER.submit(prepare_video_job, job, local)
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

    def start_media(self, payload: dict) -> None:
        global ACTIVE
        kind: object = payload.get("kind")
        if kind not in ("audio", "merge"):
            raise VideoError("Hãy chọn tách âm thanh hoặc ghép vào video.")
        reference, local = media_source(payload.get("source", payload.get("url")), "audio")
        version: list[int] | None = file_version(local)
        video_reference: str = ""
        video: Path | None = None
        if kind == "merge":
            video_reference, video = media_source(payload.get("video_source", payload.get("path")), "video")
        video_version: list[int] | None = file_version(video)
        title: str = video.name if video is not None else ""
        count: int = part_count(payload.get("count", 1)) if kind == "merge" else 0
        basis: object = payload.get("basis", "video")
        if kind == "merge" and basis not in ("video", "audio"):
            raise VideoError("Hãy chọn lấy video hoặc âm thanh làm gốc.")
        with LOCK:
            if ACTIVE is not None:
                self.json_response({"error": "Đang xử lý một video khác. Hãy thử lại sau."}, 409)
                return
            source: Path | None = local
            label: str = "Đang tìm âm thanh trên YouTube…"
            audio_id: object = payload.get("audio_id")
            audio: dict | None = STORAGE.read_job(audio_id) if isinstance(audio_id, str) and re.fullmatch(r"[a-f0-9]{16}", audio_id) else None
            prepared_audio: Path | None = None
            if (audio and audio.get("kind") == "audio" and audio.get("source", audio.get("url")) == reference
                    and audio.get("source_version") == version and refresh_job(audio)["status"] == "exported"):
                exported: Path = output_job(audio) / MEDIA_FILES["audio"]
                if exported.is_file():
                    prepared_audio = exported
            if kind == "audio":
                if prepared_audio is not None:
                    self.json_response(audio)
                    return
                if local is None:
                    cached: dict | None = STORAGE.find_source(reference)
                    if cached:
                        source = source_file(cached)
                if source is not None:
                    label = "Đang tách âm thanh…"
            else:
                if prepared_audio is None:
                    raise VideoError("Hãy tách âm thanh từ nguồn này trước khi ghép.")
                label = "Đang chuẩn bị hình ảnh từ video nguồn…"
                if video is None:
                    cached_video: dict | None = STORAGE.find_source(video_reference)
                    if cached_video:
                        video = source_file(cached_video)
                        title = cached_video["title"]
                    else:
                        label = "Đang tìm video trên YouTube…"
            job_id: str = secrets.token_hex(8)
            job: dict = {
                "id": job_id, "kind": kind, "source": reference, "source_version": version, "status": "processing", "count": count, "parts": [],
                "progress": None, "progress_label": label, "error": "",
                "cache_root": str(STORAGE.cache), "output_root": str(STORAGE.output),
            }
            if local is None:
                job["url"] = reference
            if kind == "merge":
                job.update(basis=basis, audio_id=audio_id, video_source=video_reference, video_version=video_version, title=title)
            try:
                STORAGE.write_job(job)
            except OSError as error:
                raise StorageError("Không lưu được thông tin xuất tệp của YoVidTik.") from error
            ACTIVE = job_id
            response: bytes = encode_json(job)
            if kind == "audio":
                WORKER.submit(export_audio, job, source, local is not None)
            else:
                WORKER.submit(prepare_merge, job, prepared_audio, video)
        self.send_data(response, "application/json; charset=utf-8", 202)

    def resplit_merge(self, job_id: str, payload: dict) -> None:
        count: int = part_count(payload.get("count"))
        with LOCK:
            if ACTIVE is not None:
                self.json_response({"error": "Đang xử lý một video khác. Hãy thử lại sau."}, 409)
                return
            job: dict | None = STORAGE.read_job(job_id)
            if not job or job.get("kind") != "merge" or refresh_job(job)["status"] not in {"downloaded", "ready", "done"} or not source_file(job).is_file():
                self.json_response({"error": "Video ghép chưa sẵn sàng để chia mốc."}, 409)
                return
            if job.get("video_version") is not None:
                try:
                    version: list[int] | None = file_version(local_media(job["video_source"], "video"))
                except VideoError:
                    version = None
                if version != job["video_version"]:
                    self.json_response({"code": "source_changed", "error": "Tệp video nguồn đã thay đổi. Hãy ghép lại."}, 409)
                    return
            changes: dict = split_job(job, count)
            if job["status"] == "done":
                job = {**job, "id": secrets.token_hex(8), "source_id": job.get("source_id", job_id), "output_root": str(STORAGE.output)}
                job.pop("output_path", None)
            job.update(changes)
            STORAGE.write_job(job)
        self.json_response(job)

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
            self.send_header("Content-Type", "audio/mp4" if path.suffix == ".m4a" else "video/mp4")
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
    parser = argparse.ArgumentParser(description="YoVidTik - preview and split YouTube or local video")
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
