import json
import os
from pathlib import Path
import re
import stat

JOB_ID = re.compile(r"[a-f0-9]{16}")
SOURCE_FILE = re.compile(r"(?:source\.mp4|download\.[A-Za-z0-9.-]+)")
MEDIA_FILES: dict[str, str] = {"audio": "am-thanh.m4a", "merge": "video-ghep-am-thanh.mp4"}
MERGE_VIDEO_TEMP: str = "video-silent.partial.mp4"


class StorageError(Exception):
    pass


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, ValueError):
        return None


def write_json(path: Path, data: dict) -> None:
    temporary: Path = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def folder(raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        raise StorageError("Hãy nhập đầy đủ đường dẫn thư mục.")
    path: Path = Path(os.path.expandvars(raw.strip())).expanduser()
    if not path.is_absolute():
        raise StorageError("Hãy dùng đường dẫn đầy đủ, ví dụ D:\\YoVidTik\\output.")
    try:
        return path.resolve()
    except (OSError, RuntimeError) as error:
        raise StorageError("Đường dẫn thư mục không hợp lệ.") from error


def real_directory(path: Path) -> bool:
    try:
        info = path.lstat()
        return (
            stat.S_ISDIR(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and path.resolve(strict=True) == path
        )
    except FileNotFoundError:
        return False


class Storage:
    def __init__(self, root: Path, cache: Path | None = None, output: Path | None = None):
        self.internal: Path = (root / ".yovidtik").resolve()
        self.default_cache: Path = (root / "cache").resolve()
        self.default_output: Path = (root / "output").resolve()
        self.settings_path: Path = self.internal / "settings.json"
        self.index: Path = self.internal / "jobs"
        self.index.mkdir(parents=True, exist_ok=True)
        saved: dict = read_json(self.settings_path) or {}
        self.set_paths(
            folder(str(cache.resolve()) if cache is not None else saved.get("cache", str(self.default_cache))),
            folder(str(output.resolve()) if output is not None else saved.get("output", str(self.default_output))),
            persist=False,
        )

    def settings(self) -> dict:
        return {
            "cache": str(self.cache), "output": str(self.output),
            "default_cache": str(self.default_cache), "default_output": str(self.default_output),
        }

    def set_paths(self, cache: Path, output: Path, persist: bool = True) -> None:
        if cache == output:
            raise StorageError("Hãy chọn hai thư mục khác nhau cho cache và output.")
        if any(path == self.index or path.is_relative_to(self.index) for path in (cache, output)):
            raise StorageError("Hãy chọn thư mục khác với thư mục quản lý công việc của YoVidTik.")
        try:
            for path in (cache, output):
                path.mkdir(parents=True, exist_ok=True)
            self.import_legacy(self.internal, (self.default_output, output))
            self.import_legacy(self.default_cache, (self.default_output, output))
            if cache not in {self.internal, self.default_cache}:
                self.import_legacy(cache, (output, self.default_output))
            if persist:
                write_json(self.settings_path, {"cache": str(cache), "output": str(output)})
        except OSError as error:
            raise StorageError(f"Không thể mở hoặc tạo thư mục: {error.filename or error.strerror}.") from error
        self.cache = cache
        self.output = output

    def import_legacy(self, cache: Path, outputs: tuple[Path, Path]) -> None:
        if not real_directory(cache):
            return
        for directory in cache.iterdir():
            job_id: str = directory.name
            if not JOB_ID.fullmatch(job_id) or self.read_job(job_id) or not real_directory(directory):
                continue
            manifest: Path = directory / "job.json"
            if manifest.is_symlink():
                continue
            job: dict | None = read_json(manifest)
            if not job or job.get("id") != job_id or not isinstance(job.get("parts"), list) or job.get("status") not in {"downloading", "downloaded", "ready", "cutting", "done", "error"}:
                continue
            output: Path = next((root for root in outputs if real_directory(root / job_id)), outputs[0])
            job.update(cache_root=str(cache), output_root=str(output))
            self.write_job(job)

    def read_job(self, job_id: str) -> dict | None:
        return read_json(self.index / f"{job_id}.json")

    def find_source(self, source: str, version: list[int] | None = None) -> dict | None:
        manifests: list[Path] = sorted(self.index.glob("*.json"), key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for manifest in manifests:
            if not JOB_ID.fullmatch(manifest.stem):
                continue
            job: dict | None = self.read_job(manifest.stem)
            if not job or job.get("kind") == "merge" or job.get("source", job.get("url")) != source or job.get("status") not in {"downloaded", "ready", "done"}:
                continue
            if job.get("source_version") != version:
                continue
            source_id: str = job.get("source_id", job["id"])
            if JOB_ID.fullmatch(source_id) and (Path(job["cache_root"]) / source_id / "source.mp4").is_file():
                return job
        return None

    def write_job(self, job: dict) -> None:
        write_json(self.index / f"{job['id']}.json", job)

    def purge(self) -> dict:
        deleted: int = 0
        failures: int = 0
        for manifest in self.index.glob("*.json"):
            if not JOB_ID.fullmatch(manifest.stem):
                continue
            job: dict | None = self.read_job(manifest.stem)
            if not job or job.get("id") != manifest.stem:
                continue
            try:
                count, errors = self.purge_job(job)
                deleted += count
                failures += errors
                if not errors:
                    job.update(status="deleted", progress=None)
                    self.write_job(job)
            except (OSError, ValueError, KeyError):
                failures += 1
        return {"deleted": deleted, "failures": failures}

    def purge_job(self, job: dict) -> tuple[int, int]:
        deleted: int = 0
        failures: int = 0
        cache: Path = Path(job["cache_root"])
        output: Path = Path(job["output_root"])
        cache_job: Path = cache / job["id"]
        output_job: Path = output / job["id"]
        count: int = job["count"]
        if type(count) is not int or not 0 <= count <= 20:
            raise ValueError("Invalid job clip count.")
        media_name: str | None = MEDIA_FILES.get(job.get("kind"))
        if media_name and "basis" not in job:
            names: list[str] = [media_name, media_name + ".partial"]
            if job["kind"] == "merge":
                names.append(MERGE_VIDEO_TEMP)
        else:
            names = [f"phan-{number:02}.mp4" for number in range(1, count + 1)]
        output_files: re.Pattern[str] = re.compile("|".join(map(re.escape, names)) or r"(?!)")

        def remove_files(directory: Path, pattern: re.Pattern[str], remove_dir: bool = False) -> None:
            nonlocal deleted, failures
            try:
                directory.lstat()
                if not real_directory(directory):
                    failures += 1
                    return
                for file in directory.iterdir():
                    if not pattern.fullmatch(file.name):
                        continue
                    try:
                        info = file.lstat()
                        if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                            file.unlink()
                            deleted += 1
                        else:
                            failures += 1
                    except FileNotFoundError:
                        continue
                    except OSError:
                        failures += 1
                if remove_dir or not (directory / "job.json").is_file():
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
            except FileNotFoundError:
                pass
            except OSError:
                failures += 1

        if real_directory(cache_job):
            for partial in cache_job.glob("cut-*"):
                if re.fullmatch(r"cut-[a-f0-9]{8}", partial.name):
                    remove_files(partial, output_files, remove_dir=True)
        remove_files(cache_job, SOURCE_FILE)
        remove_files(output_job, output_files, remove_dir=True)
        if real_directory(output):
            for partial in output.glob(f".yovidtik-{job['id']}-*"):
                if re.fullmatch(r"\.yovidtik-[a-f0-9]{16}-[a-f0-9]{8}", partial.name):
                    remove_files(partial, output_files, remove_dir=True)
        return deleted, failures
