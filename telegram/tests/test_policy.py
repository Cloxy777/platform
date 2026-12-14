import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import policy as pol  # noqa: E402
import launch  # noqa: E402
import tg_policy  # noqa: E402

CREDS = {"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "h", "TELEGRAM_SESSION_STRING": "s"}


def mk(projects):
    return pol.validate({"version": 1, "projects": projects})


def grant(chat, **kw):
    return dict(chat=chat, label="l", **kw)


# ---- zero access default ----
def test_no_project_is_zero():
    e = pol.effective(mk({}), None)
    assert e == {"TELEGRAM_EXPOSED_TOOLS": pol.ZERO_TOOLS, "TELEGRAM_ALLOWED_CHAT_IDS": "0"}


def test_unknown_project_is_zero():
    assert pol.effective(mk({"a": {"grants": [grant(-100)]}}), "b")["TELEGRAM_ALLOWED_CHAT_IDS"] == "0"


def test_project_without_grants_is_zero():
    assert pol.effective(mk({"a": {"grants": []}}), "a")["TELEGRAM_EXPOSED_TOOLS"] == pol.ZERO_TOOLS


def test_extra_tools_without_grants_still_zero():
    e = pol.effective(mk({"a": {"extra_tools": ["send_message"]}}), "a")
    assert e["TELEGRAM_EXPOSED_TOOLS"] == pol.ZERO_TOOLS


def test_zero_allowlist_never_blank_or_separator_only():
    z = pol.ZERO_CHATS
    assert z.strip() and z.strip(",") and z == "0"


def test_example_file_is_zero_and_valid():
    p = Path(__file__).resolve().parents[1] / "policy.example.json"
    v = pol.load_policy(p)
    assert pol.effective(v, "example-project")["TELEGRAM_ALLOWED_CHAT_IDS"] == "0"
    assert "_example-readonly" not in v["projects"]


# ---- grants ----
def test_read_grant_effective():
    v = mk({"A": {"grants": [grant(-1001), grant("@Foo_bar", topic=None) if False else grant(-1002, topic=5)]}})
    e = pol.effective(v, "a")  # case-insensitive
    assert e["TELEGRAM_ALLOWED_CHAT_IDS"] == "-1001,-1002:5"
    tools = e["TELEGRAM_EXPOSED_TOOLS"]
    assert tools.startswith("none+")
    assert set(tools[5:].split(",")) == set(pol.READ_CHAT_TOOLS)


def test_username_normalised():
    v = mk({"a": {"grants": [grant("@Some_Chat")]}})
    assert pol.effective(v, "a")["TELEGRAM_ALLOWED_CHAT_IDS"] == "@some_chat"


def test_send_only_by_explicit_extra_tools():
    v = mk({"a": {"grants": [grant(-1)], "extra_tools": ["send_message"]}})
    assert "send_message" in pol.effective(v, "a")["TELEGRAM_EXPOSED_TOOLS"]
    assert "a" in pol.risk_flags(v)
    v2 = mk({"a": {"grants": [grant(-1)]}})
    assert "send" not in pol.effective(v2, "a")["TELEGRAM_EXPOSED_TOOLS"]
    assert pol.risk_flags(v2) == {}


def test_read_tools_are_not_write_tools():
    for t in pol.READ_CHAT_TOOLS:
        assert not any(w in t for w in ("send", "delete", "edit", "forward", "ban", "admin", "promote", "join", "leave"))


# ---- rejects (fail closed) ----
@pytest.mark.parametrize("data", [
    [],
    {"version": 2, "projects": {}},
    {"version": 1},
    {"version": 1, "projects": {}, "extra": 1},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 0, "label": "x"}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": True}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": "name_no_at"}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 5, "topic": 0}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 5, "topic": -3}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 5, "mode": "write"}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 5, "tools": "all"}]}}},
    {"version": 1, "projects": {"a": {"extra_tools": ["delete_message"]}}},
    {"version": 1, "projects": {"a": {"extra_tools": ["send_file"]}}},
    {"version": 1, "projects": {"a": {"flag": 1}}},
    {"version": 1, "projects": {"bad name": {}}},
    {"version": 1, "projects": {"a": {}, "A": {}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 5}, {"chat": 5}]}}},
    {"version": 1, "projects": {"a": {"grants": [{"chat": 5}, {"chat": 5, "topic": 2}]}}},
])
def test_invalid_rejected(data):
    with pytest.raises(pol.PolicyError):
        pol.validate(data)


