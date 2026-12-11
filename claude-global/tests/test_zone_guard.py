"""Offline tests for platform-zone-guard.py: resolver, parser and command checks.
Fake values only; git tests use throw-away local repos."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "platform-zone-guard.py"
spec = importlib.util.spec_from_file_location("platform_zone_guard", HOOK)
zg = importlib.util.module_from_spec(spec)
sys.modules["platform_zone_guard"] = zg
spec.loader.exec_module(zg)

PILOT = """\
version: 1
default: pr-owner-approval
zones:
  - name: daily-stats
    paths: ["stats/**"]
    mode: auto-merge-pr
    requires: [only-these-paths]
    branch: claude/job-search-tracker-csv-*
  - name: notes
    paths: ["interview-prep/*.md"]
    mode: direct-push
  - name: scheduled
    paths:
      - "reports/*.jsonl"
    mode: auto-merge-pr
    actors: [scheduled-task:fake-job]
never:
  - "cv/master-data.md"
  - "cv/current-contract-terms.md"
  - "source-archive/**"
  - ".claude/**"
  - ".github/**"
  - "**/*.env*"
"""
STATS_BRANCH = "claude/job-search-tracker-csv-2026-12-11"


def cfg(text=PILOT):
    c, err = zg.load_config(text)
    assert err is None, err
    return c


def mode(paths, branch=STATS_BRANCH, actor=None, text=PILOT):
    return zg.resolve(cfg(text), paths, branch=branch, actor=actor).mode


# ------------------------------------------------------------ resolver

def test_stats_only_auto_merge():
    assert mode(["stats/job-search-tracker.csv", "stats/daily-queue/a.md"]) == "auto-merge-pr"


def test_mixed_zone_and_outside_falls_back_to_strictest():
    assert mode(["stats/x.csv", "README.md"]) == "pr-owner-approval"


def test_requires_only_these_paths_blocks_mixed_zones():
    # stats is auto-merge-pr + only-these-paths; notes is direct-push. Mixed -> default.
    assert mode(["stats/x.csv", "interview-prep/a.md"]) == "pr-owner-approval"


def test_mixed_modes_without_requires_take_the_stricter():
    text = PILOT.replace("    requires: [only-these-paths]\n", "")
    assert mode(["stats/x.csv", "interview-prep/a.md"], text=text) == "auto-merge-pr"


def test_direct_push_zone():
    assert mode(["interview-prep/sql.md"], branch="main") == "direct-push"
    assert mode(["interview-prep/sub/sql.md"], branch="main") == "pr-owner-approval"  # * stays in one folder


@pytest.mark.parametrize("path", [
    "cv/master-data.md", "CV/Master-Data.md", "source-archive/contract.pdf",
    ".claude/settings.json", ".github/workflows/ci.yml", "stats/.env", "stats/a/prod.env.local",
])
def test_never_beats_zone(path):
    text = PILOT.replace('paths: ["stats/**"]', 'paths: ["stats/**", "cv/**", "source-archive/**", ".claude/**", ".github/**"]')
    assert mode([path], text=text) == "pr-owner-approval"


def test_never_path_taints_a_whole_change():
    assert mode(["stats/x.csv", "cv/master-data.md"]) == "pr-owner-approval"


def test_zone_file_is_implicitly_never():
    text = PILOT.replace('paths: ["stats/**"]', 'paths: ["**"]')
    assert mode([".claude/merge-zones.yml"], text=text) == "pr-owner-approval"
    assert mode([".claude/settings.json"], text=text) == "pr-owner-approval"
    assert mode([".claude/hooks/platform-zone-guard.py"], text=text) == "pr-owner-approval"


def test_rename_counts_both_paths():
    # touched = old + new; the old path is outside the zone
    assert mode(["stats/x.csv", "cv/master-data.md"]) == "pr-owner-approval"
    assert mode(["README.md", "stats/x.csv"]) == "pr-owner-approval"


def test_delete_counts():
    assert mode(["cv/current-contract-terms.md"]) == "pr-owner-approval"


def test_missing_file_is_default():
    c, err = zg.load_config(None)
    assert err and "no .claude/merge-zones.yml" in err
    assert zg.resolve(c, ["stats/x.csv"], branch=STATS_BRANCH).mode == "pr-owner-approval"


@pytest.mark.parametrize("bad", [
    "",                                                         # empty
    "version: 2\nzones: []\n",                                  # wrong version
    "version: 1\ndefault: direct-push\n",                       # loosened default
    "version: 1\nzones:\n  - name: a\n    paths: [x]\n    mode: yolo\n",    # unknown mode
    "version: 1\nzones:\n  - name: a\n    paths: [x]\n    mode: direct-push\n    extra: 1\n",  # unknown key
    "version: 1\nzones:\n  - name: a\n    paths: [x]\n    mode: direct-push\n    requires: [nope]\n",
    "version: 1\nzones:\n  - name: a\n    paths: [x]\n    mode: direct-push\n  - name: a\n    paths: [y]\n    mode: direct-push\n",
    "version: 1\nzones:\n  - name: a\n    paths: [\"[abc\"]\n    mode: direct-push\n",   # bad glob
    "version: 1\nzones:\n  - name: a\n    paths: [\"/abs\"]\n    mode: direct-push\n",
    "version: 1\nzones:\n  - name: a\n    paths: [\"../up\"]\n    mode: direct-push\n",
    "version: 1\nzones:\n  - name: a\n    paths: [\"a/{b,c}\"]\n    mode: direct-push\n",
    "version: 1\nzones:\n  - name: a\n    paths: [\"***\"]\n    mode: direct-push\n",
    "version: 1\nnever:\n  - \"[\"\n",                            # bad glob in never
    "version: 1\nzones:\n\t- name: a\n",                        # tab
    "version: 1\nzones: &x []\n",                               # anchor
    "version: 1\nversion: 1\n",                                 # duplicate key
    "version: 1\nzones:\n  - name: a\n    paths: x\n    mode: direct-push\n",    # scalar where list needed
    "version: 1\nzones:\n  - name: a\n    paths: []\n    mode: direct-push\n",   # empty paths
])
def test_invalid_file_fails_closed(bad):
    c, err = zg.load_config(bad)
    assert err and err.startswith("invalid")
    assert zg.resolve(c, ["stats/x.csv", "interview-prep/a.md"], branch=STATS_BRANCH).mode == "pr-owner-approval"


def test_bad_glob_in_one_zone_invalidates_the_file():
    text = PILOT + "  - name: oops\n    paths: [\"[\"]\n    mode: direct-push\n"
    # appended under never, so it is an invalid list item for never -> whole file invalid
    c, err = zg.load_config(text)
    assert err
    assert zg.resolve(c, ["stats/x.csv"], branch=STATS_BRANCH).mode == "pr-owner-approval"


def test_branch_mismatch():
    assert mode(["stats/x.csv"], branch="claude/other") == "pr-owner-approval"
    assert mode(["stats/x.csv"], branch=None) == "pr-owner-approval"
    assert mode(["stats/x.csv"], branch="main") == "pr-owner-approval"


def test_actor_match_and_mismatch():
    assert mode(["reports/a.jsonl"], actor="scheduled-task:fake-job") == "auto-merge-pr"
    assert mode(["reports/a.jsonl"], actor="scheduled-task:other") == "pr-owner-approval"
    assert mode(["reports/a.jsonl"], actor=None) == "pr-owner-approval"


def test_empty_and_invalid_changed_paths():
    assert zg.resolve(cfg(), []).mode == "pr-owner-approval"
    for p in ["/etc/x", "stats/../cv/master-data.md", "stats\\x.csv", "stats/\nx", "stats//x"]:
        assert mode([p]) == "pr-owner-approval", p


def test_folder_pattern_covers_files_and_dirs():
    text = "version: 1\nzones:\n  - name: n\n    paths: [notes, \"docs/\"]\n    mode: direct-push\n"
    assert mode(["notes/a/b.md", "docs/x.md"], text=text) == "direct-push"
    assert mode(["notesX/a.md"], text=text) == "pr-owner-approval"


def test_glob_semantics():
    g = zg.compile_glob("**/*.env*")
    assert g.match(".env") and g.match("a/b/.env.local") and not g.match("a/envx")
    g = zg.compile_glob("a/**/b.md")
    assert g.match("a/b.md") and g.match("a/x/y/b.md") and not g.match("a/b.mdx")
    g = zg.compile_glob("f[0-9].txt")
    assert g.match("f1.txt") and not g.match("fa.txt")
    assert zg.compile_glob("f[!0-9].txt").match("fa.txt")


def test_never_is_case_insensitive_zones_are_not():
    assert mode(["Stats/x.csv"]) == "pr-owner-approval"
    assert mode(["CV/MASTER-DATA.md"]) == "pr-owner-approval"


def test_flow_and_block_lists_and_comments():
    text = ("# header\nversion: 1  # one\nzones:\n- name: a\n  paths: ['x/**', \"y\"]  # two\n  mode: direct-push\n"
            "never: [\"x/secret\"]\n")
    c = cfg(text)
    assert zg.resolve(c, ["x/a", "y"], branch="main").mode == "direct-push"
    assert zg.resolve(c, ["x/secret"], branch="main").mode == "pr-owner-approval"


def test_permission_rules_are_as_narrow_as_the_zones():
    assert zg.permission_rules(cfg()) == ["Bash(gh pr merge * --squash)", "Bash(git push origin main)"]
    only_pr = PILOT.replace("mode: direct-push", "mode: pr-owner-approval")
    assert zg.permission_rules(cfg(only_pr)) == ["Bash(gh pr merge * --squash)"]
    none = "version: 1\nzones:\n  - name: a\n    paths: [x]\n    mode: pr-owner-approval\n"
    assert zg.permission_rules(cfg(none)) == []


# ------------------------------------------------------------ command checks

class FakeEnv:
    def __init__(self, zone=PILOT, current="main", touched=("interview-prep/a.md",), pr=None, checks=True, fail=None):
        self.zone, self.current, self.touched, self.checks, self.fail = zone, current, set(touched), checks, fail
        self.pr = pr if pr is not None else {
            "state": "OPEN", "isDraft": False, "isCrossRepository": False, "baseRefName": "main",
            "headRefName": STATS_BRANCH, "touched": {"stats/job-search-tracker.csv"}}

    def _maybe(self, what):
        if self.fail == what:
            raise zg.EnvError(what)

    def default_branch(self, cwd):
        return "main"

    def current_branch(self, cwd):
        return self.current

    def zone_text(self, cwd, base):
        self._maybe("zone")
        return self.zone

    def push_touched(self, cwd, src, base):
        self._maybe("touched")
        return self.touched

    def pr_info(self, cwd, n):
        self._maybe("pr")
        return self.pr

    def pr_checks_ok(self, cwd, n):
        return self.checks


def run(cmd, env=None, actor=None):
    return zg.check_command(cmd, ".", env or FakeEnv(), actor)


def kind(res):
    return res[0] if res else None


def test_unrelated_commands_untouched():
    for c in ["ls", "git status", "git commit -m 'docs: explain git push zones'", "git push origin claude/foo",
              "gh pr create --fill", "gh pr view 3"]:
        assert run(c, FakeEnv(current="claude/foo")) is None, c


def test_push_main_allowed_in_direct_push_zone():
    assert kind(run("git push origin main")) == "allow"
    assert kind(run("git push", FakeEnv(current="main"))) == "allow"
    assert kind(run("git push -u origin HEAD:main", FakeEnv(current="claude/x"))) == "allow"
    assert kind(run("git push origin HEAD:refs/heads/main", FakeEnv(current="claude/x"))) == "allow"


def test_push_main_denied_outside_zone():
    assert kind(run("git push origin main", FakeEnv(touched=["README.md"]))) == "deny"
    assert kind(run("git push origin main", FakeEnv(touched=["interview-prep/a.md", "cv/master-data.md"]))) == "deny"
    assert kind(run("git push origin main", FakeEnv(touched=["stats/x.csv"]))) == "deny"  # auto-merge-pr is not direct-push


def test_push_main_without_zone_file_or_invalid_file_denied():
    assert kind(run("git push origin main", FakeEnv(zone=None))) == "deny"
    assert kind(run("git push origin main", FakeEnv(zone="version: 9"))) == "deny"


@pytest.mark.parametrize("fail", ["zone", "touched"])
def test_push_git_error_fails_closed(fail):
    assert kind(run("git push origin main", FakeEnv(fail=fail))) == "deny"


@pytest.mark.parametrize("cmd", [
    "git push --force origin main", "git push -f origin main", "git push origin +main", "git push origin :main",
    "git push --all origin", "git push --mirror", "git push origin main other", "git push upstream main",
    "git push --delete origin main", "git -c core.x=y push origin main", "git push origin main --no-verify",
])
def test_push_unsafe_forms_denied(cmd):
    assert kind(run(cmd)) == "deny"


def test_push_chained_is_denied():
    assert kind(run("git commit -am x && git push origin main")) == "deny"
    assert kind(run("git push origin main; echo done")) == "deny"


def test_push_other_branch_is_not_gated_even_if_chained():
    assert run("git add . && git push origin claude/foo", FakeEnv(current="claude/foo")) is None


def test_substitution_and_wrappers_fail_closed():
    assert kind(run("git push origin $(echo main)")) == "ask"
    assert kind(run("bash -c 'git push origin main'")) == "ask"
    assert kind(run("git push 'origin")) == "ask"  # unparsable


def test_merge_allowed_for_pilot_pr():
    assert kind(run("gh pr merge 12 --squash", actor=None)) == "allow"
    assert kind(run("gh pr merge 12 -s")) == "allow"


def test_merge_asks_outside_zone_or_wrong_branch_or_checks():
    pr = FakeEnv().pr
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, touched={"stats/x.csv", "README.md"})))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, headRefName="claude/other")))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, touched={".claude/settings.json"})))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(checks=False))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(zone=None))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, isDraft=True)))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, isCrossRepository=True)))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, baseRefName="dev")))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=dict(pr, state="MERGED")))) == "ask"
    assert kind(run("gh pr merge 12 --squash", FakeEnv(fail="pr"))) == "ask"


def test_merge_rename_old_path_counts():
    pr = FakeEnv().pr
    renamed = dict(pr, touched={"stats/x.csv", "cv/master-data.md"})
    assert kind(run("gh pr merge 12 --squash", FakeEnv(pr=renamed))) == "ask"


@pytest.mark.parametrize("cmd", [
    "gh pr merge 12 --squash --delete-branch", "gh pr merge 12 --merge", "gh pr merge 12 --rebase", "gh pr merge 12",
    "gh pr merge --squash", "gh pr merge feature --squash", "gh pr merge 12 --squash -R other/repo",
    "gh pr merge 12 --squash --body hi",
])
def test_merge_unsupported_forms_ask(cmd):
    assert kind(run(cmd)) == "ask"


@pytest.mark.parametrize("cmd", ["gh pr merge 12 --squash --auto", "gh pr merge 12 --squash --admin"])
def test_merge_auto_admin_denied(cmd):
    assert kind(run(cmd)) == "deny"


def test_actor_zone_through_merge():
    pr = {"state": "OPEN", "isDraft": False, "isCrossRepository": False, "baseRefName": "main",
          "headRefName": "claude/anything", "touched": {"reports/a.jsonl"}}
    assert kind(run("gh pr merge 5 --squash", FakeEnv(pr=pr), actor="scheduled-task:fake-job")) == "allow"
    assert kind(run("gh pr merge 5 --squash", FakeEnv(pr=pr), actor="scheduled-task:nope")) == "ask"
    assert kind(run("gh pr merge 5 --squash", FakeEnv(pr=pr), actor=None)) == "ask"


def test_decide_other_tools():
    assert zg.decide("Read", {}, ".", FakeEnv()) is None
    assert zg.decide("mcp__x__merge_pull_request", {}, ".", FakeEnv())[0] == "ask"
    assert zg.decide("mcp__x__get_pull_request", {}, ".", FakeEnv()) is None
    assert zg.decide("Bash", {"command": "gh api -X PUT repos/o/r/pulls/3/merge"}, ".", FakeEnv())[0] == "deny"
    assert zg.decide("Bash", {"command": "gh api repos/o/r/pulls/3"}, ".", FakeEnv()) is None


# ------------------------------------------------------------ CLI and real git

def hook(payload, cwd, extra_env=None):
    env = dict(os.environ, **(extra_env or {}))
    p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, cwd=cwd, env=env)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)["hookSpecificOutput"] if p.stdout.strip() else None


def test_hook_silent_for_other_commands(tmp_path):
    assert hook({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(tmp_path)}, tmp_path) is None
    assert hook({"tool_name": "Read", "tool_input": {}, "cwd": str(tmp_path)}, tmp_path) is None
    p = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout == ""


def test_hook_outside_a_repo_fails_closed(tmp_path):
    out = hook({"tool_name": "Bash", "tool_input": {"command": "git push origin main"}, "cwd": str(tmp_path)}, tmp_path)
    assert out["permissionDecision"] == "deny"
    out = hook({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 3 --squash"}, "cwd": str(tmp_path)}, tmp_path)
    assert out["permissionDecision"] == "ask"


def test_cli_check_and_permissions(tmp_path):
    good, bad = tmp_path / "g.yml", tmp_path / "b.yml"
    good.write_text(PILOT, encoding="utf-8")
    bad.write_text("version: 1\nzones:\n  - name: a\n    paths: [\"[\"]\n    mode: direct-push\n", encoding="utf-8")
    ok = subprocess.run([sys.executable, str(HOOK), "--check", str(good)], capture_output=True, text=True)
    assert ok.returncode == 0 and ok.stdout.strip() == "OK"
    no = subprocess.run([sys.executable, str(HOOK), "--check", str(bad)], capture_output=True, text=True)
    assert no.returncode == 1 and "INVALID" in no.stderr
    perms = subprocess.run([sys.executable, str(HOOK), "--permissions", str(good)], capture_output=True, text=True)
    assert json.loads(perms.stdout) == ["Bash(gh pr merge * --squash)", "Bash(git push origin main)"]


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", str(origin), str(work))
    git(work, "checkout", "-b", "main")
    (work / ".claude").mkdir()
    (work / ".claude/merge-zones.yml").write_text(PILOT, encoding="utf-8")
    (work / "README.md").write_text("x", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-m", "init")
    git(work, "push", "origin", "main")
    return work


def commit(work, rel, text="x"):
    path = work / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-m", "c")


def real(work, cmd):
    return hook({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(work)}, work)


def test_real_git_direct_push_allowed_in_zone(repo):
    commit(repo, "interview-prep/a.md")
    assert real(repo, "git push origin main")["permissionDecision"] == "allow"


def test_real_git_push_denied_when_a_commit_touched_never_then_reverted(repo):
    commit(repo, "cv/master-data.md", "secret")
    git(repo, "rm", "-q", "cv/master-data.md")
    git(repo, "commit", "-m", "undo")
    commit(repo, "interview-prep/a.md")
    out = real(repo, "git push origin main")
    assert out["permissionDecision"] == "deny"  # history still carries the blob


def test_real_git_push_denied_outside_zone(repo):
    commit(repo, "README.md", "changed")
    assert real(repo, "git push origin main")["permissionDecision"] == "deny"


def test_real_git_push_denied_when_zone_file_edited_in_the_same_push(repo):
    # a push cannot widen its own zones: rules come from origin/main, and the zone file is implicit never
    text = PILOT.replace('paths: ["stats/**"]', 'paths: ["**"]').replace("mode: auto-merge-pr", "mode: direct-push", 1)
    commit(repo, ".claude/merge-zones.yml", text)
    commit(repo, "interview-prep/a.md")
    assert real(repo, "git push origin main")["permissionDecision"] == "deny"


def test_real_git_merge_commit_in_range_denied(repo):
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "interview-prep/s.md")
    git(repo, "checkout", "-q", "main")
    commit(repo, "interview-prep/m.md")
    git(repo, "merge", "--no-ff", "-m", "merge", "side")
    assert real(repo, "git push origin main")["permissionDecision"] == "deny"
