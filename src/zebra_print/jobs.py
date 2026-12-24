"""Session-owned temporary print jobs."""

from __future__ import annotations

import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from zebra_print.profiles import PrinterProfile
from zebra_print.transport import ConnectionFailed, SendOutcomeUnknown, send_file

JOB_TTL = 30 * 60
MAX_STORAGE_BYTES = 256 * 1024 * 1024


@dataclass
class PrintJob:
    identifier: str
    owner: str
    directory: Path
    profile: PrinterProfile
    filename: str
    file_type: str
    page_count: int
    created: float = field(default_factory=time.monotonic)
    state: str = "ready"
    lock: threading.Lock = field(default_factory=threading.Lock)


class JobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.jobs: dict[str, PrintJob] = {}
        self.lock = threading.Lock()
        self.printer_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.cleanup_thread = threading.Thread(target=self._cleanup_loop, daemon=True)
        self.cleanup_thread.start()

    def _cleanup_loop(self) -> None:
        while not self.stop_event.wait(60):
            with self.lock:
                self._expire_locked()

    def close(self) -> None:
        self.stop_event.set()
        self.cleanup_thread.join(timeout=1)

    def _expire_locked(self) -> None:
        now = time.monotonic()
        for identifier, job in list(self.jobs.items()):
            if now - job.created > JOB_TTL and not job.lock.locked():
                shutil.rmtree(job.directory, ignore_errors=True)
                del self.jobs[identifier]

    def _storage_usage_locked(self) -> int:
        return sum(
            file.stat().st_size
            for job in self.jobs.values()
            for file in job.directory.rglob("*")
            if file.is_file()
        )

    def create(
        self,
        owner: str,
        profile: PrinterProfile,
        filename: str,
        file_type: str,
        contents: bytes,
        convert,
    ) -> PrintJob:
        with self.lock:
            self._expire_locked()
            if self._storage_usage_locked() + len(contents) > MAX_STORAGE_BYTES:
                raise OverflowError("Тимчасове сховище заповнене. Видаліть старі завдання або зачекайте.")
        if len(contents) > 20 * 1024 * 1024:
            raise OverflowError("Файл перевищує дозволений розмір 20 МіБ.")
        identifier = secrets.token_urlsafe(24)
        directory = self.root / identifier
        directory.mkdir(mode=0o700)
        (directory / "source").write_bytes(contents)
        try:
            page_count = convert(directory / "source", directory, profile)
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        (directory / "source").unlink(missing_ok=True)
        job = PrintJob(
            identifier, owner, directory, profile, filename, file_type, page_count
        )
        with self.lock:
            self._expire_locked()
            if self._storage_usage_locked() + sum(
                file.stat().st_size for file in directory.rglob("*") if file.is_file()
            ) > MAX_STORAGE_BYTES:
                shutil.rmtree(directory, ignore_errors=True)
                raise OverflowError(
                    "Підготовлене завдання перевищує ліміт тимчасового сховища."
                )
            self.jobs[identifier] = job
        return job

    def get(self, identifier: str, owner: str) -> PrintJob | None:
        with self.lock:
            self._expire_locked()
            job = self.jobs.get(identifier)
            return job if job and secrets.compare_digest(job.owner, owner) else None

    def print_job(self, job: PrintJob) -> str:
        if not job.lock.acquire(blocking=False):
            return "sending"
        try:
            if job.state != "ready":
                return job.state
            if not self.printer_lock.acquire(blocking=False):
                return "printer_busy"
            job.state = "sending"
            combined = job.directory / "print.zpl"
            try:
                with self.lock:
                    with combined.open("wb") as output:
                        for page_number in range(1, job.page_count + 1):
                            output.write(
                                (job.directory / f"page-{page_number:03}.zpl").read_bytes()
                            )
                send_file(combined, job.profile)
            except ConnectionFailed:
                job.state = "ready"
                return "connection_failed"
            except SendOutcomeUnknown:
                job.state = "unknown"
            else:
                job.state = "sent"
            finally:
                combined.unlink(missing_ok=True)
                self.printer_lock.release()
            return job.state
        finally:
            job.lock.release()

