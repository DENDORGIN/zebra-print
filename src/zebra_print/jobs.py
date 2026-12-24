"""Session-owned temporary print jobs."""

from __future__ import annotations

import fcntl
import logging
import os
import re
import secrets
import shutil
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from zebra_print.i18n import LocalizedOverflowError
from zebra_print.profiles import PrinterProfile
from zebra_print.transport import ConnectionFailed, SendOutcomeUnknown, send_payload

logger = logging.getLogger(__name__)
JOB_TTL = 30 * 60
MAX_STORAGE_BYTES = 256 * 1024 * 1024
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# At most one Poppler raster (3600 x 3600 RGB) plus 25 monochrome
# previews and ZPL pages, or the compiled ZPL alongside those pages.
PDF_WORKSPACE_BYTES = 64 * 1024 * 1024
JOB_DIRECTORY_NAME = re.compile(r"[A-Za-z0-9_-]{32}")
JOB_MARKER_NAME = ".zebra-print-job"
JOB_MARKER_CONTENT = b"zebra-print-job-v1\n"
FINAL_STATES = {"sent", "unknown", "preparation_failed", "profile_changed"}


@dataclass
class PrintJob:
    identifier: str
    owner: str
    directory: Path
    profile: PrinterProfile | None
    filename: str
    file_type: str
    page_count: int
    profile_revision: str = ""
    created: float = field(default_factory=time.monotonic)
    state: str = "ready"


class JobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.jobs: dict[str, PrintJob] = {}
        self.lock = threading.Lock()
        self.convert_lock = threading.Lock()
        self.sending = False
        self.pending_cleanup: set[Path] = set()
        self.stop_event = threading.Event()
        self.lock_fd = os.open(root / ".zebra-print.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Робочий каталог уже використовує інший процес Zebra Print.") from exc
            for directory in self._job_directories():
                self._remove_files_locked(directory)
        except BaseException:
            os.close(self.lock_fd)
            raise
        self.cleanup_thread = threading.Thread(target=self._cleanup_loop, daemon=True)
        self.cleanup_thread.start()

    def _job_directories(self):
        for path in self.root.iterdir():
            if JOB_DIRECTORY_NAME.fullmatch(path.name) and self._has_job_marker(path):
                yield path

    @staticmethod
    def _has_job_marker(directory: Path) -> bool:
        try:
            info = directory.lstat()
            if not (
                stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o700
            ):
                return False
            marker_fd = os.open(
                directory / JOB_MARKER_NAME,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
        except OSError:
            return False
        try:
            marker_info = os.fstat(marker_fd)
            return (
                stat.S_ISREG(marker_info.st_mode)
                and marker_info.st_uid == os.geteuid()
                and stat.S_IMODE(marker_info.st_mode) == 0o600
                and os.read(marker_fd, len(JOB_MARKER_CONTENT) + 1) == JOB_MARKER_CONTENT
            )
        finally:
            os.close(marker_fd)

    def _cleanup_loop(self) -> None:
        while not self.stop_event.wait(60):
            with self.lock:
                self._expire_locked()

    def close(self) -> None:
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self.cleanup_thread.join()
        try:
            with self.convert_lock, self.lock:
                for directory in self._job_directories():
                    self._remove_files_locked(directory)
                self.jobs.clear()
        finally:
            os.close(self.lock_fd)

    def _remove_files_locked(self, directory: Path) -> None:
        if not self._has_job_marker(directory):
            self.pending_cleanup.discard(directory)
            return
        try:
            for entry in directory.iterdir():
                if entry.name == JOB_MARKER_NAME:
                    continue
                try:
                    if entry.is_symlink() or not entry.is_dir():
                        entry.unlink()
                    else:
                        shutil.rmtree(entry)
                except FileNotFoundError:
                    continue
            (directory / JOB_MARKER_NAME).unlink()
            directory.rmdir()
        except FileNotFoundError:
            if directory.exists():
                self.pending_cleanup.add(directory)
                logger.warning("job directory cleanup failed")
                return
        except OSError:
            self.pending_cleanup.add(directory)
            logger.warning("job directory cleanup failed")
            return
        self.pending_cleanup.discard(directory)

    def _expire_locked(self) -> None:
        for directory in tuple(self.pending_cleanup):
            self._remove_files_locked(directory)
        now = time.monotonic()
        for identifier, job in list(self.jobs.items()):
            if now - job.created > JOB_TTL and job.state != "sending":
                self._remove_files_locked(job.directory)
                del self.jobs[identifier]

    @staticmethod
    def _size(directory: Path) -> int:
        return sum(file.stat().st_size for file in directory.rglob("*") if file.is_file())

    def create(
        self,
        owner: str,
        profile: PrinterProfile,
        filename: str,
        file_type: str,
        contents: bytes,
        convert,
        *,
        profile_revision: str = "",
    ) -> PrintJob:
        if len(contents) > MAX_UPLOAD_BYTES:
            raise LocalizedOverflowError(
                "error.upload_too_large", {"max": MAX_UPLOAD_BYTES // (1024 * 1024)}
            )
        needed = len(JOB_MARKER_CONTENT) + len(contents) + (PDF_WORKSPACE_BYTES if file_type == "pdf" else 0)
        with self.convert_lock:
            with self.lock:
                self._expire_locked()
                used = sum(self._size(directory) for directory in self._job_directories())
                if used + needed > MAX_STORAGE_BYTES:
                    raise LocalizedOverflowError("error.job_storage_full")
            identifier = secrets.token_urlsafe(24)
            directory = self.root / identifier
            directory.mkdir(mode=0o700)
            try:
                marker_fd = os.open(
                    directory / JOB_MARKER_NAME,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                )
                with os.fdopen(marker_fd, "wb") as marker:
                    os.fchmod(marker.fileno(), 0o600)
                    marker.write(JOB_MARKER_CONTENT)
                    marker.flush()
                    os.fsync(marker.fileno())
                combined = directory / "print.zpl"
                if file_type == "pdf":
                    source = directory / "source"
                    source.write_bytes(contents)
                    page_count = convert(source, directory, profile)
                    source.unlink()
                    with combined.open("wb") as output:
                        for number in range(1, page_count + 1):
                            page = directory / f"page-{number:03}.zpl"
                            with page.open("rb") as stream:
                                shutil.copyfileobj(stream, output)
                            page.unlink()
                else:
                    combined.write_bytes(contents)
                    page_count = 1
                if self._size(directory) > needed:
                    raise LocalizedOverflowError("error.prepared_job_too_large")
                job = PrintJob(identifier, owner, directory, profile, filename, file_type, page_count, profile_revision)
                with self.lock:
                    self.jobs[identifier] = job
                return job
            except BaseException:
                with self.lock:
                    self._remove_files_locked(directory)
                raise

    def get(self, identifier: str, owner: str) -> PrintJob | None:
        with self.lock:
            self._expire_locked()
            job = self.jobs.get(identifier)
            return job if job and secrets.compare_digest(job.owner, owner) else None

    def read_preview(self, job: PrintJob, page_number: int) -> bytes | None:
        with self.lock:
            if self.jobs.get(job.identifier) is not job or job.file_type != "pdf":
                return None
            if job.state in FINAL_STATES or not 1 <= page_number <= job.page_count:
                return None
            try:
                return (job.directory / f"page-{page_number:03}.png").read_bytes()
            except OSError:
                return None

    def discard(self, job: PrintJob) -> None:
        with self.lock:
            if self.jobs.get(job.identifier) is job and job.state == "ready":
                self._remove_files_locked(job.directory)
                del self.jobs[job.identifier]

    def _finish_locked(self, job: PrintJob, state: str) -> None:
        job.state = state
        if state in FINAL_STATES:
            self._remove_files_locked(job.directory)
            job.profile = None
            job.profile_revision = ""
            job.filename = ""
            job.file_type = ""
            job.page_count = 0

    def print_job(self, job: PrintJob, profile_matches: Callable[[PrintJob], bool] | None = None) -> str:
        with self.lock:
            self._expire_locked()
            if self.jobs.get(job.identifier) is not job:
                return "expired"
            if job.state != "ready":
                return job.state
            if profile_matches is not None and not profile_matches(job):
                self._finish_locked(job, "profile_changed")
                return job.state
            if self.sending:
                return "printer_busy"
            try:
                # Read and bound the whole payload before opening a socket. A
                # missing or unreadable local file cannot become an ambiguous send.
                with (job.directory / "print.zpl").open("rb") as stream:
                    payload = stream.read(MAX_UPLOAD_BYTES + 1)
                if not 1 <= len(payload) <= MAX_UPLOAD_BYTES:
                    raise ValueError("Invalid prepared payload length")
            except (OSError, ValueError):
                self._finish_locked(job, "preparation_failed")
                return job.state
            profile = job.profile
            assert profile is not None
            job.state = "sending"
            self.sending = True

        # Any unexpected failure after admission is conservative. Explicit
        # connection failures return to ready for a user-initiated retry.
        state = "unknown"
        try:
            send_payload(payload, profile)
        except ConnectionFailed:
            state = "connection_failed"
        except SendOutcomeUnknown:
            pass
        else:
            state = "sent"
        finally:
            with self.lock:
                self.sending = False
                self._finish_locked(job, "ready" if state == "connection_failed" else state)
        return state
