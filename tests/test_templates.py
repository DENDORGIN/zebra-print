from __future__ import annotations

import json
import hashlib
import io
import os
import shutil
import subprocess
import stat
import sys
import threading
import time
import uuid

import pytest
from PIL import Image

from zebra_print.i18n import LocalizedValueError
from zebra_print.templates import TemplateStore, template_content_revision


def _layout(name="Synthetic layout"):
    return {
        "name": name,
        "media_id": "40x25",
        "elements": [
            {"type": "text", "value": "DEMO-42", "x_mm": 2, "y_mm": 2, "width_mm": 20, "height_mm": 8}
        ],
    }


def _png_bytes():
    output = io.BytesIO()
    Image.new("RGBA", (4, 2), (20, 40, 60, 128)).save(output, format="PNG")
    return output.getvalue()


def _image_layout(asset, name="Synthetic image layout"):
    return {
        "name": name,
        "media_id": "40x25",
        "elements": [{
            "type": "image",
            "value": "synthetic-logo.png",
            "x_mm": 4,
            "y_mm": 4,
            "width_mm": 24,
            "height_mm": 10,
            "asset_id": asset["asset_id"],
            "asset_sha256": asset["asset_sha256"],
            "asset_format": asset["asset_format"],
        }],
    }


def _expect_error(key, operation):
    with pytest.raises(LocalizedValueError) as error:
        operation()
    assert error.value.key == f"error.{key}"


def test_templates_persist_with_private_permissions_and_crud(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)

    created = store.create(_layout())
    assert created["name"] == "Synthetic layout"
    assert created["schema_version"] == 1
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    path = root / f"{created['id']}.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    restarted = TemplateStore(root)
    assert restarted.get(created["id"]) == created
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json, sys; from pathlib import Path; from zebra_print.templates import TemplateStore; "
            "print(json.dumps(TemplateStore(Path(sys.argv[1])).get(sys.argv[2])))",
            str(root),
            created["id"],
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    assert json.loads(result.stdout) == created

    updated = restarted.update(created["id"], _layout("Renamed layout"))
    assert updated["id"] == created["id"]
    assert updated["created_at"] == created["created_at"]
    assert updated["updated_at"] >= created["updated_at"]
    assert restarted.delete(created["id"]) is True
    _expect_error("template_not_found", lambda: restarted.get(created["id"]))


def test_templates_validate_model_and_library_limit(tmp_path, monkeypatch):
    import zebra_print.templates as templates_module

    monkeypatch.setattr(templates_module, "MAX_TEMPLATES", 1)
    store = TemplateStore(tmp_path / "templates")
    store.create(_layout())
    _expect_error("template_library_full", lambda: store.create(_layout("Second layout")))

    invalid = _layout()
    invalid["elements"] = [{"type": "zpl", "value": "^XA", "x_mm": 0, "y_mm": 0, "width_mm": 1, "height_mm": 1}]
    _expect_error("template_invalid", lambda: store.create(invalid))

    invalid = _layout()
    invalid["elements"][0]["type"] = ["text"]
    _expect_error("template_invalid", lambda: store.create(invalid))

    invalid = _layout("x" * 81)
    _expect_error("template_invalid", lambda: store.create(invalid))


def test_empty_templates_are_rejected_but_legacy_empty_drafts_remain_editable(tmp_path):
    store = TemplateStore(tmp_path / "templates")
    valid = store.create(_layout())
    empty = _layout("Empty layout")
    empty["elements"] = []

    _expect_error("layout_invalid", lambda: store.create(empty))
    _expect_error("layout_invalid", lambda: store.update(valid["id"], empty))

    legacy = {**valid, "name": "Legacy empty draft", "elements": []}
    (store.root / f"{valid['id']}.json").write_text(json.dumps(legacy), encoding="utf-8")
    entries, errors = store.list_templates()

    assert errors == []
    assert entries == [legacy]
    assert store.get(valid["id"]) == legacy

    repaired = store.update(valid["id"], _layout("Repaired draft"))
    assert repaired["name"] == "Repaired draft"
    assert repaired["elements"] == _layout()["elements"]


def test_templates_reject_overlaps_but_allow_touching_edges(tmp_path):
    store = TemplateStore(tmp_path / "templates")
    valid = store.create(_layout())
    overlapping = _layout("Overlapping layout")
    overlapping["elements"].append({
        "type": "text", "value": "SECOND", "x_mm": 21, "y_mm": 2,
        "width_mm": 10, "height_mm": 8,
    })

    _expect_error("layout_overlap", lambda: store.create(overlapping))
    _expect_error("layout_overlap", lambda: store.update(valid["id"], overlapping))
    assert store.get(valid["id"]) == valid

    touching = _layout("Touching layout")
    touching["elements"].append({
        "type": "text", "value": "SECOND", "x_mm": 22, "y_mm": 2,
        "width_mm": 10, "height_mm": 8,
    })
    assert len(store.create(touching)["elements"]) == 2


