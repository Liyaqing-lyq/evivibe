"""A regex hit in prose is not a code call.

The security scan used to match literally every line, including rule-catalogue
titles, docstrings and teaching challenge banks. When the submitted work is a
source tree containing such material, the scanner reported the scanner's own
text as critical vulnerabilities in the work. These tests pin the distinction
between a real call and a quoted mention of one.
"""
from evivibe.analyzers.security_scan import scan_security


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_real_eval_call_still_detected(tmp_path):
    _write(tmp_path, "app.py", "def f(expr):\n    return eval(expr)\n")
    _ev, findings = scan_security(str(tmp_path))
    assert any("eval" in f.title.lower() and f.severity == "critical"
               for f in findings)


def test_rule_catalogue_title_is_not_a_call(tmp_path):
    _write(tmp_path, "rules.py",
           'PATTERNS = [\n'
           '    ("py-eval", r"\\beval\\s*\\(", "critical",\n'
           '     "Dynamic code execution via eval()", {"py"}),\n'
           ']\n')
    _ev, findings = scan_security(str(tmp_path))
    assert not any("eval" in f.title.lower() for f in findings)


def test_docstring_mention_is_not_a_call(tmp_path):
    _write(tmp_path, "module.py",
           '"""This module explains why eval() and exec() are risky.\n'
           'It never calls them.\n'
           '"""\n'
           'def add(a, b):\n    return a + b\n')
    _ev, findings = scan_security(str(tmp_path))
    assert not any("eval" in f.title.lower() or "exec" in f.title.lower()
                   for f in findings)


def test_triple_quoted_challenge_bank_is_not_a_call(tmp_path):
    _write(tmp_path, "challenges.py",
           'CHALLENGES = [\n'
           '    Challenge(\n'
           '        vulnerable=\'\'\'def run(filename):\n'
           '    return os.system(build_cmd(filename))\n'
           '    return pickle.loads(raw)\n'
           '\'\'\'),\n'
           ']\n')
    _ev, findings = scan_security(str(tmp_path))
    titles = " ".join(f.title.lower() for f in findings)
    assert "shell execution" not in titles
    assert "deserialization" not in titles


def test_inline_comment_is_not_a_call(tmp_path):
    _write(tmp_path, "app.py",
           "x = 1  # never call eval(x) here\n"
           "def add(a, b):\n    return a + b\n")
    _ev, findings = scan_security(str(tmp_path))
    assert not any("eval" in f.title.lower() for f in findings)


def test_secret_in_fixture_stays_visible_but_not_critical(tmp_path):
    _write(tmp_path, "tests/config.py",
           'API_KEY = "test-only-not-a-real-key-123456"\n')
    ev, findings = scan_security(str(tmp_path))
    cred = [f for f in findings if "credential" in f.title.lower()]
    assert cred and all(f.severity == "minor" for f in cred)
    assert any(e.payload.get("context") == "fixture" for e in ev)
