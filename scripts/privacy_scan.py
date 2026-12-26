"""Privacy scan: checks a git repository against a private list of forbidden regexes kept OUTSIDE
the repo, so nothing forbidden is published with it.

    python scripts/privacy_scan.py --repo . --forbidden PATH_TO_PATTERNS

The patterns file holds one regex per line; blank lines and lines starting with '#' are skipped.
Each pattern is applied exactly as written: case-sensitive unless it starts with (?i). Patterns
are numbered by their order among the pattern lines (the first is #1). The report names the place
and the pattern number only, never the text that matched, so the output itself leaks nothing: a
file whose own path matches a pattern is reported as <file name>.

What is scanned:
  - every tracked file at the tip, line by line, and every tracked file path (a UTF-16 file is
    decoded as UTF-16, and any file with NUL bytes is also scanned with the NULs removed);
  - every commit's author, committer and message, for commits reachable from any ref;
  - the added lines of every commit reachable from any ref (`git log --all -p -m`), so a string
    that was committed and later deleted is still found, reported as `commit <sha> <path>`. A
    merge commit is compared with each of its parents. `--all` includes refs/stash, so the newest
    stash is covered, but not the older ones. Every added line is scanned whatever the file is
    called (quoted, non-ASCII or spaced names); if a diff header cannot be parsed the lines are
    still scanned and the path is reported as <unknown path>;
  - the path of every file added by a commit reachable from any ref, so the name of a file that
    was later removed or renamed is still found, reported as `commit <sha> <file name>`.
Paths are printed ASCII-escaped. Git settings that would hide a part of the history are overridden.
What is NOT scanned: annotated tag messages, untracked or ignored files, and the removed lines
of a diff (they were added, and so scanned, by an earlier commit).

Exit codes: 0 clean, 1 at least one hit, 2 the scan could not run (patterns file missing,
unreadable, bad regex, or holding no patterns at all; not a git repository; or git could not
read the whole history).
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path


def load_patterns(path: Path) -> list[tuple[int, re.Pattern]]:
    out = []
    n = 0
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        n += 1
        try:
            out.append((n, re.compile(line.strip())))
        except re.error:
            raise ValueError(f"pattern #{n} is not a valid regex")
    return out


# set for every git call, so that a setting of this machine cannot leave out merge commits or the
# first commit, or put other text between the parts that are read here
_SETTINGS = ("core.quotepath=on", "log.showRoot=true", "log.diffMerges=separate",
             "log.showSignature=false")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    settings = [x for setting in _SETTINGS for x in ("-c", setting)]
    return subprocess.run(["git", "-C", str(repo), *settings, *args], capture_output=True)


def _decode(raw: bytes) -> list[str]:
    """The text(s) a pattern should be tried against. Tried as UTF-8, and when the bytes hold
    NULs (UTF-16, as PowerShell's > writes) also as UTF-16 or with the NULs stripped."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return [raw.decode("utf-16", errors="replace")]
    text = raw.decode("utf-8", errors="replace")
    if "\0" in text:
        return [text, text.replace("\0", "")]
    return [text]


def scan_files(repo: Path, patterns) -> list[str]:
    ls = _git(repo, "ls-files", "-z")
    if ls.returncode != 0:
        raise RuntimeError("not a git repository")
    hits: list[str] = []
    for name in ls.stdout.decode("utf-8", errors="replace").split("\0"):
        if not name:
            continue
        for n, rx in patterns:
            if rx.search(name):
                hits.append(f"{FILE_NAME}:0 pattern #{n}")
        path = repo / name
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:                  # its text would name the file
            raise RuntimeError("a tracked file cannot be read") from None
        label, seen = _label(name, patterns), set()
        for text in _decode(raw):
            for lineno, line in enumerate(text.splitlines(), 1):
                for n, rx in patterns:
                    if (lineno, n) not in seen and rx.search(line):
                        seen.add((lineno, n))
                        hits.append(f"{label}:{lineno} pattern #{n}")
    return hits


def scan_commits(repo: Path, patterns) -> list[str]:
    log = _git(repo, "log", "--all", "--format=%H%n%an <%ae>%n%cn <%ce>%n%B%x00")
    if log.returncode != 0:          # a repository without commits exits 0
        raise RuntimeError("git could not read the history")
    hits = []
    for record in log.stdout.decode("utf-8", errors="replace").split("\0"):
        record = record.strip("\n")
        if not record:
            continue
        sha, _, rest = record.partition("\n")
        for n, rx in patterns:
            if rx.search(rest):
                hits.append(f"commit {sha[:12]} pattern #{n}")
    return hits


def scan_history(repo: Path, patterns) -> list[str]:
    """The added lines of every commit reachable from any ref."""
    # -m: without it git prints no diff at all for a merge commit, and a stash is one too
    log = _git(repo, "log", "--all", "--no-color", "--no-ext-diff", "--no-renames", "--text",
               "-p", "-m", "-U0", "--format=%x01%H")
    if log.returncode != 0:          # a repository without commits exits 0
        raise RuntimeError("git could not read the history")
    return _scan_diff(log.stdout, patterns)


def scan_history_names(repo: Path, patterns) -> list[str]:
    """The paths of the files added by every commit reachable from any ref (-c: a merge commit
    counts only the files that none of its parents has)."""
    log = _git(repo, "log", "--all", "-c", "--no-renames", "--diff-filter=A", "--raw", "-z",
               "--format=%x01%H")
    if log.returncode != 0:          # a repository without commits exits 0
        raise RuntimeError("git could not read the history")
    hits = []
    sha = ""
    items = iter(log.stdout.decode("utf-8", errors="replace").split("\0"))
    for item in items:
        item = item.removeprefix("\n")      # git puts a newline before a commit's first file
        if item.startswith("\x01"):
            sha = item[1:13]
        elif item.startswith(":"):          # modes and hashes; the next item is the path, whatever it holds
            name = next(items, "")
            for n, rx in patterns:
                if rx.search(name):
                    hits.append(f"commit {sha} {FILE_NAME} pattern #{n}")
        elif item:
            raise RuntimeError("git's list of the files in the history could not be understood")
    return hits


_SIMPLE_ESCAPES = {ord("a"): 7, ord("b"): 8, ord("f"): 12, ord("n"): 10, ord("r"): 13,
                   ord("t"): 9, ord("v"): 11, ord("\\"): 92, ord('"'): 34}


def _unquote(body: bytes) -> bytes | None:
    """Undo git's C-style quoting (octal bytes and the usual one-letter escapes); None if the
    text is not valid quoted text."""
    out = bytearray()
    i = 0
    while i < len(body):
        c = body[i]
        if c == 34:                       # a bare double quote inside the quotes
            return None
        if c != 92:
            out.append(c)
            i += 1
        elif i + 1 < len(body) and body[i + 1] in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[body[i + 1]])
            i += 2
        elif re.fullmatch(rb"[0-3][0-7]{2}", body[i + 1:i + 4]):
            out.append(int(body[i + 1:i + 4], 8))
            i += 4
        else:
            return None
    return bytes(out)


