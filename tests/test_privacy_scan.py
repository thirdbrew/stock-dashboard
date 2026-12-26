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


def make_repo_with_a_hit_only_in_history(tmp_path):
    """Two commits: the first adds the word in gone.py, the second deletes that file and changes keep.py."""
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", "gone.py": f"y = '{SECRET}'\n"})
    git(repo, "rm", "-q", "gone.py")
    (repo / "keep.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com",
        "commit", "-q", "-a", "-m", "drop")
    return repo


def lose_object(repo, rev):
    sha = subprocess.run(["git", "rev-parse", rev], cwd=repo, check=True, capture_output=True,
                         text=True).stdout.strip()
    obj = repo / ".git" / "objects" / sha[:2] / sha[2:]
    obj.chmod(0o644)          # git writes its objects read-only, and Windows will not delete those
    obj.unlink()


@pytest.mark.parametrize("lost", ["HEAD~1:keep.py", "HEAD~1"], ids=["old file contents", "old commit"])
def test_history_with_a_missing_object_exits_2(tmp_path, lost):
    repo = make_repo_with_a_hit_only_in_history(tmp_path)
    forbidden = patterns(tmp_path, f"{SECRET}\n")
    assert run(repo, forbidden)[0] == 1        # the same history is a hit while git can read it
    lose_object(repo, lost)
    code, out = run(repo, forbidden)
    assert code == 2, out
    assert "history" in out and "clean" not in out and SECRET not in out


@pytest.mark.parametrize("part", ["scan_commits", "scan_history", "scan_history_names"])
def test_no_history_scan_takes_a_git_error_for_no_hits(tmp_path, part):
    repo = make_repo_with_a_hit_only_in_history(tmp_path)
    lose_object(repo, "HEAD~1")
    with pytest.raises(RuntimeError):
        getattr(load_scan_module(), part)(repo, [])


def test_clone_without_old_file_contents_exits_2_when_its_origin_is_out_of_reach(tmp_path):
    repo = make_repo_with_a_hit_only_in_history(tmp_path)
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    for name in ("online", "offline"):
        git(tmp_path, "clone", "-q", "--filter=blob:none", repo.as_uri(), name)
    forbidden = patterns(tmp_path, f"{SECRET}\n")
    assert run(tmp_path / "online", forbidden)[0] == 1        # git fetches the old contents as it reads
    repo.rename(tmp_path / "moved")
    code, out = run(tmp_path / "offline", forbidden)
    assert code == 2, out
    assert "history" in out and "clean" not in out and SECRET not in out


def test_repo_without_commits_is_still_scanned(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text(f"{SECRET}\n", encoding="utf-8")
    git(repo, "add", "a.py")
    assert run(repo, patterns(tmp_path, f"{SECRET}\n"))[0] == 1
    assert run(repo, patterns(tmp_path, "nomatchhere\n"))[0] == 0


def test_hit_in_a_file_added_then_deleted_is_found_in_history(tmp_path):
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", "gone.py": f"y = '{SECRET}'\n"})
    git(repo, "rm", "-q", "gone.py")
    git(repo, "-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com", "commit", "-q", "-m", "drop")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1
    assert "commit " in out and "gone.py" in out and "pattern #1" in out
    assert SECRET not in out


WHO = ("-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com")


def commit(repo, text, message):
    (repo / "a.txt").write_text(text, encoding="utf-8")
    git(repo, "add", "a.txt")
    git(repo, *WHO, "commit", "-q", "-m", message)


def make_merged_repo(tmp_path, merged, after):
    """Two branches change the same line. The merge commit gives it the text `merged`, as a
    conflict resolved by hand does, the next commit the text `after`, and the last one cleans up."""
    repo = make_repo(tmp_path, {"a.txt": "start\n"})
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "side\n", "side")
    git(repo, "checkout", "-q", "main")
    commit(repo, "main\n", "main")
    git(repo, *WHO, "merge", "-q", "--no-commit", "-s", "ours", "side")
    commit(repo, merged, "merge")
    git(repo, "rev-parse", "--verify", "HEAD^2")        # really a merge: it has a second parent
    commit(repo, after, "after the merge")
    commit(repo, "main and side\n", "clean up")
    return repo


def test_line_written_in_a_merge_commit_and_removed_later_is_found_in_history(tmp_path):
    repo = make_merged_repo(tmp_path, merged=f"main and side {SECRET}\n", after="both\n")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1, out
    assert "commit " in out and "a.txt pattern #1" in out and SECRET not in out


def test_same_line_written_in_the_commit_after_the_merge_is_found_in_history(tmp_path):
    repo = make_merged_repo(tmp_path, merged="both\n", after=f"main and side {SECRET}\n")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1, out
    assert "commit " in out and "a.txt pattern #1" in out and SECRET not in out


def test_history_with_a_clean_merge_exits_0(tmp_path):
    repo = make_merged_repo(tmp_path, merged="both\n", after="main, side\n")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 0, out


@pytest.mark.parametrize("staged", [True, False])
def test_change_in_the_newest_stash_is_found(tmp_path, staged):
    repo = make_repo(tmp_path, {"a.txt": "start\n"})
    (repo / "a.txt").write_text(f"start {SECRET}\n", encoding="utf-8")
    if staged:
        git(repo, "add", "a.txt")
    git(repo, *WHO, "stash", "push", "-q")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1, out
    assert "a.txt pattern #1" in out and SECRET not in out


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


