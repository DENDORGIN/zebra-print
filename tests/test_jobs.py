from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from zebra_print.jobs import JOB_TTL, JobStore
from zebra_print.profiles import profile_from_data
from zebra_print.transport import ConnectionFailed, SendOutcomeUnknown


def test_job_is_owned_and_connection_failure_can_be_retried(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", None)
    next_job = store.create("session-a", profile, "next.zpl", "zpl", b"next", None)
    sends = []

    def fail_then_send(payload, _):
        if payload == b"fixture":
            raise ConnectionFailed
        sends.append(payload)

    monkeypatch.setattr("zebra_print.jobs.send_payload", fail_then_send)

    assert store.get(job.identifier, "session-b") is None
    assert store.print_job(job) == "connection_failed"
    assert job.state == "ready"
    assert store.sending is False
    assert store.print_job(next_job) == "sent"
    assert sends == [b"next"]
    store.close()


def test_uncertain_send_does_not_repeat(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", None)
    sends = []

    def fail_after_connect(payload, selected_profile):
        sends.append(payload)
        raise SendOutcomeUnknown

    monkeypatch.setattr("zebra_print.jobs.send_payload", fail_after_connect)

    assert store.print_job(job) == "unknown"
    assert store.print_job(job) == "unknown"
    assert len(sends) == 1
    store.close()


def test_expired_job_is_removed_before_access(tmp_path):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", None)
    job.created = time.monotonic() - JOB_TTL - 1

    assert store.get(job.identifier, "session-a") is None
    assert not job.directory.exists()
    store.close()


def test_concurrent_confirmation_of_same_job_sends_only_once(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", None)
    entered_send = threading.Event()
    finish_send = threading.Event()
    sends = []

    def wait_during_send(payload, selected_profile):
        sends.append(payload)
        entered_send.set()
        finish_send.wait(timeout=2)

    monkeypatch.setattr("zebra_print.jobs.send_payload", wait_during_send)
    sender = threading.Thread(target=store.print_job, args=(job,))
    sender.start()
    assert entered_send.wait(timeout=1)

    assert store.print_job(job) == "sending"
    finish_send.set()
    sender.join(timeout=2)

    assert job.state == "sent"
    assert sends == [b"fixture"]
    store.close()


def test_distinct_jobs_do_not_send_to_the_same_printer_concurrently(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    first = store.create("session-a", profile, "first.zpl", "zpl", b"first", None)
    second = store.create("session-a", profile, "second.zpl", "zpl", b"second", None)
    entered_send = threading.Event()
    finish_send = threading.Event()

    def wait_during_send(payload, selected_profile):
        entered_send.set()
        finish_send.wait(timeout=2)

    monkeypatch.setattr("zebra_print.jobs.send_payload", wait_during_send)
    first_sender = threading.Thread(target=store.print_job, args=(first,))
    first_sender.start()
    assert entered_send.wait(timeout=1)
    assert store.print_job(second) == "printer_busy"
    finish_send.set()
    first_sender.join(timeout=2)

    assert first.state == "sent"
    assert second.state == "ready"
    assert store.print_job(second) == "sent"
    store.close()



def test_normal_close_removes_owned_files_and_leaves_other_directories(tmp_path):
    root = tmp_path / "jobs"
    store = JobStore(root)
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("owner", profile, "sample.zpl", "zpl", b"fixture", None)
    unrelated = root / "notes"
    unrelated.mkdir()
    with pytest.raises(RuntimeError, match="інший процес"):
        JobStore(root)
    assert job.directory.is_dir()
    store.close()
    assert not job.directory.exists()
    assert unrelated.is_dir()


def test_startup_purges_job_after_abrupt_process_exit(tmp_path):
    child = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from pathlib import Path
from zebra_print.jobs import JobStore
from zebra_print.profiles import profile_from_data
store = JobStore(Path(sys.argv[1]))
profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
job = store.create("owner", profile, "sample.zpl", "zpl", b"fixture", None)
print(job.identifier, flush=True)
os._exit(0)
""", str(tmp_path)],
        check=True, capture_output=True, text=True, timeout=5,
    )
    identifier = child.stdout.strip()
    assert (tmp_path / identifier / "print.zpl").exists()
    store = JobStore(tmp_path)
    try:
        assert store.get(identifier, "owner") is None
        assert not (tmp_path / identifier).exists()
    finally:
        store.close()


def test_startup_and_close_preserve_unmarked_matching_directory(tmp_path):
    unrelated = tmp_path / ("a" * 32)
    unrelated.mkdir(mode=0o700)
    unrelated.chmod(0o700)
    note = unrelated / "synthetic-project-note.txt"
    note.write_text("keep this unrelated data", encoding="utf-8")

    store = JobStore(tmp_path)
    try:
        assert note.read_text(encoding="utf-8") == "keep this unrelated data"
        assert list(store._job_directories()) == []
    finally:
        store.close()

    assert note.read_text(encoding="utf-8") == "keep this unrelated data"


def test_startup_recovers_cleanup_interrupted_between_payload_files(tmp_path):
    create_job = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from pathlib import Path
from zebra_print.jobs import JOB_MARKER_NAME, JobStore
from zebra_print.profiles import profile_from_data

root = Path(sys.argv[1])
store = JobStore(root)
profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})

def convert(_source, directory, _profile):
    (directory / "preview.png").write_bytes(b"synthetic preview")
    (directory / "page-001.zpl").write_bytes(b"^XA^XZ")
    return 1

job = store.create("owner", profile, "sample.pdf", "pdf", b"synthetic", convert)
print(job.identifier, flush=True)
os._exit(79)
""", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert create_job.returncode == 79, create_job.stderr
    identifier = create_job.stdout.strip()
    directory = tmp_path / identifier
    assert (directory / ".zebra-print-job").is_file()
    remaining = [entry for entry in directory.iterdir() if entry.name != ".zebra-print-job"]
    assert len(remaining) == 2

    interrupt_startup = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from pathlib import Path
from zebra_print.jobs import JOB_MARKER_NAME, JobStore

root, directory = Path(sys.argv[1]), Path(sys.argv[2])
unlink = Path.unlink

def interrupt_after_one_payload(path, *args, **kwargs):
    result = unlink(path, *args, **kwargs)
    if path.parent == directory and path.name != JOB_MARKER_NAME:
        remaining = [entry for entry in directory.iterdir() if entry.name != JOB_MARKER_NAME]
        if remaining:
            os._exit(80)
    return result

Path.unlink = interrupt_after_one_payload
store = JobStore(root)
print("startup cleanup returned", flush=True)
store.close()
""", str(tmp_path), str(directory)],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert interrupt_startup.returncode == 80, interrupt_startup.stderr
    assert (directory / ".zebra-print-job").is_file()
    remaining = [entry for entry in directory.iterdir() if entry.name != ".zebra-print-job"]
    assert len(remaining) == 1

    unrelated = tmp_path / ("notes" * 8)
    unrelated.mkdir(mode=0o700)
    note = unrelated / "keep.txt"
    note.write_text("unrelated", encoding="utf-8")
    store = JobStore(tmp_path)
    try:
        assert not directory.exists()
        assert list(store._job_directories()) == []
        assert note.read_text(encoding="utf-8") == "unrelated"
    finally:
        store.close()


def test_storage_cap_counts_ready_jobs_and_reserves_pdf_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("zebra_print.jobs.MAX_STORAGE_BYTES", 30)
    monkeypatch.setattr("zebra_print.jobs.PDF_WORKSPACE_BYTES", 10)
    store = JobStore(tmp_path)
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    try:
        first = store.create("owner", profile, "sample.zpl", "zpl", b"0123456789", None)
        with pytest.raises(OverflowError):
            store.create("owner", profile, "sample.zpl", "zpl", b"01234567890", None)
        with pytest.raises(OverflowError):
            store.create("owner", profile, "sample.pdf", "pdf", b"1", pytest.fail)
        assert list(store._job_directories()) == [first.directory]
        store.discard(first)
        assert not first.directory.exists()
    finally:
        store.close()


@pytest.mark.parametrize("failure", ["missing", "cannot_read", "cannot_write"])
def test_failed_preparation_cleans_files_without_opening_tcp(tmp_path, monkeypatch, failure):
    store = JobStore(tmp_path)
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    sent = []
    monkeypatch.setattr("zebra_print.jobs.send_payload", lambda data, _: sent.append(data))
    original_open = Path.open
    try:
        good = store.create("owner", profile, "good.zpl", "zpl", b"next", None)
        if failure == "cannot_write":
            def open_failed(path, mode="r", *args, **kwargs):
                if path.name == "print.zpl" and mode == "wb":
                    raise OSError("no space")
                return original_open(path, mode, *args, **kwargs)

            monkeypatch.setattr(Path, "open", open_failed)
            with pytest.raises(OSError, match="no space"):
                store.create("owner", profile, "sample.zpl", "zpl", b"fixture", None)
            assert list(store._job_directories()) == [good.directory]
        else:
            bad = store.create("owner", profile, "bad.zpl", "zpl", b"previous", None)
            payload = bad.directory / "print.zpl"
            if failure == "missing":
                payload.unlink()
            else:
                def open_failed(path, *args, **kwargs):
                    if path == payload:
                        raise PermissionError("cannot read")
                    return original_open(path, *args, **kwargs)

                monkeypatch.setattr(Path, "open", open_failed)

            assert store.print_job(bad) == "preparation_failed"
            assert store.print_job(bad) == "preparation_failed"
            assert not bad.directory.exists()
        assert sent == []
        assert store.print_job(good) == "sent"
        assert sent == [b"next"]
        assert not good.directory.exists()
        assert good.profile is None and not good.filename
    finally:
        store.close()


def test_cleanup_failure_does_not_hold_printer_or_repeat_send(tmp_path, monkeypatch):
    from zebra_print import jobs

    store = JobStore(tmp_path)
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    unlink = Path.unlink
    try:
        first = store.create("owner", profile, "first.zpl", "zpl", b"first", None)
        next_job = store.create("owner", profile, "next.zpl", "zpl", b"next", None)
        sent = []
        monkeypatch.setattr(jobs, "send_payload", lambda data, _: sent.append(data))
        fail_once = True

        def deferred_cleanup(path, *args, **kwargs):
            nonlocal fail_once
            if path == first.directory / "print.zpl" and fail_once:
                fail_once = False
                raise PermissionError("temporary cleanup error")
            return unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", deferred_cleanup)
        assert store.print_job(first) == "sent"
        assert first.directory.exists()
        assert store.print_job(next_job) == "sent"
        assert not first.directory.exists()
        assert store.print_job(first) == "sent"
        assert sent == [b"first", b"next"]
    finally:
        store.close()
