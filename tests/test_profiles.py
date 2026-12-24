from __future__ import annotations

import json

import pytest

from zebra_print.profiles import load_profile, profile_from_data, save_profile, validate_host


@pytest.mark.parametrize(
    ("dpi", "size"),
    [(203, (800, 1200)), (300, (1200, 1800))],
)
def test_profile_uses_exact_100_by_150_mm_grid(dpi, size):
    profile = profile_from_data({"host": "192.168.1.12", "dpi": dpi})
    assert (profile.width_dots, profile.height_dots) == size


@pytest.mark.parametrize("host", ["bad host", "example.com/path", "user@example.com", "-host", ""])
def test_rejects_malformed_printer_addresses(host):
    with pytest.raises(ValueError):
        validate_host(host)


def test_save_profile_is_private_and_can_be_loaded(tmp_path):
    path = tmp_path / "settings" / "printer.json"
    profile = profile_from_data(
        {"name": "Packing desk", "host": "192.168.1.12", "dpi": 300, "port": 9100}
    )

    save_profile(path, profile)

    assert path.stat().st_mode & 0o777 == 0o600
    assert load_profile(path) == profile
    assert json.loads(path.read_text())["host"] == "192.168.1.12"


def test_saving_profile_does_not_change_permissions_of_existing_parent(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    path = shared / "printer.json"
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})

    save_profile(path, profile)

    assert shared.stat().st_mode & 0o777 == 0o755
    assert path.stat().st_mode & 0o777 == 0o600


def test_corrupt_profile_falls_back_to_no_profile(tmp_path):
    path = tmp_path / "printer.json"
    path.write_text("{", encoding="utf-8")
    assert load_profile(path) is None