def commit_staged(repo, message):
    git(repo, "-c", "user.name=N", "-c", "user.email=n@users.noreply.github.com", "commit", "-q", "-m", message)


@pytest.mark.parametrize("text", ["plain text\n", ""])
def test_name_of_a_file_removed_later_is_found_in_history(tmp_path, text):
    name = f"notes {SECRET}.txt"
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", name: text})
    git(repo, "rm", "-q", name)
    commit_staged(repo, "drop")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1, out
    assert "commit " in out and "pattern #1" in out and SECRET not in out


def test_name_of_a_file_renamed_later_is_found_in_history(tmp_path):
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", f"{SECRET}.txt": "plain text\n"})
    git(repo, "mv", f"{SECRET}.txt", "notes.txt")
    commit_staged(repo, "better name")
    code, out = run(repo, patterns(tmp_path, f"^{SECRET}\n"))
    assert code == 1, out
    assert "commit " in out and "pattern #1" in out and SECRET not in out


def test_name_of_a_file_added_in_a_merge_commit_and_removed_later_is_found_in_history(tmp_path):
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n"})
    git(repo, "checkout", "-q", "-b", "side")
    (repo / "side.txt").write_text("side\n", encoding="utf-8")
    git(repo, "add", "side.txt")
    commit_staged(repo, "side")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "side")
    (repo / f"{SECRET}.txt").write_text("plain text\n", encoding="utf-8")
    git(repo, "add", f"{SECRET}.txt")
    commit_staged(repo, "merge")
    git(repo, "rev-parse", "--verify", "HEAD^2")        # really a merge: it has a second parent
    git(repo, "rm", "-q", f"{SECRET}.txt")
    commit_staged(repo, "drop")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1, out
    assert "commit " in out and "pattern #1" in out and SECRET not in out


def test_name_of_a_file_that_is_still_there_is_found(tmp_path):
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", f"notes {SECRET}.txt": "plain text\n"})
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 1 and "pattern #1" in out and SECRET not in out


@pytest.mark.parametrize("removed", [False, True], ids=["still there", "removed later"])
def test_a_hit_in_a_file_does_not_print_the_files_own_forbidden_name(tmp_path, removed):
    """The merge commit itself adds the file, and the word is in its name and in its text."""
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n"})
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "side\n", "side")
    git(repo, "checkout", "-q", "main")
    git(repo, *WHO, "merge", "-q", "--no-commit", "--no-ff", "side")
    (repo / f"{SECRET}.txt").write_text(f"a\nabout {SECRET}\n", encoding="utf-8")
    git(repo, "add", f"{SECRET}.txt")
    commit_staged(repo, "merge")
    if removed:
        git(repo, "rm", "-q", f"{SECRET}.txt")
        commit_staged(repo, "drop")
    code, out = run(repo, patterns(tmp_path, f"nomatchhere\nabout\n{SECRET}\n"))
    assert code == 1, out
    assert "pattern #2" in out and "pattern #3" in out and SECRET not in out
    assert ("<file name>:2 pattern #2" in out) == (not removed)


def test_names_that_begin_with_a_control_character_are_scanned(tmp_path):
    """The byte 0x01 also marks a commit in the text git is asked for. The names go straight into
    git's index, because not every disk takes them."""
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n"})
    blob = subprocess.run(["git", "rev-parse", "HEAD:keep.py"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()
    names = ["\x01a", f"\x01{SECRET}", f"b {SECRET}"]
    for name in names:
        git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
    commit_staged(repo, "add")
    git(repo, "rm", "-q", "--cached", *names)
    commit_staged(repo, "drop")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    sha = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo, check=True, capture_output=True,
                         text=True).stdout[:12]
    assert code == 1, out
    assert out.count(f"commit {sha} <file name> pattern #1") == 2 and SECRET not in out


@pytest.mark.parametrize("setting", ["log.diffMerges=off", "log.showRoot=false"])
def test_a_git_setting_does_not_hide_a_part_of_the_history(tmp_path, setting):
    """One word was only in the first commit, the other only in a merge commit."""
    repo = make_repo(tmp_path, {"a.txt": "start\n", "old.txt": "firstword\n", "firstname.txt": "x\n"})
    git(repo, "rm", "-q", "old.txt", "firstname.txt")
    commit_staged(repo, "drop")
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "side\n", "side")
    git(repo, "checkout", "-q", "main")
    commit(repo, "main\n", "main")
    git(repo, *WHO, "merge", "-q", "--no-commit", "-s", "ours", "side")
    commit(repo, "mergeword\n", "join")
    commit(repo, "both\n", "clean up")
    git(repo, "config", *setting.split("="))
    code, out = run(repo, patterns(tmp_path, "firstword\nfirstname\nmergeword\n"))
    assert code == 1, out
    assert all(f"pattern #{n}" in out for n in (1, 2, 3)), out


def test_harmless_names_of_removed_and_renamed_files_are_clean(tmp_path):
    repo = make_repo(tmp_path, {"keep.py": "x = 1\n", "gone.txt": "plain text\n", "old.txt": "more text\n"})
    git(repo, "rm", "-q", "gone.txt")
    git(repo, "mv", "old.txt", "new.txt")
    commit_staged(repo, "tidy up")
    code, out = run(repo, patterns(tmp_path, f"{SECRET}\n"))
    assert code == 0, out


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
