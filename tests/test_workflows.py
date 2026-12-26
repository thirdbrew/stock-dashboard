"""Workflow files and the commit-and-push script (no network, no real remote)."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from core.forecast.log import LOG_COLUMNS, append_csv_rows, month_file

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows"
SCRIPT = ROOT / "scripts" / "commit_push.sh"
NAMES = ("test.yml", "nightly.yml", "weekly.yml")
# Resolve bash through PATH: a bare "bash" would find the WSL launcher in System32 first on Windows.
BASH = shutil.which("bash") or "bash"
ALLOWED_USES = {
    "actions/checkout": "v4",
    "actions/setup-python": "v5",
    "actions/cache/restore": "v4",
    "actions/cache/save": "v4",
    "actions/configure-pages": "v5",
    "actions/upload-pages-artifact": "v3",
    "actions/deploy-pages": "v4",
}


INSTALL = 'pip install -e ".[dev]" -c constraints.txt'


def load(name):
    return yaml.safe_load((WF / name).read_text(encoding="utf-8"))


def text(name):
    return (WF / name).read_text(encoding="utf-8")


def steps(name, job):
    return load(name)["jobs"][job]["steps"]


def all_steps():
    for name in NAMES:
        for job, body in load(name)["jobs"].items():
            for s in body.get("steps", []):
                yield name, job, s


def index_of(step_list, pred):
    for i, s in enumerate(step_list):
        if pred(s):
            return i
    raise AssertionError("step not found")


def test_files_exist():
    for name in NAMES:
        assert (WF / name).is_file()


SECRET = "${{ secrets.STOCKDASH_BLOCKED }}"


def assert_secret_only_in_step(job, is_the_step):
    """The blocked-list secret is in the env of the one step that needs it, not of the job."""
    assert "STOCKDASH_BLOCKED" not in (job.get("env") or {})
    holders = [s for s in job["steps"] if "STOCKDASH_BLOCKED" in (s.get("env") or {})]
    assert len(holders) == 1 and is_the_step(holders[0])
    assert holders[0]["env"]["STOCKDASH_BLOCKED"] == SECRET


def test_nightly_schedule_timezone_and_secret():
    wf = load("nightly.yml")
    sched = wf[True]["schedule"]
    assert sched == [{"cron": "15 3 * * 2-6"}]           # plain UTC: 22:15 or 23:15 New York
    assert "workflow_dispatch" in wf[True]
    assert_secret_only_in_step(wf["jobs"]["build"], lambda s: s.get("id") == "build")
    body = text("nightly.yml")
    assert "timezone" not in body and "# - cron" not in body
    assert "22:15" in body and "23:15" in body and "New York" in body


def test_weekly_schedule_timezone_and_secret():
    wf = load("weekly.yml")
    assert wf[True]["schedule"] == [{"cron": "0 15 * * 6"}]   # plain UTC: 10:00 or 11:00 New York
    assert "workflow_dispatch" in wf[True]
    job = next(iter(wf["jobs"].values()))
    assert_secret_only_in_step(job, lambda s: s.get("run", "").strip().startswith("python weekly.py"))
    body = text("weekly.yml")
    assert "timezone" not in body and "# - cron" not in body
    assert "10:00" in body and "11:00" in body and "New York" in body
    assert job["timeout-minutes"] == 180


def test_test_workflow_triggers():
    on = load("test.yml")[True]
    assert set(on) == {"push", "pull_request", "workflow_dispatch"}
    runs = [s.get("run") for s in steps("test.yml", "test")]
    assert "pytest -q" in runs
    assert INSTALL in runs


def test_tests_before_build_and_commit_before_deploy():
    st = steps("nightly.yml", "build")
    run = lambda s: s.get("run", "")  # noqa: E731
    i_restore = index_of(st, lambda s: s.get("uses") == "actions/cache/restore@v4")
    i_test = index_of(st, lambda s: run(s).strip() == "pytest -q")
    i_build = index_of(st, lambda s: s.get("id") == "build")
    i_save = index_of(st, lambda s: s.get("uses") == "actions/cache/save@v4")
    i_commit = index_of(st, lambda s: "commit_push.sh" in run(s))
    i_conf = index_of(st, lambda s: s.get("uses") == "actions/configure-pages@v5")
    i_up = index_of(st, lambda s: s.get("uses") == "actions/upload-pages-artifact@v3")
    i_fail = len(st) - 1
    assert i_restore < i_test < i_build < i_commit < i_conf < i_up < i_fail
    assert i_build < i_save
    b = st[i_build]
    assert b["continue-on-error"] is True
    assert "python build.py --mode public --out out --cache cache" in b["run"]
    assert st[i_commit]["if"] == "always() && github.ref == 'refs/heads/main'"
    assert st[i_save]["if"] == "always()"
    assert st[i_commit]["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert 'commit_push.sh "forecasts $(TZ=America/New_York date +%F)" forecasts' in st[i_commit]["run"]
    for i in (i_conf, i_up):
        assert "steps.build.outcome == 'success'" in st[i]["if"]
    assert st[i_up]["with"]["path"] == "out"
    last = st[i_fail]
    assert "steps.build.outcome" in last["if"] and "!=" in last["if"]
    assert "exit 1" in last["run"]
    # the deploy job waits for the build job and deploys the artifact
    dep = load("nightly.yml")["jobs"]["deploy"]
    assert dep["needs"] == "build"
    assert any(s.get("uses") == "actions/deploy-pages@v4" for s in dep["steps"])
    assert "success" in dep["if"]


def test_nightly_cache_keys():
    st = steps("nightly.yml", "build")
    restore = next(s for s in st if s.get("uses") == "actions/cache/restore@v4")
    save = next(s for s in st if s.get("uses") == "actions/cache/save@v4")
    for s in (restore, save):
        assert s["with"]["path"] == "cache"
        assert s["with"]["key"] == "cache-${{ github.run_id }}"
    assert restore["with"]["restore-keys"].strip() == "cache-"


def test_weekly_steps_order_and_paths():
    job = next(iter(load("weekly.yml")["jobs"].values()))
    st = job["steps"]
    run = lambda s: s.get("run", "")  # noqa: E731
    i_r = index_of(st, lambda s: s.get("uses") == "actions/cache/restore@v4")
    i_w = index_of(st, lambda s: run(s).strip() == "python weekly.py --cache cache")
    i_s = index_of(st, lambda s: s.get("uses") == "actions/cache/save@v4")
    i_c = index_of(st, lambda s: "commit_push.sh" in run(s))
    assert i_r < i_w < i_s < i_c
    assert 'commit_push.sh "universe $(date -u +%F)" config/universe.csv' in st[i_c]["run"]
    assert st[i_c]["if"] == "github.ref == 'refs/heads/main'"
    assert st[i_c]["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_checkout_never_persists_credentials():
    seen = 0
    for name, job, s in all_steps():
        if str(s.get("uses", "")).startswith("actions/checkout@"):
            seen += 1
            assert s["with"]["persist-credentials"] is False, (name, job)
    assert seen >= 3


def test_every_action_is_allowed_at_its_major_version():
    seen = set()
    for name, job, s in all_steps():
        if "uses" in s:
            action, _, ver = s["uses"].partition("@")
            assert ALLOWED_USES.get(action) == ver, (name, s["uses"])
            seen.add(action)
    assert seen == set(ALLOWED_USES)


def test_permissions():
    assert load("test.yml")["permissions"] == {"contents": "read"}
    assert load("weekly.yml")["permissions"] == {"contents": "write"}
    nightly = load("nightly.yml")
    # the Pages setup step in the build job uses only the workflow token; the id-token permission
    # belongs to the deploy job alone
    assert nightly["permissions"] == {"contents": "write", "pages": "write"}
    assert "permissions" not in nightly["jobs"]["build"]           # the build job inherits those


def test_only_the_deploy_job_holds_the_id_token_permission_and_the_environment():
    nightly = load("nightly.yml")
    deploy = nightly["jobs"]["deploy"]
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    assert "id-token" not in str(load("nightly.yml")["permissions"])
    assert deploy["environment"] == {"name": "github-pages",
                                     "url": "${{ steps.deployment.outputs.page_url }}"}
    assert deploy["needs"] == "build" and deploy["runs-on"] == "ubuntu-latest"
    assert [s.get("uses") for s in deploy["steps"]] == ["actions/deploy-pages@v4"]
    assert "pages" not in str(load("weekly.yml")["permissions"])
    assert "pages" not in str(load("test.yml")["permissions"])


def test_scheduled_workflows_share_concurrency_group():
    for name in ("nightly.yml", "weekly.yml"):
        assert load(name)["concurrency"] == {
            "group": "stockdash-cache", "cancel-in-progress": False}


def test_commit_paths_narrow():
    nightly, weekly = text("nightly.yml"), text("weekly.yml")
    assert re.search(r'commit_push\.sh "forecasts [^"]*" forecasts\s*$', nightly, re.M)
    assert re.search(r'commit_push\.sh "universe [^"]*" config/universe\.csv\s*$', weekly, re.M)


@pytest.mark.parametrize("name", NAMES)
def test_no_forbidden_text(name):
    body = text(name)
    assert not re.search(r"(?i)\borders?\b", body)
    for bad in ("add -A", "add .", "--force", "set -x"):
        assert bad not in body
    # the only secret a workflow reads is the blocklist; the push token is the built-in one
    assert set(re.findall(r"secrets\.(\w+)", body)) <= {"STOCKDASH_BLOCKED"}
    assert not re.search(r"(?i)x-access-token|ghp_|github_pat_", body)


def test_script_text_rules():
    body = SCRIPT.read_text(encoding="utf-8")
    assert "\r" not in body
    assert "set -euo pipefail" in body
    for bad in ("add -A", "add .", "--force", "set -x"):
        assert bad not in body
    assert "github-actions[bot]" in body
    assert "41898214+github-actions[bot]@users.noreply.github.com" in body
    assert "x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}" in body


def test_gitattributes_rules_in_order():
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    rules = [ln for ln in lines if ln.strip() and not ln.startswith("#")]
    assert rules[0] == "* text=auto eol=lf"
    assert rules[1] == "forecasts/** -text"


# ---- behaviour of commit_push.sh against a local bare remote -------------------------------

def _runs(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _can_run():
    return _runs([BASH, "-c", "echo ok"]) and _runs(["git", "--version"])


def test_script_syntax():
    if not _runs([BASH, "-c", "echo ok"]):
        pytest.skip("bash cannot run here")
    r = subprocess.run([BASH, "-n", "scripts/commit_push.sh"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def git(cwd, *args, check=True):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)
    if check:
        assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def repos(tmp_path):
    if not _can_run():
        pytest.skip("bash or git cannot run here")
    bare = tmp_path / "remote.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-b", "main")
    work = tmp_path / "work"
    git(tmp_path, "clone", bare.as_posix(), "work")
    git(work, "checkout", "-b", "main")
    (work / "forecasts").mkdir()
    (work / "forecasts" / "a.csv").write_text("x\n", encoding="utf-8", newline="\n")
    git(work, "add", "--", "forecasts")
    git(work, "commit", "-m", "seed")
    git(work, "push", "origin", "HEAD:main")
    return bare, work, tmp_path


def run_script(work, bare, *args):
    env = {**os.environ, "STOCKDASH_PUSH_URL": bare.as_posix()}
    env.pop("GH_TOKEN", None)
    return subprocess.run([BASH, "scripts/commit_push.sh", *args], cwd=work, env=env,
                          capture_output=True, text=True, timeout=60)


@pytest.fixture
def script_in_work(repos):
    bare, work, tmp = repos
    (work / "scripts").mkdir(exist_ok=True)
    (work / "scripts" / "commit_push.sh").write_bytes(SCRIPT.read_bytes())
    return bare, work, tmp


def test_script_checks_its_variables_before_it_commits(script_in_work):
    bare, work, _ = script_in_work
    before = git(work, "rev-parse", "HEAD")
    (work / "forecasts" / "a.csv").write_text("x" + chr(10) + "z" + chr(10), encoding="utf-8", newline="")
    for have in ({}, {"GH_TOKEN": "t"}, {"GITHUB_REPOSITORY": "o/r"}):
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITHUB_REPOSITORY", "STOCKDASH_PUSH_URL")}
        env.update(have)
        r = subprocess.run([BASH, "scripts/commit_push.sh", "msg", "forecasts"], cwd=work, env=env,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode != 0, have
        assert "GH_TOKEN" in r.stderr and "GITHUB_REPOSITORY" in r.stderr
        assert r.stderr.count(chr(10)) == 1 and r.stderr.isascii()
        assert git(work, "rev-parse", "HEAD") == before          # no orphan local commit
        assert git(work, "diff", "--cached", "--name-only") == ""


def test_script_nothing_to_commit(script_in_work):
    bare, work, _ = script_in_work
    before = git(bare, "rev-parse", "main")
    r = run_script(work, bare, "msg", "forecasts", "not_there_yet")
    assert r.returncode == 0, r.stderr
    assert "nothing to commit" in r.stdout
    assert git(bare, "rev-parse", "main") == before


def test_script_commits_only_given_path(script_in_work):
    bare, work, _ = script_in_work
    before = git(bare, "rev-parse", "main")
    (work / "forecasts" / "a.csv").write_text("x\ny\n", encoding="utf-8", newline="\n")
    (work / "stray.txt").write_text("unrelated\n", encoding="utf-8")
    r = run_script(work, bare, "forecasts 2026-12-07", "forecasts")
    assert r.returncode == 0, r.stderr
    assert git(bare, "rev-list", "--count", f"{before}..main") == "1"
    assert git(bare, "show", "-s", "--format=%an|%ae|%s", "main") == (
        "github-actions[bot]|41898214+github-actions[bot]@users.noreply.github.com"
        "|forecasts 2026-12-07")
    assert git(bare, "show", "--name-only", "--format=", "main").splitlines() == [
        "forecasts/a.csv"]
    assert "?? stray.txt" in git(work, "status", "--short")


def test_script_rebases_once_when_remote_moved(script_in_work):
    bare, work, tmp = script_in_work
    other = tmp / "other"
    git(tmp, "clone", bare.as_posix(), "other")
    (other / "other.txt").write_text("o\n", encoding="utf-8")
    git(other, "add", "--", "other.txt")
    git(other, "commit", "-m", "other work")
    git(other, "push", "origin", "HEAD:main")
    (work / "forecasts" / "b.csv").write_text("b\n", encoding="utf-8", newline="\n")
    r = run_script(work, bare, "forecasts later", "forecasts")
    assert r.returncode == 0, r.stdout + r.stderr
    subjects = git(bare, "log", "--format=%s", "main").splitlines()
    assert subjects[:2] == ["forecasts later", "other work"]


def test_script_output_never_shows_url(script_in_work):
    bare, work, _ = script_in_work
    (work / "forecasts" / "c.csv").write_text("c\n", encoding="utf-8", newline="\n")
    r = run_script(work, bare, "forecasts out", "forecasts")
    assert r.returncode == 0, r.stderr
    for chunk in (r.stdout, r.stderr):
        assert bare.as_posix() not in chunk
        assert "x-access-token" not in chunk


# ---- the test step on the nights after the first ------------------------------------------

@pytest.fixture
def checkout(tmp_path):
    """A copy of this repository without a forecast log, as the first nightly run checks it out."""
    repo = tmp_path / "checkout"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(
        ".git", ".venv", "venv", "cache", "out", "out.*", "__pycache__", "*.egg-info", "forecasts"))
    return repo


def run_tests(repo, *args):
    """(exit code, end of the output) of the job's test step in `repo`, limited to `args`."""
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
                       cwd=repo, capture_output=True, text=True, timeout=300)
    return r.returncode, r.stdout[-600:]