def test_missing_corrupt_empty_files(tmp_path):
    f = tmp_path / "p.json"
    with pytest.raises(pol.PolicyError):
        pol.load_policy(f)
    for content in ("", "{nope", "null", "[]", '{"version": 1, "projects": {"a": {"grants": "x"}}}'):
        f.write_text(content, encoding="utf-8")
        with pytest.raises(pol.PolicyError):
            pol.load_policy(f)


def test_error_message_has_no_chat_ids(tmp_path):
    f = tmp_path / "p.json"
    f.write_text('{"version":1,"projects":{"a":{"grants":[{"chat":-1009999999,"mode":"x"}]}}}', encoding="utf-8")
    with pytest.raises(pol.PolicyError) as e:
        pol.load_policy(f)
    assert "1009999999" not in str(e.value)


# ---- launcher ----
def test_env_cannot_widen():
    base = dict(CREDS, TELEGRAM_EXPOSED_TOOLS="all", TELEGRAM_ALLOWED_CHAT_IDS="", TELEGRAM_BLOCKED_CHAT_IDS="",
                TELEGRAM_MCP_HTTP_TOKEN="t", TELEGRAM_SESSION_STRING_WORK="x", TELEGRAM_ALLOWED_ROOTS="C:/",
                PATH="p")
    env = launch.build_env(base, pol.effective(mk({}), None))
    assert env["TELEGRAM_EXPOSED_TOOLS"] == pol.ZERO_TOOLS and env["TELEGRAM_ALLOWED_CHAT_IDS"] == "0"
    for k in ("TELEGRAM_BLOCKED_CHAT_IDS", "TELEGRAM_MCP_HTTP_TOKEN", "TELEGRAM_SESSION_STRING_WORK", "TELEGRAM_ALLOWED_ROOTS"):
        assert k not in env
    assert env["PATH"] == "p" and env["TELEGRAM_SERVER_ROOTS_ONLY"] == "1" and env["TELEGRAM_SESSION_LOCK"] == "shared"


def test_missing_credentials_refused():
    with pytest.raises(pol.PolicyError):
        launch.build_env({}, pol.effective(mk({}), None))
    with pytest.raises(pol.PolicyError) as e:
        launch.build_env({"TELEGRAM_API_ID": "1"}, {})
    assert "TELEGRAM_API_HASH" in str(e.value)


def test_main_refuses_corrupt_policy(tmp_path, capsys, monkeypatch):
    for k, v in CREDS.items():
        monkeypatch.setenv(k, v)
    f = tmp_path / "p.json"
    f.write_text("{corrupt", encoding="utf-8")
    called = []
    monkeypatch.setattr(launch.subprocess, "call", lambda *a, **k: called.append(1) or 0)
    assert launch.main(["--policy", str(f), "--server-dir", str(tmp_path)]) == 1
    assert not called
    assert "refusing to start" in capsys.readouterr().err


def test_main_refuses_missing_policy(tmp_path, monkeypatch):
    for k, v in CREDS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(launch.subprocess, "call", lambda *a, **k: pytest.fail("must not start"))
    assert launch.main(["--policy", str(tmp_path / "nope.json"), "--server-dir", str(tmp_path)]) == 1