def test_template_library_total_size_limit(tmp_path, monkeypatch):
    import zebra_print.templates as templates_module

    monkeypatch.setattr(templates_module, "MAX_LIBRARY_BYTES", 1)
    store = TemplateStore(tmp_path / "templates")
    _expect_error("template_library_full", lambda: store.create(_layout()))


def test_unknown_version_and_corrupt_files_are_reported_without_hiding_valid_entries(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    valid = store.create(_layout())
    unknown_id = str(uuid.uuid4())
    corrupt_id = str(uuid.uuid4())
    (root / f"{unknown_id}.json").write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
    (root / f"{corrupt_id}.json").write_text("{broken", encoding="utf-8")

    entries, errors = store.list_templates()
    assert [entry["id"] for entry in entries] == [valid["id"]]
    assert {error["error_code"] for error in errors} == {
        "error.template_version_unknown", "error.template_corrupt",
    }
    _expect_error("template_version_unknown", lambda: store.get(unknown_id))
    _expect_error("template_corrupt", lambda: store.get(corrupt_id))


def test_media_references_are_read_from_corrupt_records_when_ids_are_trustworthy(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    references = {"58x43", str(uuid.uuid4())}
    for media_id in references:
        identifier = str(uuid.uuid4())
        (root / f"{identifier}.json").write_text(json.dumps({
            "schema_version": 1,
            "id": identifier,
            "name": 42,
            "media_id": media_id,
            "elements": [],
            "created_at": "2026-12-25T00:00:00Z",
            "updated_at": "2026-12-25T00:00:00Z",
        }), encoding="utf-8")

    known, uncertain = store.media_references()

    assert known == references
    assert uncertain is False


def test_media_references_fail_closed_for_unreadable_or_missing_media_ids_without_rewriting(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    unreadable_id = str(uuid.uuid4())
    duplicate_id = str(uuid.uuid4())
    missing_id = str(uuid.uuid4())
    symlink_id = str(uuid.uuid4())
    unreadable_path = root / f"{unreadable_id}.json"
    duplicate_path = root / f"{duplicate_id}.json"
    missing_path = root / f"{missing_id}.json"
    outside_path = tmp_path / "outside.json"
    symlink_path = root / f"{symlink_id}.json"
    unreadable_path.write_bytes(b"{broken")
    duplicate_path.write_bytes(b'{"media_id":"58x43","media_id":"40x25"}')
    missing_data = {"schema_version": 1, "id": missing_id, "name": "Missing media", "elements": []}
    missing_path.write_text(json.dumps(missing_data), encoding="utf-8")
    outside_data = json.dumps({"media_id": "58x43"})
    outside_path.write_text(outside_data, encoding="utf-8")
    symlink_path.symlink_to(outside_path)
    originals = {path: path.read_bytes() for path in (unreadable_path, duplicate_path, missing_path, outside_path)}

    references, uncertain = store.media_references()

    assert references == set()
    assert uncertain is True
    assert {path: path.read_bytes() for path in originals} == originals


def test_template_store_rejects_symlink_and_oversized_records(tmp_path):
    root = tmp_path / "templates"
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_layout()), encoding="utf-8")
    store = TemplateStore(root)
    link_id = str(uuid.uuid4())
    (root / f"{link_id}.json").symlink_to(outside)
    oversized_id = str(uuid.uuid4())
    (root / f"{oversized_id}.json").write_bytes(b" " * (store.MAX_TEMPLATE_BYTES + 1))

    for identifier in (link_id, oversized_id):
        _expect_error("template_corrupt", lambda: store.get(identifier))
    assert outside.read_text(encoding="utf-8") == json.dumps(_layout())


def test_parallel_template_creates_respect_library_limit(tmp_path, monkeypatch):
    import zebra_print.templates as templates_module

    monkeypatch.setattr(templates_module, "MAX_TEMPLATES", 3)
    store = TemplateStore(tmp_path / "templates")
    barrier = threading.Barrier(8)
    created = []
    failures = []

    def create(index):
        barrier.wait()
        try:
            created.append(store.create(_layout(f"Concurrent {index}")))
        except LocalizedValueError as exc:
            failures.append(exc.key)

    threads = [threading.Thread(target=create, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert len(created) == 3
    assert failures == ["error.template_library_full"] * 5
    assert len({template["id"] for template in created}) == 3
    assert len(store.list_templates()[0]) == 3


def test_image_assets_are_private_session_scoped_and_committed_with_v1_template(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    owner = "synthetic-session-owner"
    contents = _png_bytes()
    asset = store.upload_asset(owner, contents)
    owner_directory = root / "assets" / "staged" / hashlib.sha256(owner.encode()).hexdigest()
    staged_path = owner_directory / f"{asset['asset_id']}.png"
    permanent_path = root / "assets" / f"{asset['asset_id']}.png"

    assert asset["asset_format"] == "png"
    assert asset["asset_sha256"] == hashlib.sha256(contents).hexdigest()
    assert (asset["width"], asset["height"]) == (4, 2)
    assert stat.S_IMODE((root / "assets").stat().st_mode) == 0o700
    assert stat.S_IMODE(owner_directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(staged_path.stat().st_mode) == 0o600
    assert not permanent_path.exists()
    _expect_error("template_invalid", lambda: store.create(_image_layout(asset), owner="other-session"))
    assert not permanent_path.exists()
    assert staged_path.read_bytes() == contents

    saved = store.create(_image_layout(asset), owner=owner)
    assert saved["schema_version"] == 1
    assert store.get(saved["id"]) == saved
    assert permanent_path.read_bytes() == contents
    assert stat.S_IMODE(permanent_path.stat().st_mode) == 0o600
    assert not staged_path.exists()
    assert store.get_asset(asset["asset_id"], asset["asset_sha256"], "png") == contents
    assert TemplateStore(root).get(saved["id"]) == saved


def test_image_asset_template_write_failure_restores_staging_and_keeps_no_record(tmp_path, monkeypatch):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    owner = "synthetic-session-owner"
    asset = store.upload_asset(owner, _png_bytes())
    staged_path = root / "assets" / "staged" / hashlib.sha256(owner.encode()).hexdigest() / f"{asset['asset_id']}.png"
    permanent_path = root / "assets" / f"{asset['asset_id']}.png"

    def fail_write(*_args):
        raise OSError("synthetic atomic-write failure")

    monkeypatch.setattr(store, "_atomic_write", fail_write)
    with pytest.raises(OSError):
        store.create(_image_layout(asset), owner=owner)

    assert staged_path.is_file()
    assert not permanent_path.exists()
    assert store.list_templates()[0] == []


def test_image_asset_update_retains_recent_orphan_then_removes_it_after_grace_period(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    owner = "synthetic-session-owner"
    asset = store.upload_asset(owner, _png_bytes())
    saved = store.create(_image_layout(asset), owner=owner)
    asset_path = root / "assets" / f"{asset['asset_id']}.png"
    assert asset_path.is_file()

    updated = store.update(saved["id"], _layout("No image"))

    assert updated["elements"] == _layout("No image")["elements"]
    assert asset_path.is_file()
    stale_time = time.time() - 25 * 60 * 60
    os.utime(asset_path, (stale_time, stale_time))
    store.delete(updated["id"])
    assert not asset_path.exists()


def test_image_asset_copy_and_delete_keep_shared_asset_until_last_template_is_removed(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    owner = "synthetic-session-owner"
    asset = store.upload_asset(owner, _png_bytes())
    original = store.create(_image_layout(asset, "Original"), owner=owner)
    copy = store.create(_image_layout(asset, "Copy"), owner="other-session")
    asset_path = root / "assets" / f"{asset['asset_id']}.png"

    assert store.delete(original["id"])
    assert asset_path.is_file()
    assert store.get(copy["id"]) == copy
    assert store.delete(copy["id"])
    assert asset_path.is_file()
    stale_time = time.time() - 25 * 60 * 60
    os.utime(asset_path, (stale_time, stale_time))
    store.create(_layout("Cleanup trigger"))
    assert not asset_path.exists()


def test_invalid_image_upload_does_not_create_staged_assets(tmp_path):
    store = TemplateStore(tmp_path / "templates")

    _expect_error("image_invalid", lambda: store.upload_asset("synthetic-session-owner", b"not an image"))

    staged = store.root / "assets" / "staged"
    assert list(staged.iterdir()) == []


def test_image_assets_survive_library_backup_restore_and_are_part_of_revision(tmp_path):
    root = tmp_path / "templates"
    store = TemplateStore(root)
    owner = "synthetic-session-owner"
    contents = _png_bytes()
    asset = store.upload_asset(owner, contents)
    saved = store.create(_image_layout(asset), owner=owner)
    backup = tmp_path / "restored-templates"
    shutil.copytree(root, backup)
    restored = TemplateStore(backup)

    assert restored.get(saved["id"]) == saved
    assert restored.get_asset(asset["asset_id"], asset["asset_sha256"], "png") == contents
    changed = json.loads(json.dumps(saved))
    changed["elements"][0]["asset_sha256"] = "f" * 64
    assert template_content_revision(changed) != template_content_revision(saved)

    (backup / "assets" / f"{asset['asset_id']}.png").write_bytes(b"corrupt image bytes")
    _expect_error("template_corrupt", lambda: restored.get(saved["id"]))