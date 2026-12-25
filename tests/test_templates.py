from __future__ import annotations

import json
import subprocess
import stat
import sys
import threading
import uuid

import pytest

from zebra_print.i18n import LocalizedValueError
from zebra_print.templates import TemplateStore


def _layout(name="Synthetic layout"):
    return {
        "name": name,
        "media_id": "40x25",
        "elements": [
            {"type": "text", "value": "DEMO-42", "x_mm": 2, "y_mm": 2, "width_mm": 20, "height_mm": 8}
        ],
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