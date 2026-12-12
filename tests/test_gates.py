from evivibe.gates import evaluate_gates
from evivibe.schema import Evidence, Finding, TaskResult


def _task(tid, ok, category="core"):
    return TaskResult(task_id=tid, category=category, success=ok,
                      steps=[], failure_reason="" if ok else "failed")


def _boot_ev(ok=True):
    return Evidence(kind="build_log", source="boot",
                    summary="boot ok" if ok else "boot failed",
                    payload={"boot_ok": ok})


def test_boot_gate():
    cfg = {"gates": {"require_boot": True}}
    ok = evaluate_gates([], [_boot_ev(True)], [], cfg)
    bad = evaluate_gates([], [_boot_ev(False)], [], cfg)
    assert all(g.passed for g in ok if g.name == "boot")
    assert not any(g.passed for g in bad if g.name == "boot")


def test_core_task_gate():
    cfg = {"gates": {"core_task_success_threshold": 1.0}}
    tasks = [_task("T1", True), _task("T2", False)]
    gates = {g.name: g for g in evaluate_gates(tasks, [_boot_ev()], [], cfg)}
    assert not gates["core_tasks"].passed
    assert "T2" in gates["core_tasks"].reason

    gates = {g.name: g for g in evaluate_gates(
        [_task("T1", True), _task("T2", True)], [_boot_ev()], [], cfg)}
    assert gates["core_tasks"].passed


def test_core_task_gate_skippable_for_static_preview():
    """Static-only mode (bare source import) skips the runtime gates entirely."""
    cfg = {"gates": {"require_core_tasks": False, "require_boot": False}}
    gates = evaluate_gates([], [], [], cfg)
    assert gates  # security gate still present
    assert all(g.name != "core_tasks" for g in gates)
    assert all(g.name != "boot" for g in gates)


def test_security_gate_requires_evidence():
    cfg = {"gates": {"block_critical_security": True}}
    ev = Evidence(kind="static_scan", source="s", summary="eval() found")
    crit_bound = Finding(dimension="security", severity="critical",
                         title="eval", evidence_ids=[ev.id])
    crit_unbound = Finding(dimension="security", severity="critical",
                           title="imagined", evidence_ids=["ghost"])
    gates = {g.name: g for g in evaluate_gates(
        [], [ev], [crit_bound, crit_unbound], cfg)}
    assert not gates["security"].passed  # bound critical finding blocks

    gates = {g.name: g for g in evaluate_gates(
        [], [ev], [crit_unbound], cfg)}
    assert gates["security"].passed  # unbound does not block


def test_boot_gate_ignores_entrypoint_naming_and_missing_flag():
    """A runnable app must not be zeroed for not shipping a boot.ok flag."""
    cfg = {"gates": {"require_boot": True, "require_core_tasks": False,
                     "block_critical_security": False}}
    log = Evidence(kind="runtime_log", source="app",
                   summary="server started on :5000, smoke request 200",
                   payload={"message": "server started on :5000"})
    gate = next(g for g in evaluate_gates([], [log], [], cfg)
                if g.name == "boot")
    assert gate.passed
    assert "boot_ok" in gate.reason


def test_boot_gate_treats_missing_records_as_unobserved():
    cfg = {"gates": {"require_boot": True, "require_core_tasks": False,
                     "block_critical_security": False}}
    gate = next(g for g in evaluate_gates([], [], [], cfg) if g.name == "boot")
    assert gate.passed
    assert "未观测" in gate.reason


def test_boot_gate_still_blocks_explicit_uncontradicted_failure():
    cfg = {"gates": {"require_boot": True, "require_core_tasks": False,
                     "block_critical_security": False}}
    gate = next(g for g in evaluate_gates([], [_boot_ev(False)], [], cfg)
                if g.name == "boot")
    assert not gate.passed
    assert "明确显示失败" in gate.reason


def test_boot_gate_does_not_block_conflicting_evidence():
    """A negative boot flag contradicted by real interaction is not a verdict."""
    cfg = {"gates": {"require_boot": True, "require_core_tasks": False,
                     "block_critical_security": False}}
    ok_task = _task("T1", True)
    gate = next(g for g in evaluate_gates(
        [ok_task], [_boot_ev(False)], [], cfg) if g.name == "boot")
    assert gate.passed


def test_core_tasks_unobserved_when_only_traces_are_missing():
    cfg = {"gates": {"require_boot": False, "block_critical_security": False}}
    tasks = [_task("T1", False), _task("T2", False)]
    for t in tasks:
        t.failure_reason = "no recorded trace for this task"
    gate = next(g for g in evaluate_gates(tasks, [], [], cfg)
                if g.name == "core_tasks")
    assert gate.passed
    assert "未观测" in gate.reason


def test_core_tasks_ignores_traceless_tasks_in_rate():
    cfg = {"gates": {"require_boot": False, "block_critical_security": False}}
    missing = _task("T9", False)
    missing.failure_reason = "no recorded trace for this task"
    gate = next(g for g in evaluate_gates(
        [_task("T1", True), _task("T2", True), missing], [], [], cfg)
        if g.name == "core_tasks")
    assert gate.passed


def test_core_tasks_still_blocks_real_failures():
    cfg = {"gates": {"require_boot": False, "block_critical_security": False}}
    gate = next(g for g in evaluate_gates(
        [_task("T1", True), _task("T2", False)], [], [], cfg)
        if g.name == "core_tasks")
    assert not gate.passed
    assert "T2" in gate.reason


def test_replay_does_not_invent_a_boot_failure():
    """A trace without a boot section is an absent record, not a failed boot."""
    from evivibe.runners.replay import ReplayRunner
    _results, ev = ReplayRunner({}).run(
        None, [{"task_id": "T1", "name": "t", "category": "core",
                "steps": []}])
    assert not any(e.payload.get("boot_ok") is False for e in ev)

    _results, ev = ReplayRunner({"boot": {"ok": False}}).run(
        None, [{"task_id": "T1", "name": "t", "category": "core",
                "steps": []}])
    assert any(e.payload.get("boot_ok") is False for e in ev)


def test_persistence_gate_optional():
    cfg = {"gates": {"require_persistence": True, "require_boot": False,
                     "block_critical_security": False}}
    gates = {g.name: g for g in evaluate_gates(
        [_task("T5", False, "persistence")], [], [], cfg)}
    assert not gates["persistence"].passed

    cfg["gates"]["require_persistence"] = False
    gates = {g.name: g for g in evaluate_gates(
        [_task("T5", False, "persistence")], [], [], cfg)}
    assert "persistence" not in gates
