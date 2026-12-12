"""Feedback loop: intake, classification, tracking and regression export."""
import json

import pytest

from evivibe import feedback as fb


@pytest.fixture()
def store(tmp_path):
    return fb.FeedbackStore(str(tmp_path / "feedback.json"))


def test_intake_persists_and_auto_triages(store):
    item = store.add(work_id="w1", finding_id="f1", reason="报告引用的行号是错的",
                      category="evidence_misread", finding_title="缺少输入校验")
    assert item.status == "new"
    assert item.timeline[0]["action"] == "created"
    triaged = store.triage(item.id, category="evidence_misread", assignee="reviewer-1")
    assert triaged.status == "triaged"
    assert triaged.assignee == "reviewer-1"
    assert store.get(item.id).category == "evidence_misread"
    assert len(store.all()) == 1


def test_duplicate_open_feedback_merges(store):
    a = store.add(work_id="w", finding_id="f", reason="第一条说明")
    b = store.add(work_id="w", finding_id="f", reason="补充了反证",
                  category="probe_false_positive",
                  counter_evidence="utils.py:42")
    assert a.id == b.id
    assert len(store.all()) == 1
    assert b.reason == "补充了反证"
    assert any(x["action"] == "updated" for x in b.timeline)


def test_state_machine_rejects_illegal_transitions(store):
    item = store.add(work_id="w", finding_id="f", reason="说明")
    with pytest.raises(ValueError):
        item.transition("verified")
    assert store.decide(item.id, to="accepted") is not None
    assert store.decide(item.id, to="verified") is not None
    with pytest.raises(ValueError):
        store.decide(item.id, to="accepted")


def test_accepted_feedback_becomes_regression_sample(tmp_path, store):
    a = store.add(work_id="w", finding_id="f", reason="凭空编造了这个函数",
                  category="hallucination", finding_title="不存在的调用")
    store.decide(a.id, to="accepted", resolution="已确认，撤销该条意见")
    out = store.export_training(str(tmp_path / "train.jsonl"))
    assert out["n"] == 1
    rows = [json.loads(x) for x in
            (tmp_path / "train.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["category"] == "hallucination"
    assert rows[0]["resolution"] == "已确认，撤销该条意见"
    assert store.insights()["regression_ready"] == 1


def test_stats_and_priority_actions(store):
    store.add(work_id="w", finding_id="f1", reason="不存在这个符号",
              category="hallucination")
    store.add(work_id="w", finding_id="f2", reason="严重等级标得太高",
              category="severity_wrong")
    s = store.stats()
    assert s["total"] == 2 and s["pending"] == 2
    ins = store.insights()
    assert ins["actions"][0]["category"] == "hallucination"
    assert ins["actions"][0]["priority"] == "urgent"


def test_auto_category_is_deterministic():
    assert fb.auto_category("这段代码里根本不存在这个函数") == "hallucination"
    assert fb.auto_category("引用的片段行号不对") == "evidence_misread"
    assert fb.auto_category("静态检查误报，本来就这么写") == "probe_false_positive"
    assert fb.auto_category("这个需求本来就要这么做") == "requirement_misread"
    assert fb.auto_category("扣分太严重了") == "severity_wrong"
    assert fb.auto_category("随便说一句") == "other"


def test_validation():
    with pytest.raises(ValueError):
        fb.Feedback(work_id="w", finding_id="f", reason="   ")
    with pytest.raises(ValueError):
        fb.Feedback(work_id="w", finding_id="f", reason="ok", category="nope")


def test_compare_data_rebuilds_before_after():
    from evivibe import gui
    f = {
        "path": "a.py",
        "chunks": [{"start": 1, "end": 4,
                    "text": "  1| def a():\n  2|     x = 1\n  3|     return x\n  4| \n"}],
        "hunks": [{"old_start": 2, "old_len": 1,
                   "removed": ["    x = 1"], "added": ["    x = 2"]}],
    }
    out = gui._build_file_compare(f)
    assert out["before"][1]["text"] == "    x = 1"
    assert out["after"][1]["text"] == "    x = 2"
    assert out["hunks_applied"] == 1
    assert any(r["type"] == "del" for r in out["rows"])
    assert any(r["type"] == "add" for r in out["rows"])


def test_wait_tips_include_practice_prompt():
    from evivibe import gui
    d = gui._wait_tips(0)
    assert len(d["tips"]) >= 6
    assert any(t.get("practice") for t in d["tips"])
    assert d["practice_url"]


def test_wait_tips_do_not_advertise_retired_zeroing_rule():
    """The bubble must describe the current risk-flag standard, not the
    retired one-vote-veto / hard-gate zeroing rule."""
    from evivibe import gui
    for seed in range(len(gui._WAIT_QUESTIONS)):
        for tip in gui._wait_tips(seed)["tips"]:
            text = tip["q"] + tip["a"] + tip.get("tag", "")
            assert "记为 0" not in text
            assert "硬门槛" not in text
            assert "0 分是怎么来的" not in text
            # No defensive "we changed the rule" phrasing in user-facing copy.
            for word in ("不再", "归零", "旧版", "一票否决", "不会把总分"):
                assert word not in text, (tip["tag"], word)
