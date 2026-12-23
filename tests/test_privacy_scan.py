import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "privacy_scan.py"
SECRET = "zzsecretword"          # made up for the test; matches only the test patterns


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def make_repo(tmp_path, files, author="Nobody", email="nobody@users.noreply.github.com", message="init"):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", *files)
    git(repo, "-c", f"user.name={author}", "-c", f"user.email={email}", "commit", "-q", "-m", message)
    return repo


def patterns(tmp_path, text):
    p = tmp_path / "forbidden.txt"
    p.write_text(text, encoding="utf-8")
    return p


def run(repo, forbidden):
    r = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--repo", str(repo),
                        "--forbidden", str(forbidden)], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_file_hit_exits_1_and_names_pattern_not_text(tmp_path):
    repo = make_repo(tmp_path, {"a.py": f"x = 1\n# {SECRET}\n"})
    code, out = run(repo, patterns(tmp_path, f"# comment\n{SECRET}\n"))
    assert code == 1
    assert "a.py:2" in out and "pattern #1" in out
    assert SECRET not in out


def test_author_email_hit_exits_1(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"}, email=f"{SECRET}@example.invalid")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}@\n"))
    assert code == 1
    assert "commit " in out and "pattern #1" in out
    assert SECRET not in out


def test_commit_message_hit_exits_1(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"}, message=f"note {SECRET}")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1 and "commit " in out and SECRET not in out


def test_clean_repo_exits_0(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"})
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 0


def test_hash_lines_and_blank_lines_are_ignored(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "x = 1  # a comment\n"})
    code, _ = run(repo, patterns(tmp_path, "# comment\n\n   \n#also\nnomatchhere\n"))
    assert code == 0


def test_pattern_numbers_count_pattern_lines_only(tmp_path):
    repo = make_repo(tmp_path, {"a.py": f"{SECRET}\n"})
    code, out = run(repo, patterns(tmp_path, f"# c\nnomatchhere\n\n{SECRET}\n"))
    assert code == 1 and "pattern #2" in out


def test_missing_patterns_file_exits_2(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"})
    code, _ = run(repo, tmp_path / "nope.txt")
    assert code == 2


def test_patterns_apply_exactly_as_written_case_sensitive_unless_flagged(tmp_path):
    forbidden = patterns(tmp_path, r"\bZZTOP\b" + "\n" + "(?i)zzmix\n")
    clean = make_repo(tmp_path, {"a.txt": "zztop\n"})
    assert run(clean, forbidden)[0] == 0
    other = tmp_path / "second"
    other.mkdir()
    hit = make_repo(other, {"a.txt": "ZZMIX\n"})
    code, out = run(hit, forbidden)
    assert code == 1 and "pattern #2" in out


def test_patterns_file_with_a_utf8_bom_keeps_its_numbering(tmp_path):
    repo = make_repo(tmp_path, {"a.py": f"{SECRET}\n"})
    p = tmp_path / "bom.txt"
    p.write_bytes(("\ufeff# comment\n" + SECRET + "\n").encode("utf-8"))
    code, out = run(repo, p)
    assert code == 1 and "pattern #1" in out
    q = tmp_path / "bom2.txt"
    q.write_bytes(("\ufeff" + SECRET + "\n").encode("utf-8"))
    assert run(repo, q)[0] == 1


def test_utf16_tracked_file_is_still_scanned(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "bom16.txt").write_bytes(f"hello {SECRET}\n".encode("utf-16"))
    (repo / "nobom16.txt").write_bytes(f"hello {SECRET}\n".encode("utf-16-le"))
    git(repo, "add", "bom16.txt", "nobom16.txt")
    git(repo, "-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com", "commit", "-q", "-m", "x")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1
    assert "bom16.txt:1" in out and "nobom16.txt:1" in out and SECRET not in out


@pytest.mark.parametrize("text", ["", "\n\n", "# only a comment\n   \n# another\n"])
def test_empty_or_comment_only_patterns_file_exits_2(tmp_path, text):
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"})
    code, out = run(repo, patterns(tmp_path, text))
    assert code == 2 and "no patterns" in out and "clean" not in out


def test_hit_in_a_file_added_then_deleted_is_found_in_history(tmp_path):
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", "gone.py": f"y = '{SECRET}'\n"})
    git(repo, "rm", "-q", "gone.py")
    git(repo, "-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com", "commit", "-q", "-m", "drop")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1
    assert "commit " in out and "gone.py" in out and "pattern #1" in out
    assert SECRET not in out


def load_scan_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("privacy_scan_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_header_path_parsing():
    scan = load_scan_module()
    assert scan._header_path(b"b/plain.py") == "plain.py"
    assert scan._header_path(b"b/with space.py\t") == "with space.py"
    assert scan._header_path(rb'"b/caf\303\251 notes.txt"') == "café notes.txt"
    assert scan._header_path(b'"b/caf\\303\\251 notes.txt"\t') == "café notes.txt"
    assert scan._header_path(rb'"b/say \"hi\" \\ x\ty"') == 'say "hi" \\ x\ty'
    for unparseable in (b'"b/unterminated', b'"no-prefix"', b"/dev/null", b"", rb'"b/bad\9"'):
        assert scan._header_path(unparseable) is None, unparseable


def test_hit_in_a_quoted_file_name_is_found_in_history(tmp_path):
    name = "café notes.txt"
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", name: f"y = '{SECRET}'\n"})
    git(repo, "rm", "-q", name)
    git(repo, "-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com", "commit", "-q", "-m", "drop")
    raw = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=on", "log", "--all", "-p"],
                         capture_output=True).stdout
    assert b'+++ "b/' in raw        # git really quotes this header, so the test is not vacuous
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1
    assert "commit " in out and "pattern #1" in out and SECRET not in out
    assert "caf\\xe9 notes.txt" in out and "<unknown path>" not in out
    out.encode("ascii")


def test_lines_are_scanned_even_when_the_header_cannot_be_parsed():
    import re
    scan = load_scan_module()
    diff = (b"\x01" + b"a" * 40 + b"\n"
            b"diff --git a/x b/x\n"
            b'+++ "b/unterminated\n'
            b"@@ -0,0 +1 @@\n"
            + f"+y = {SECRET}\n".encode())
    hits = scan._scan_diff(diff, [(1, re.compile(SECRET))])
    assert hits == ["commit " + "a" * 12 + " <unknown path> pattern #1"]