@pytest.mark.parametrize("logged", [False, True], ids=["first_night", "second_night"])
def test_nightly_tests_pass_before_and_after_the_first_logged_night(checkout, logged):
    # the job commits forecasts/ after its test step, so every later checkout holds a log
    if logged:
        row = dict.fromkeys(LOG_COLUMNS, "0.010000")
        row.update(date="2026-12-07", ticker="AAA", horizon=5, fallback=0, model_version="har-1")
        append_csv_rows(month_file(checkout, "log", "2026-12"), LOG_COLUMNS, [row])
    code, output = run_tests(checkout, "tests/test_build.py", "-k", "fixture_site")
    assert code == 0, output


@pytest.mark.parametrize("address", [False, True], ids=["status_only", "status_and_address"])
def test_nightly_tests_pass_once_the_readme_names_the_page(checkout, address):
    # HANDOFF item 30: after the first deployment the README gets a new "Status" paragraph and
    # the page address (a made-up one here)
    readme = checkout / "README.md"
    body = readme.read_text(encoding="utf-8")
    body = re.sub(r"^\*\*Status.*?\n\n", "**Status.** The page is online.\n\n", body, flags=re.M | re.S)
    if address:
        body = body.replace("The page address is added here after the first deployment.",
                            "The page: https://pages.example/stock-dashboard/")
    readme.write_text(body, encoding="utf-8", newline="\n")
    code, output = run_tests(checkout, "tests/test_docs.py")
    assert code == 0, output