def test_main_writes_nothing_to_stdout(tmp_path, capsys, monkeypatch):
    for k, v in CREDS.items():
        monkeypatch.setenv(k, v)
    f = tmp_path / "p.json"
    f.write_text('{"version":1,"projects":{}}', encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(launch.subprocess, "call", lambda cmd, env=None: seen.update(env=env) or 0)
    assert launch.main(["--policy", str(f), "--server-dir", str(tmp_path)]) == 0
    out = capsys.readouterr()
    assert out.out == ""
    assert seen["env"]["TELEGRAM_ALLOWED_CHAT_IDS"] == "0"
    assert "ZERO" in out.err


def test_resolve_project_git_and_worktree(tmp_path):
    main = tmp_path / "myproj"
    main.mkdir()
    g = lambda *a, cwd=main: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    g("init", "-q")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
    sub = main / "sub"
    sub.mkdir()
    assert pol.resolve_project(main) == "myproj"
    assert pol.resolve_project(sub) == "myproj"
    wt = tmp_path / "wt-other-name"
    g("worktree", "add", "-q", str(wt), "-b", "b")
    assert pol.resolve_project(wt) == "myproj"


def test_resolve_project_outside_git_is_none(tmp_path):
    assert pol.resolve_project(tmp_path) is None


# ---- CLI mutation ----
def run_cli(tmp_path, *argv):
    return tg_policy.main(["--policy", str(tmp_path / "p.json"), "--server-dir", str(tmp_path), *argv])


def test_grant_requires_yes_and_revoke_roundtrip(tmp_path, capsys):
    f = tmp_path / "p.json"
    f.write_text('{"version":1,"projects":{}}', encoding="utf-8")
    assert run_cli(tmp_path, "grant", "proj", "-100123", "--label", "G") == 0
    assert pol.load_policy(f)["projects"] == {}  # dry run wrote nothing
    assert run_cli(tmp_path, "grant", "proj", "-100123", "--label", "G", "--yes") == 0
    assert pol.effective(pol.load_policy(f), "proj")["TELEGRAM_ALLOWED_CHAT_IDS"] == "-100123"
    assert run_cli(tmp_path, "grant", "proj", "-100123", "--label", "G", "--yes") == 1  # duplicate
    assert run_cli(tmp_path, "revoke", "proj", "-100123", "--yes") == 0
    assert pol.effective(pol.load_policy(f), "proj")["TELEGRAM_ALLOWED_CHAT_IDS"] == "0"
    assert (tmp_path / "p.json.bak").exists()


def test_allow_send_flagged_and_validated(tmp_path):
    f = tmp_path / "p.json"
    f.write_text('{"version":1,"projects":{"a":{"grants":[{"chat":-1,"label":"x"}]}}}', encoding="utf-8")
    assert run_cli(tmp_path, "allow-send", "a", "delete_message", "--yes") == 1
    assert run_cli(tmp_path, "allow-send", "a", "send_message", "--yes") == 0
    assert "a" in pol.risk_flags(pol.load_policy(f))
    assert run_cli(tmp_path, "deny-send", "a", "send_message", "--yes") == 0
    assert pol.risk_flags(pol.load_policy(f)) == {}


def test_doctor_selftests_pass_and_ids_masked(tmp_path, capsys):
    f = tmp_path / "p.json"
    f.write_text('{"version":1,"projects":{"a":{"grants":[{"chat":-1001234567890,"label":"x"}]}}}', encoding="utf-8")
    assert run_cli(tmp_path, "doctor") == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and "-1001234567890" not in out and "RESULT: OK" in out


def test_doctor_corrupt_policy_reports_and_fails(tmp_path, capsys):
    (tmp_path / "p.json").write_text("{x", encoding="utf-8")
    assert run_cli(tmp_path, "doctor") == 1
    assert "launcher refuses" in capsys.readouterr().out


def test_zero_tools_is_a_valid_allowlist_with_one_chatless_tool():
    # telegram-mcp rejects bare "none"; zero access must be none+<tool> and the tool must touch no chat.
    assert pol.ZERO_TOOLS.startswith("none+")
    assert pol.ZERO_TOOLS[5:] == "list_accounts"
    assert "list_accounts" not in pol.READ_CHAT_TOOLS
