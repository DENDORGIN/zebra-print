from __future__ import annotations

import threading
import time

from zebra_print.jobs import JOB_TTL, JobStore
from zebra_print.profiles import profile_from_data
from zebra_print.transport import ConnectionFailed, SendOutcomeUnknown


def _copy_zpl(source, directory, profile):
    (directory / "page-001.zpl").write_bytes(source.read_bytes())
    return 1


def test_job_is_owned_and_connection_failure_can_be_retried(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", _copy_zpl)

    def fail_before_connect(*_):
        raise ConnectionFailed

    monkeypatch.setattr("zebra_print.jobs.send_file", fail_before_connect)

    assert store.get(job.identifier, "session-b") is None
    assert store.print_job(job) == "connection_failed"
    assert job.state == "ready"
    store.close()


def test_uncertain_send_does_not_repeat(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", _copy_zpl)
    sends = []

    def fail_after_connect(path, selected_profile):
        sends.append(path.read_bytes())
        raise SendOutcomeUnknown

    monkeypatch.setattr("zebra_print.jobs.send_file", fail_after_connect)

    assert store.print_job(job) == "unknown"
    assert store.print_job(job) == "unknown"
    assert len(sends) == 1
    store.close()


def test_expired_job_is_removed_before_access(tmp_path):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", _copy_zpl)
    job.created = time.monotonic() - JOB_TTL - 1

    assert store.get(job.identifier, "session-a") is None
    assert not job.directory.exists()
    store.close()


def test_concurrent_confirmation_of_same_job_sends_only_once(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    job = store.create("session-a", profile, "label.zpl", "zpl", b"fixture", _copy_zpl)
    entered_send = threading.Event()
    finish_send = threading.Event()
    sends = []

    def wait_during_send(path, selected_profile):
        sends.append(path.read_bytes())
        entered_send.set()
        finish_send.wait(timeout=2)

    monkeypatch.setattr("zebra_print.jobs.send_file", wait_during_send)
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
    first = store.create("session-a", profile, "first.zpl", "zpl", b"first", _copy_zpl)
    second = store.create("session-a", profile, "second.zpl", "zpl", b"second", _copy_zpl)
    entered_send = threading.Event()
    finish_send = threading.Event()

    def wait_during_send(path, selected_profile):
        entered_send.set()
        finish_send.wait(timeout=2)

    monkeypatch.setattr("zebra_print.jobs.send_file", wait_during_send)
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