PAGE = "The page: https://pages.example/stock-dashboard/"    # a made-up address
LIVE_EDITS = {                                               # file, what the owner rewords, new text
    "address_in_status": ("README.md", r"^\*\*Status.*?\n\n", f"**Status.** {PAGE}\n\n"),
    "address_for_the_sentence": ("README.md", r"^The page address is added here[^\n]*", PAGE),
    "address_on_its_own_line": ("README.md", r"\Z", f"\n{PAGE}\n"),
    "actions_switched_on": ("docs/HANDOFF.md", r"^6\. .*?(?=^7\. )",
                            "6. GitHub Actions is switched on, and the schedules of item 8 run.\n"),
}


@pytest.mark.parametrize("edit", LIVE_EDITS)
def test_nightly_tests_pass_after_any_one_edit_that_says_the_site_is_live(checkout, edit):
    # each edit alone, with the other sentences left as they are; one the owner has already made
    # changes nothing here, so this test cannot stop the job either
    name, old, new = LIVE_EDITS[edit]
    path = checkout / name
    body = re.sub(old, new, path.read_text(encoding="utf-8"), flags=re.M | re.S)
    path.write_text(body, encoding="utf-8", newline="\n")
    code, output = run_tests(checkout, "tests/test_docs.py")
    assert code == 0, output


