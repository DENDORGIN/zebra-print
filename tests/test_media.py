from __future__ import annotations

import json
import stat
import subprocess
import tarfile
import threading

import pytest

from zebra_print.i18n import LocalizedValueError
from zebra_print.profiles import MEDIA_PROFILES, MediaCatalog


def _media(name="Synthetic roll", width_mm=60, height_mm=40):
    return {"name": name, "width_mm": width_mm, "height_mm": height_mm}


def _expect_error(key, operation):
    with pytest.raises(LocalizedValueError) as error:
        operation()
    assert error.value.key == f"error.{key}"


def test_media_catalog_persists_private_records_and_keeps_builtin_ids(tmp_path):
    path = tmp_path / "config" / "media.json"
    catalog = MediaCatalog(path)

    created = catalog.create(_media())
    restarted = MediaCatalog(path)

    assert created.identifier not in {media.identifier for media in MEDIA_PROFILES}
    assert (created.width_mm, created.height_mm) == (60, 40)
    assert path.stat().st_mode & 0o777 == 0o600
    assert restarted.resolve(created.identifier) == created
    assert restarted.resolve("40x25") == next(media for media in MEDIA_PROFILES if media.identifier == "40x25")
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "width_mm": 60, "height_mm": 40},
        {"name": "bad\nname", "width_mm": 60, "height_mm": 40},
        {"name": "Too wide", "width_mm": 1000, "height_mm": 40},
        {"name": "Zero", "width_mm": 0, "height_mm": 40},
        {"name": "Boolean", "width_mm": True, "height_mm": 40},
        {"name": "Fraction", "width_mm": 60.5, "height_mm": 40},
        {"name": "Too many dots", "width_mm": 500, "height_mm": 500},
        {"name": "Duplicate built-in size", "width_mm": 100, "height_mm": 150},
        {"name": "Unexpected field", "width_mm": 60, "height_mm": 40, "id": "forged"},
    ],
)
def test_media_catalog_rejects_invalid_or_oversized_records(tmp_path, payload):
    catalog = MediaCatalog(tmp_path / "media.json")

    _expect_error("media_invalid", lambda: catalog.create(payload))

    assert catalog.list() == list(MEDIA_PROFILES)


def test_media_catalog_rejects_duplicate_custom_dimensions_and_names(tmp_path):
    catalog = MediaCatalog(tmp_path / "media.json")
    created = catalog.create(_media())

    _expect_error("media_invalid", lambda: catalog.create(_media("Another name")))
    _expect_error("media_invalid", lambda: catalog.create(_media(created.name.upper(), 70, 45)))


def test_media_catalog_allows_rename_but_protects_in_use_geometry_and_delete(tmp_path):
    catalog = MediaCatalog(tmp_path / "media.json")
    created = catalog.create(_media())

    renamed = catalog.update(created.identifier, _media("Renamed roll"), is_in_use=lambda _id: True)
    assert renamed.name == "Renamed roll"
    _expect_error(
        "media_in_use",
        lambda: catalog.update(created.identifier, _media("Changed roll", 61, 40), is_in_use=lambda _id: True),
    )
    _expect_error("media_in_use", lambda: catalog.delete(created.identifier, is_in_use=lambda _id: True))
    assert catalog.resolve(created.identifier) == renamed

    changed = catalog.update(created.identifier, _media("Renamed roll", 61, 42), is_in_use=lambda _id: False)
    assert (changed.width_mm, changed.height_mm) == (61, 42)
    assert catalog.delete(created.identifier, is_in_use=lambda _id: False)
    assert catalog.resolve(created.identifier) is None
    _expect_error("media_not_found", lambda: catalog.update(created.identifier, _media()))


def test_media_catalog_corruption_is_never_overwritten(tmp_path):
    path = tmp_path / "media.json"
    path.write_text("{broken", encoding="utf-8")
    path.chmod(0o600)
    catalog = MediaCatalog(path)

    _expect_error("media_storage_failed", catalog.list)
    _expect_error("media_storage_failed", lambda: catalog.create(_media()))

    assert path.read_text(encoding="utf-8") == "{broken"


def test_media_catalog_backup_restore_and_legacy_missing_file(tmp_path):
    source = tmp_path / "source" / "config" / "zebra-print" / "media.json"
    catalog = MediaCatalog(source)
    created = catalog.create(_media("Backup roll", 72, 36))
    archive_path = tmp_path / "backup.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        archive.add(source, arcname="config/zebra-print/media.json")

    restored_root = tmp_path / "restored"
    restored_root.mkdir()
    subprocess.run(
        ["tar", "--no-same-owner", "--no-same-permissions", "-xzf", str(archive_path), "-C", str(restored_root)],
        check=True,
    )
    restored_path = restored_root / "config" / "zebra-print" / "media.json"
    restored = MediaCatalog(restored_path)
    assert restored.resolve(created.identifier) == created
    assert stat.S_IMODE(restored_path.stat().st_mode) == 0o600

    legacy = MediaCatalog(tmp_path / "legacy" / "media.json")
    assert legacy.list() == list(MEDIA_PROFILES)


def test_media_catalog_keeps_builtins_read_only(tmp_path):
    catalog = MediaCatalog(tmp_path / "media.json")
    builtin = next(media for media in MEDIA_PROFILES if media.identifier == "40x25")
    payload = {"name": "Replacement", "width_mm": builtin.width_mm, "height_mm": builtin.height_mm}

    _expect_error("media_readonly", lambda: catalog.update(builtin.identifier, payload))
    _expect_error("media_readonly", lambda: catalog.delete(builtin.identifier))


def test_media_catalog_parallel_creates_are_serialized(tmp_path):
    catalog = MediaCatalog(tmp_path / "media.json")
    barrier = threading.Barrier(8)
    created = []
    failures = []

    def create(index):
        barrier.wait()
        try:
            created.append(catalog.create(_media(f"Parallel {index}", 60 + index, 40)))
        except LocalizedValueError as exc:
            failures.append(exc.key)

    threads = [threading.Thread(target=create, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert failures == []
    assert len(created) == 8
    assert len({media.identifier for media in created}) == 8
    assert len(catalog.list()) == len(MEDIA_PROFILES) + 8
    assert stat.S_IMODE((tmp_path / "media.json").stat().st_mode) == 0o600