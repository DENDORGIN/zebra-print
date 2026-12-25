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

from zebra_print.i18n import LocalizedOverflowError, LocalizedValueError
from zebra_print.profiles import PrinterProfile
from zebra_print.transport import ConnectionFailed, SendOutcomeUnknown, send_payload

logger = logging.getLogger(__name__)
JOB_TTL = 30 * 60
MAX_BATCH_ITEMS = 10
MAX_BATCH_COPIES = 10
MAX_STORAGE_BYTES = 256 * 1024 * 1024
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# At most one Poppler raster (3600 x 3600 RGB) plus 25 monochrome
# previews and ZPL pages, or the compiled ZPL alongside those pages.
PDF_WORKSPACE_BYTES = 64 * 1024 * 1024
JOB_DIRECTORY_NAME = re.compile(r"[A-Za-z0-9_-]{32}")
BATCH_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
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
    template_id: str | None = None
    template_revision: str = ""
    created: float = field(default_factory=time.monotonic)
    state: str = "ready"


@dataclass
class BatchItem:
    job_id: str
    copies: int
    file_type: str = ""
    page_count: int = 0
    sent: int = 0
    skipped: int = 0
    unknown: bool = False
    template_id: str | None = None
    template_revision: str = ""
    profile: PrinterProfile | None = None
    profile_revision: str = ""


@dataclass
class PrintBatch:
    identifier: str
    owner: str
    items: list[BatchItem]
    profile_revision: str
    created: float = field(default_factory=time.monotonic)
    attempt: int = 0
    state: str = "ready"


class JobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.jobs: dict[str, PrintJob] = {}
        self.batches: dict[str, PrintBatch] = {}
        self.reserved_jobs: dict[str, str] = {}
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
                self.batches.clear()
                self.reserved_jobs.clear()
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
        for identifier, batch in list(self.batches.items()):
            if now - batch.created > JOB_TTL and batch.state != "sending":
                self._release_batch_locked(batch, cleanup_jobs=True)
                del self.batches[identifier]
        for identifier, job in list(self.jobs.items()):
            if now - job.created > JOB_TTL and job.state != "sending":
                batch_id = self.reserved_jobs.get(identifier)
                batch = self.batches.get(batch_id) if batch_id else None
                if batch and batch.state == "sending":
                    continue
                if batch:
                    batch.state = "expired"
                    self._release_batch_locked(batch, cleanup_jobs=True)
                    continue
                self._remove_files_locked(job.directory)
                del self.jobs[identifier]

    def _release_batch_locked(self, batch: PrintBatch, *, cleanup_jobs: bool = False) -> None:
        for item in batch.items:
            self.reserved_jobs.pop(item.job_id, None)
            if not cleanup_jobs:
                continue
            job = self.jobs.get(item.job_id)
            if job and job.state == "ready":
                self._remove_files_locked(job.directory)
                del self.jobs[item.job_id]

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
        preview: bytes | None = None,
        template_id: str | None = None,
        template_revision: str = "",
    ) -> PrintJob:
        if len(contents) > MAX_UPLOAD_BYTES:
            raise LocalizedOverflowError(
                "error.upload_too_large", {"max": MAX_UPLOAD_BYTES // (1024 * 1024)}
            )
        needed = (
            len(JOB_MARKER_CONTENT)
            + len(contents)
            + (PDF_WORKSPACE_BYTES if file_type == "pdf" else 0)
            + (len(preview) if preview is not None else 0)
        )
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
                    if preview is not None:
                        preview_fd = os.open(
                            directory / "page-001.png",
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                        )
                        with os.fdopen(preview_fd, "wb") as preview_file:
                            preview_file.write(preview)
                if self._size(directory) > needed:
                    raise LocalizedOverflowError("error.prepared_job_too_large")
                job = PrintJob(
                    identifier, owner, directory, profile, filename, file_type, page_count,
                    profile_revision, template_id, template_revision,
                )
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

    def create_batch(
        self,
        owner: str,
        items: list[tuple[str, int]],
        profile_matches: Callable[[PrintJob], bool] | None = None,
        *,
        identifier: str | None = None,
    ) -> PrintBatch:
        if not 1 <= len(items) <= MAX_BATCH_ITEMS:
            raise LocalizedValueError("error.batch_invalid")
        if identifier is not None and (not isinstance(identifier, str) or not BATCH_ID_PATTERN.fullmatch(identifier)):
            raise LocalizedValueError("error.batch_invalid")
        identifiers = [job_id for job_id, _ in items]
        if len(set(identifiers)) != len(identifiers):
            raise LocalizedValueError("error.batch_invalid")
        if any(type(copies) is not int or not 1 <= copies <= MAX_BATCH_COPIES for _, copies in items):
            raise LocalizedValueError("error.batch_invalid")

        with self.lock:
            self._expire_locked()
            existing = self.batches.get(identifier) if identifier else None
            if existing:
                same_items = [(item.job_id, item.copies) for item in existing.items] == items
                if secrets.compare_digest(existing.owner, owner) and same_items:
                    return existing
                raise LocalizedValueError("error.batch_id_conflict")
            jobs = []
            for job_id, _ in items:
                job = self.jobs.get(job_id)
                if not job or not secrets.compare_digest(job.owner, owner):
                    raise LocalizedValueError("error.job_not_found")
                if job.state != "ready" or job_id in self.reserved_jobs:
                    raise LocalizedValueError("error.batch_job_reserved")
                if profile_matches is not None and not profile_matches(job):
                    raise LocalizedValueError("error.profile_changed")
                jobs.append(job)
            revisions = {job.profile_revision for job in jobs}
            if len(revisions) != 1:
                raise LocalizedValueError("error.profile_changed")
            batch = PrintBatch(
                identifier or secrets.token_urlsafe(24),
                owner,
                [
                    BatchItem(
                        job_id, copies, job.file_type, job.page_count,
                        template_id=job.template_id, template_revision=job.template_revision,
                        profile=job.profile, profile_revision=job.profile_revision,
                    )
                    for (job_id, copies), job in zip(items, jobs)
                ],
                jobs[0].profile_revision,
            )
            self.batches[batch.identifier] = batch
            for job in jobs:
                self.reserved_jobs[job.identifier] = batch.identifier
            return batch

    def get_batch(self, identifier: str, owner: str) -> PrintBatch | None:
        with self.lock:
            self._expire_locked()
            batch = self.batches.get(identifier)
            return batch if batch and secrets.compare_digest(batch.owner, owner) else None

    def replace_batch_jobs(
        self,
        batch: PrintBatch,
        replacements: list[tuple[int, str]],
        owner: str,
        profile_matches: Callable[[PrintJob], bool] | None = None,
    ) -> str:
        with self.lock:
            self._expire_locked()
            if self.batches.get(batch.identifier) is not batch:
                return "expired"
            if not secrets.compare_digest(batch.owner, owner):
                return "expired"
            if batch.state not in {"expired", "preparation_failed", "profile_changed"}:
                return batch.state
            if not replacements:
                return "invalid"
            indices = [index for index, _ in replacements]
            replacement_ids = [job_id for _, job_id in replacements]
            if (
                len(set(indices)) != len(indices)
                or any(type(index) is not int for index in indices)
                or any(not isinstance(job_id, str) for job_id in replacement_ids)
                or len(set(replacement_ids)) != len(replacement_ids)
            ):
                return "invalid"
            pending = {
                index for index, item in enumerate(batch.items)
                if item.sent + item.skipped < item.copies and not item.unknown
            }
            if set(indices) != pending:
                return "invalid"
            jobs = []
            for _, job_id in replacements:
                job = self.jobs.get(job_id)
                if not job or not secrets.compare_digest(job.owner, owner) or job.state != "ready":
                    return "expired"
                if job_id in self.reserved_jobs:
                    return "invalid"
                if profile_matches is not None and not profile_matches(job):
                    return "profile_changed"
                jobs.append(job)
            revisions = {job.profile_revision for job in jobs}
            if len(revisions) != 1:
                return "profile_changed"
            if any(
                batch.items[index].template_id == job.template_id
                and batch.items[index].template_revision
                and batch.items[index].template_revision != job.template_revision
                for (index, _), job in zip(replacements, jobs)
            ):
                return "template_changed"

            for item in batch.items:
                self.reserved_jobs.pop(item.job_id, None)
                old_job = self.jobs.get(item.job_id)
                if old_job and old_job.state == "ready":
                    self._remove_files_locked(old_job.directory)
                    del self.jobs[old_job.identifier]
            for (index, job_id), job in zip(replacements, jobs):
                batch.items[index].job_id = job_id
                batch.items[index].file_type = job.file_type
                batch.items[index].page_count = job.page_count
                batch.items[index].template_id = job.template_id
                batch.items[index].template_revision = job.template_revision
                batch.items[index].profile = job.profile
                batch.items[index].profile_revision = job.profile_revision
                self.reserved_jobs[job_id] = batch.identifier
            batch.profile_revision = jobs[0].profile_revision
            batch.state = "ready"
            return batch.state

    def discard_batch(self, batch: PrintBatch) -> bool:
        with self.lock:
            self._expire_locked()
            if self.batches.get(batch.identifier) is not batch or batch.state == "sending":
                return False
            self._release_batch_locked(batch, cleanup_jobs=True)
            del self.batches[batch.identifier]
            return True

    def start_batch(
        self,
        batch: PrintBatch,
        attempt: int,
        profile_matches: Callable[[PrintJob], bool] | None = None,
        *,
        skip_unknown: bool = False,
    ) -> str:
        if type(attempt) is not int or attempt < 1:
            return "invalid"
        with self.lock:
            self._expire_locked()
            if self.batches.get(batch.identifier) is not batch:
                return "expired"
            if attempt == batch.attempt:
                return batch.state
            if attempt != batch.attempt + 1:
                return "invalid"
            if batch.state == "sending":
                return "sending"
            if batch.state in {"sent", "expired", "preparation_failed", "profile_changed"}:
                return batch.state
            if batch.state == "unknown":
                if not skip_unknown:
                    return "unknown"
                for item in batch.items:
                    if item.unknown:
                        item.unknown = False
                        item.skipped += 1
                        break
                else:
                    return "invalid"
            elif skip_unknown:
                return "invalid"
            batch.attempt = attempt
            if self.sending:
                batch.state = "printer_busy"
                return batch.state
            batch.state = "sending"
            self.sending = True

        try:
            while True:
                with self.lock:
                    if self.batches.get(batch.identifier) is not batch:
                        batch.state = "expired"
                        self.sending = False
                        return batch.state
                    index = next(
                        (number for number, item in enumerate(batch.items)
                         if item.sent + item.skipped < item.copies),
                        len(batch.items),
                    )
                    if index == len(batch.items):
                        batch.state = "sent"
                        self.sending = False
                        for item in batch.items:
                            job = self.jobs.get(item.job_id)
                            if job and job.state == "ready":
                                self._finish_locked(job, "sent")
                        self._release_batch_locked(batch)
                        return batch.state
                    item = batch.items[index]
                    if item.unknown:
                        batch.state = "unknown"
                        self.sending = False
                        return batch.state
                    job = self.jobs.get(item.job_id)
                    if not job:
                        batch.state = "expired"
                        self.sending = False
                        self._release_batch_locked(batch, cleanup_jobs=True)
                        return batch.state
                    if job.state != "ready":
                        batch.state = "preparation_failed"
                        self.sending = False
                        return batch.state
                    if profile_matches is not None and not profile_matches(job):
                        batch.state = "profile_changed"
                        self.sending = False
                        return batch.state
                    if job.profile is None:
                        batch.state = "preparation_failed"
                        self.sending = False
                        return batch.state
                    try:
                        with (job.directory / "print.zpl").open("rb") as stream:
                            payload = stream.read(MAX_UPLOAD_BYTES + 1)
                        if not 1 <= len(payload) <= MAX_UPLOAD_BYTES:
                            raise ValueError("Invalid prepared payload length")
                    except (OSError, ValueError):
                        batch.state = "preparation_failed"
                        self.sending = False
                        return batch.state
                    profile = job.profile

                try:
                    send_payload(payload, profile)
                except ConnectionFailed:
                    with self.lock:
                        batch.state = "connection_failed"
                        self.sending = False
                    return batch.state
                except Exception:
                    with self.lock:
                        item.unknown = True
                        batch.state = "unknown"
                        self.sending = False
                    return batch.state
                with self.lock:
                    item.sent += 1
        finally:
            with self.lock:
                if self.sending and batch.state == "sending":
                    batch.state = "unknown"
                    self.sending = False

    def read_preview(self, job: PrintJob, page_number: int) -> bytes | None:
        with self.lock:
            if self.jobs.get(job.identifier) is not job or job.file_type not in {"pdf", "label"}:
                return None
            if job.state in FINAL_STATES or not 1 <= page_number <= job.page_count:
                return None
            try:
                return (job.directory / f"page-{page_number:03}.png").read_bytes()
            except OSError:
                return None

    def discard(self, job: PrintJob) -> bool:
        with self.lock:
            if self.jobs.get(job.identifier) is job and job.state == "ready" and job.identifier not in self.reserved_jobs:
                self._remove_files_locked(job.directory)
                del self.jobs[job.identifier]
                return True
            return False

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
            if job.identifier in self.reserved_jobs:
                return "batch_reserved"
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
