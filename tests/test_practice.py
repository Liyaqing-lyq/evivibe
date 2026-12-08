"""Tests for the human practice module: challenge bank, grading, archive."""

from evivibe.practice import challenges, engine, storage
from evivibe.practice.models import DIFFICULTIES


def test_challenge_bank_has_three_difficulties():
    items = challenges.all_challenges()
    assert len(items) >= 9
    for d in DIFFICULTIES:
        group = [c for c in items if c.difficulty == d]
        assert group, f"no challenges for {d}"


def test_difficulty_scale_increases():
    avg = {}
    for d in DIFFICULTIES:
        group = [c.scale for c in challenges.all_challenges()
                 if c.difficulty == d]
        avg[d] = sum(group) / len(group)
    assert avg["easy"] < avg["medium"] < avg["hard"]


def test_reference_solutions_pass_all_challenges():
    for c in challenges.all_challenges():
        a = engine.grade(c, c.reference)
        assert a.breakdown.correctness == 100.0, f"{c.id} correctness"
        assert a.breakdown.completeness == 100.0, f"{c.id} completeness"
        assert a.passed, f"{c.id} reference did not pass"


def test_every_challenge_ships_vulnerable_original():
    for c in challenges.all_challenges():
        assert c.vulnerable.strip(), f"{c.id} has no vulnerable original"
        assert c.public_dict()["vulnerable"] == c.vulnerable


def test_vulnerable_original_never_passes():
    for c in challenges.all_challenges():
        a = engine.grade(c, c.vulnerable)
        assert not a.passed, f"{c.id} original dangerous code passed"
        assert a.breakdown.completeness == 0.0, f"{c.id} counted as rewritten"


def test_starter_code_fails():
    c = challenges.by_id("E01-safe-divide")
    a = engine.grade(c, c.starter)
    assert a.breakdown.completeness == 0.0
    assert not a.passed


def test_insecure_solution_is_penalized():
    c = challenges.by_id("E02-sql-param")
    bad = ('def build_user_query(user_id):\n'
           '    sql = "SELECT * FROM users WHERE id = \'%s\'" % user_id\n'
           '    return sql, [user_id]\n')
    a = engine.grade(c, bad)
    assert a.breakdown.security < 100.0      # unsafe patterns penalized
    assert not a.passed


def test_infinite_loop_is_timeout_not_crash():
    c = challenges.by_id("E01-safe-divide")
    code = "while True:\n    pass\n"
    a = engine.grade(c, code, timeout=2)
    assert a.breakdown.correctness == 0.0
    assert "error" in a.detail["correctness"]


def test_archive_records_best_and_stats(tmp_path):
    path = str(tmp_path / "progress.json")
    c = challenges.by_id("E01-safe-divide")
    a = engine.grade(c, c.reference)
    st = storage.record(a, path)
    st = storage.load(path)
    assert len(st.attempts) == 1
    assert st.best[c.id]["score"] == 100.0
    stats = st.stats(challenges.all_challenges())
    assert stats["solved"] == 1
    assert stats["by_difficulty"]["easy"]["solved"] == 1


def test_public_dict_hides_reference():
    c = challenges.by_id("E01-safe-divide")
    assert "reference" not in c.public_dict()
    assert c.public_dict()["scale"] == c.scale