def _header_path(field: bytes) -> str | None:
    """The file path in the text after '+++ ' in a diff header, or None when it cannot be worked
    out (deleted file, or a header this parser does not understand)."""
    field = field.rstrip(b"\r\t")      # git appends a tab after names that contain spaces
    if field.startswith(b'"'):
        if len(field) < 2 or not field.endswith(b'"'):
            return None
        raw = _unquote(field[1:-1])
        if raw is None:
            return None
    else:
        raw = field
    if not raw.startswith(b"b/") or len(raw) == 2:
        return None
    return raw[2:].decode("utf-8", errors="replace")


UNKNOWN_PATH = "<unknown path>"
FILE_NAME = "<file name>"


def _show(text: str) -> str:
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _label(path: str, patterns) -> str:
    """The path as the report may print it: not at all when a pattern matches it."""
    return FILE_NAME if any(rx.search(path) for _n, rx in patterns) else _show(path)


def _scan_diff(diff: bytes, patterns) -> list[str]:
    """Scan the added lines of `git log -p` output (commits marked by a \\x01 line). Every added
    line is scanned; when the file's path cannot be worked out it is reported as <unknown path>."""
    hits: list[str] = []
    seen: set[tuple[str, str, int]] = set()
    sha = ""
    path = UNKNOWN_PATH
    in_header = False
    for raw in diff.split(b"\n"):
        if raw.startswith(b"\x01"):
            sha = raw[1:].decode("ascii", errors="replace")[:12]
            path, in_header = UNKNOWN_PATH, False
        elif raw.startswith(b"diff --git "):
            in_header, path = True, UNKNOWN_PATH
        elif in_header and raw.startswith(b"+++ "):
            path = _header_path(raw[4:]) or UNKNOWN_PATH
        elif raw.startswith(b"@@"):
            in_header = False
        elif not in_header and raw.startswith(b"+"):
            for text in _decode(raw[1:]):
                for n, rx in patterns:
                    if (sha, path, n) not in seen and rx.search(text):
                        seen.add((sha, path, n))
                        hits.append(f"commit {sha} {_label(path, patterns)} pattern #{n}")
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".", help="repository to scan")
    ap.add_argument("--forbidden", required=True, help="file of forbidden regexes, one per line")
    args = ap.parse_args(argv)

    try:
        patterns = load_patterns(Path(args.forbidden))
    except OSError as e:
        print(f"privacy scan: cannot read the patterns file ({type(e).__name__})")
        return 2
    except ValueError as e:
        print(f"privacy scan: {e}")
        return 2
    if not patterns:
        print("privacy scan: the patterns file holds no patterns, so nothing was checked")
        return 2
    repo = Path(args.repo)
    try:
        hits = (scan_files(repo, patterns) + scan_commits(repo, patterns)
                + scan_history(repo, patterns) + scan_history_names(repo, patterns))
    except RuntimeError as e:
        print(f"privacy scan: {e}")
        return 2
    for h in hits:
        print(h)
    if hits:
        print(f"privacy scan: {len(hits)} hit(s)")
        return 1
    print(f"privacy scan: clean ({len(patterns)} patterns)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
