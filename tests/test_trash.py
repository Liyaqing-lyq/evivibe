"""Drag-to-bin cleanup must be recoverable and never touch arbitrary paths."""

import io
import json
import zipfile

import pytest

from evivibe import gui, trash


@pytest.fixture
def isolated(tmp_path):
    saved = dict(gui._STATE)
    gui._setup(str(tmp_path), None, None)
    yield tmp_path
    gui._STATE.clear()
    gui._STATE.update(saved)


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _reports(base, work_id, tag="old"):
    out = base / "evivibe-gui-output"
    out.mkdir(exist_ok=True)
    for ext in (".html", ".json", ".md"):
        (out / (work_id + ext)).write_text(tag, encoding="utf-8")
    return out


def _trash(base, work):
    return trash.trash_work(str(base), str(base / "evivibe-gui-output"),
                            work["work_id"], work["dir"], work["title"])


def test_trash_moves_work_and_its_reports(isolated):
    work = gui._import_work("cleanup.zip", _zip({"app.py": "print(1)\n"}))
    wid = work["work_id"]
    _reports(isolated, wid)
    item = _trash(isolated, work)

    assert not (isolated / "works" / wid).exists()
    assert not (isolated / "evivibe-gui-output" / (wid + ".html")).exists()
    assert len(item["reports"]) == 3
    assert (isolated / "data" / ".trash" / item["id"] / "work" / "work.json").is_file()
    assert trash.list_items(str(isolated))["count"] == 1
    assert gui._count_works() == 0
    index = json.loads((isolated / "data" / "trash_index.json").read_text(
        encoding="utf-8"))
    assert index["items"][0]["id"] == item["id"]


def test_restore_puts_everything_back(isolated):
    work = gui._import_work("cleanup.zip", _zip({"app.py": "print(1)\n"}))
    wid = work["work_id"]
    _reports(isolated, wid)
    item = _trash(isolated, work)

    result = trash.restore(str(isolated), str(isolated / "evivibe-gui-output"),
                           item["id"])
    assert result["report_conflicts"] == 0
    assert (isolated / "works" / wid / "app.py").is_file()
    assert (isolated / "evivibe-gui-output" / (wid + ".html")).read_text(
        encoding="utf-8") == "old"
    assert trash.list_items(str(isolated))["count"] == 0
    assert gui._count_works() == 1


def test_restore_never_overwrites_a_newer_report(isolated):
    work = gui._import_work("cleanup.zip", _zip({"app.py": "print(1)\n"}))
    wid = work["work_id"]
    _reports(isolated, wid)
    item = _trash(isolated, work)
    (isolated / "evivibe-gui-output" / (wid + ".html")).write_text(
        "new", encoding="utf-8")

    result = trash.restore(str(isolated), str(isolated / "evivibe-gui-output"),
                           item["id"])
    assert result["report_conflicts"] == 1
    assert (isolated / "evivibe-gui-output" / (wid + ".html")).read_text(
        encoding="utf-8") == "new"
    assert (isolated / "evivibe-gui-output" /
            (wid + "-restored.html")).read_text(encoding="utf-8") == "old"


def test_purge_one_then_empty(isolated):
    a = gui._import_work("a.zip", _zip({"a.py": "a = 1\n"}))
    b = gui._import_work("b.zip", _zip({"b.py": "b = 2\n"}))
    ia, ib = _trash(isolated, a), _trash(isolated, b)
    out = str(isolated / "evivibe-gui-output")

    assert trash.purge(str(isolated), ia["id"])["purged"] == 1
    assert (isolated / "data" / ".trash" / ib["id"]).is_dir()
    assert trash.list_items(str(isolated))["count"] == 1
    assert trash.purge(str(isolated))["purged"] == 1
    assert not (isolated / "data" / ".trash" / ib["id"]).exists()
    assert trash.list_items(str(isolated))["items"] == []
    assert out  # keep the path expression explicit for readability


def test_only_direct_work_folders_can_be_cleaned(isolated):
    with pytest.raises(ValueError):
        trash.trash_work(str(isolated), str(isolated / "evivibe-gui-output"),
                         "x", str(isolated / "elsewhere"))
    work = gui._import_work("a.zip", _zip({"a.py": "a = 1\n"}))
    nested = isolated / "works" / work["work_id"] / "src"
    nested.mkdir()
    with pytest.raises(ValueError):
        trash.trash_work(str(isolated), str(isolated / "evivibe-gui-output"),
                         "x", str(nested))
    assert gui._count_works() == 1


def test_unknown_entry_is_rejected(isolated):
    out = str(isolated / "evivibe-gui-output")
    with pytest.raises(ValueError):
        trash.restore(str(isolated), out, "not-there")
    with pytest.raises(ValueError):
        trash.purge(str(isolated), "not-there")
    with pytest.raises(ValueError):
        trash.purge(str(isolated), "../works")


def test_page_exposes_bin_and_cleanup_routes():
    for token in ('id="trash-bin"', 'id="tb-overlay"', "'/api/trash/' + action",
                  "trashPost('trash'", "trashPost('restore'", "trashPost('purge'",
                  "doTrash", "restoreTrash", "draggable = true"):
        assert token in gui._PAGE