# ---- pinned dependencies ------------------------------------------------------------------

PINNED = {"pandas", "numpy", "scipy", "fastapi", "starlette", "httpx", "uvicorn", "jinja2",
          "pytest", "requests", "pyyaml", "lxml"}


def test_constraints_file_pins_the_listed_packages_exactly():
    body = (ROOT / "constraints.txt").read_text(encoding="utf-8")
    assert "\r" not in body
    lines = [ln for ln in body.splitlines() if ln.strip() and not ln.startswith("#")]
    pins = {}
    for ln in lines:
        m = re.fullmatch(r"([A-Za-z0-9_.-]+)==(\d+(?:\.\d+)*)", ln)
        assert m, ln
        pins[m.group(1).lower()] = m.group(2)
    assert set(pins) == PINNED and len(pins) == len(lines)
    assert not any(ln.lower().startswith("yfinance") for ln in lines)   # the price source stays free


def test_no_test_reaches_inside_the_unpinned_price_library():
    """The nightly job installs the newest yfinance and runs the tests before it logs the
    forecasts. A test that imports from the inside of the library goes red when a release renames
    something there, and that night has no rows."""
    for path in sorted((ROOT / "tests").glob("*.py")):
        body = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(?:from|import) yfinance\.", body, re.M), path.name


def test_every_workflow_installs_with_the_constraints_file():
    seen = 0
    for name, job, s in all_steps():
        run = s.get("run", "")
        if "pip install" in run:
            seen += 1
            assert run.strip() == INSTALL, (name, job)
    assert seen == 3


def test_only_modules_that_the_package_needs_are_runtime_dependencies():
    import tomllib
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    runtime = " ".join(meta["dependencies"]).lower()
    dev = " ".join(meta["optional-dependencies"]["dev"]).lower()
    assert "yfinance>=" in runtime                          # the lower bound stays
    for name in ("httpx", "pyyaml"):                        # only the tests import them
        assert name not in runtime and name in dev


def test_gitignore_covers_build_leftovers():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for want in ("cache/", "out/", "__pycache__/", ".pytest_cache/", "*.egg-info/", "out.staging/",
                 "out.old/", "*.tmp"):
        assert want in lines, want
