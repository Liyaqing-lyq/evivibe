"""Re-importing the same archive must not pile up -2, -3, ... directories."""

import io
import json
import zipfile

import pytest

from evivibe import gui


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


@pytest.fixture
def isolated(tmp_path):
    saved = dict(gui._STATE)
    gui._setup(str(tmp_path), None, None)
    yield tmp_path
    gui._STATE.clear()
    gui._STATE.update(saved)


def test_same_archive_is_reused_not_duplicated(isolated):
    payload = _zip({"app.py": "print('hello')\n"})
    first = gui._import_work("myproject.zip", payload)
    assert first["existing"] is False
    assert first["work_count"] == 1

    again = gui._import_work("myproject.zip", payload)
    assert again["existing"] is True
    assert again["work_id"] == first["work_id"]
    assert again["dir"] == first["dir"]
    assert gui._count_works() == 1

    manifest = isolated / "works" / first["work_id"] / "work.json"
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    assert meta["import_sha256"]


def test_different_archives_still_create_separate_works(isolated):
    gui._import_work("a.zip", _zip({"app.py": "a = 1\n"}))
    second = gui._import_work("a.zip", _zip({"app.py": "a = 2\n"}))
    assert second["existing"] is False
    assert gui._count_works() == 2


def test_archive_with_own_manifest_also_records_identity(isolated):
    manifest = json.dumps({
        "work_id": "shipped", "title": "Shipped", "author": "dev",
        "ai_tools": [], "requirement": "shipped requirement",
        "expert_labels": {"overall": 0, "dimensions": {}, "severe_defects": []},
    })
    payload = _zip({"work.json": manifest, "app.py": "print(1)\n"})
    first = gui._import_work("shipped.zip", payload)
    assert first["created_manifest"] is False

    meta = json.loads((isolated / "works" / first["work_id"] / "work.json")
                      .read_text(encoding="utf-8"))
    assert meta["requirement"] == "shipped requirement"
    assert meta["import_sha256"]

    again = gui._import_work("shipped.zip", payload)
    assert again["existing"] is True
    assert gui._count_works() == 1


def test_reused_work_is_still_evaluable(isolated):
    """The reuse reply carries the same shape the UI uses to start an eval."""
    payload = _zip({"app.py": "print('hello')\n"})
    first = gui._import_work("myproject.zip", payload)
    again = gui._import_work("myproject.zip", payload)
    for key in ("work_id", "title", "dir", "root", "requirement",
                "created_manifest", "existing", "work_count"):
        assert key in again
    assert again["dir"] == first["dir"]
    assert (isolated / "works" / again["work_id"]).is_dir()
