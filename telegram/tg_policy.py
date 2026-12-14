"""Owner CLI for the per-project Telegram policy.

    python tg_policy.py [--policy FILE] show
    python tg_policy.py [--policy FILE] doctor [--server-dir DIR]
    python tg_policy.py [--policy FILE] list-chats [--filter TEXT] [--shared]
    python tg_policy.py [--policy FILE] list-topics CHAT_ID [--shared]
    python tg_policy.py [--policy FILE] grant PROJECT CHAT [--topic N] --label TEXT [--note TEXT] --yes
    python tg_policy.py [--policy FILE] revoke PROJECT CHAT [--topic N] --yes
    python tg_policy.py [--policy FILE] allow-send PROJECT TOOL --yes
    python tg_policy.py [--policy FILE] deny-send PROJECT TOOL --yes

grant/revoke/allow-send/deny-send change real access and only act with --yes;
without it they print what would change. Run them only on the owner's explicit
instruction. Chat ids are masked in doctor output.
"""
import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import policy as pol  # noqa: E402
import launch  # noqa: E402

DEFAULT_POLICY = r"D:\GitHub\TELEGRAM-POLICY.json"
DEFAULT_SERVER = r"D:\GitHub\telegram-mcp"


def mask(token):
    s = str(token)
    return s if len(s) <= 6 else s[:3] + "…" + s[-3:]


def describe(policy):
    lines = []
    for name, p in sorted(policy["projects"].items()):
        lines.append("%s%s" % (name, " - " + p["note"] if p["note"] else ""))
        if not p["grants"]:
            lines.append("  ZERO access (no grants)")
        for g in p["grants"]:
            t = " topic %d" % g["topic"] if "topic" in g else ""
            lines.append("  read-only  %s%s  %s" % (mask(g["chat"]), t, g["label"]))
        if p["extra_tools"]:
            lines.append("  extra tools: %s" % ", ".join(p["extra_tools"]))
    if not lines:
        lines.append("no projects: zero access everywhere")
    return lines


def _expect_fail(label, fn, results):
    try:
        fn()
    except pol.PolicyError:
        results.append((label, True))
    except Exception as e:  # any other exception is also a refusal, but flag it
        results.append((label + " (unexpected %s)" % type(e).__name__, False))
    else:
        results.append((label, False))


def self_tests():
    """Fail-closed checks that run without touching Telegram."""
    res = []
    good = {"version": 1, "projects": {"p": {"grants": [{"chat": -100123, "label": "x"}]}}}
    v = pol.validate(good)
    z = pol.effective(v, None)
    res.append(("no project -> zero", z == {"TELEGRAM_EXPOSED_TOOLS": pol.ZERO_TOOLS, "TELEGRAM_ALLOWED_CHAT_IDS": "0"}))
    z = pol.effective(v, "other")
    res.append(("unknown project -> zero", z["TELEGRAM_ALLOWED_CHAT_IDS"] == "0"))
    res.append(("zero allowlist never blank", all(pol.effective(v, x)["TELEGRAM_ALLOWED_CHAT_IDS"].strip() for x in (None, "other", "p"))))
    res.append(("no 'all' / 'read-only' fallback", all(
        pol.effective(v, x)["TELEGRAM_EXPOSED_TOOLS"] not in ("all", "read-only") for x in (None, "other", "p"))))
    bad = [
        ("unknown top key", {"version": 1, "projects": {}, "x": 1}),
        ("bad version", {"version": 2, "projects": {}}),
        ("unknown tool in extra_tools", {"version": 1, "projects": {"p": {"extra_tools": ["delete_message"]}}}),
        ("write mode", {"version": 1, "projects": {"p": {"grants": [{"chat": 5, "mode": "send"}]}}}),
        ("chat id 0", {"version": 1, "projects": {"p": {"grants": [{"chat": 0}]}}}),
        ("unknown grant key", {"version": 1, "projects": {"p": {"grants": [{"chat": 5, "tools": "all"}]}}}),
    ]
    for label, data in bad:
        _expect_fail(label + " rejected", lambda d=data: pol.validate(d), res)
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "p.json"
        _expect_fail("missing file refused", lambda: pol.load_policy(f), res)
        f.write_text("{not json", encoding="utf-8")
        _expect_fail("corrupt file refused", lambda: pol.load_policy(f), res)
        f.write_text("", encoding="utf-8")
        _expect_fail("empty file refused", lambda: pol.load_policy(f), res)
        f.write_text(json.dumps(good), encoding="utf-8")
        base = {k: "x" for k in launch.KEEP}
        base.update({"TELEGRAM_EXPOSED_TOOLS": "all", "TELEGRAM_ALLOWED_CHAT_IDS": "", "TELEGRAM_MCP_HTTP_TOKEN": "t"})
        env, _, _ = launch.plan(f, td, base)  # td is not a git repo -> zero
        res.append(("inherited env cannot widen", env["TELEGRAM_EXPOSED_TOOLS"] == pol.ZERO_TOOLS
                    and env["TELEGRAM_ALLOWED_CHAT_IDS"] == "0" and "TELEGRAM_MCP_HTTP_TOKEN" not in env))
        _expect_fail("missing credentials refused", lambda: launch.plan(f, td, {}), res)
    return res


def server_tool_check(server_dir):
    """Platform tool lists vs the server's real tool set. Returns (ok, lines)."""
    py = Path(server_dir) / ".venv" / "Scripts" / "python.exe"
    code = (
        "import json\nfrom telegram_mcp.server import mcp as s\n"
        "print(json.dumps({t.name: bool(getattr(t.annotations,'readOnlyHint',False)) "
        "for t in s._tool_manager.list_tools()}))"
    )
    r = subprocess.run([str(py), "-I", "-c", code], capture_output=True, text=True, cwd=server_dir, timeout=120)
    if r.returncode != 0:
        return False, ["cannot list server tools (exit %d)" % r.returncode]
    tools = json.loads(r.stdout.strip().splitlines()[-1])
    lines, ok = [], True
    for t in pol.READ_CHAT_TOOLS:
        if t not in tools:
            ok = False
            lines.append("READ tool missing in server: %s" % t)
        elif not tools[t]:
            ok = False
            lines.append("READ tool no longer read-only in server: %s" % t)
    for t in pol.SEND_TOOLS + ("list_accounts",):
        if t not in tools:
            ok = False
            lines.append("SEND tool missing in server: %s" % t)
    if ok:
        lines.append("platform tool lists match server (%d tools, %d read-only)" % (len(tools), sum(tools.values())))
    return ok, lines


def cmd_doctor(args):
    ok = True
    try:
        policy = pol.load_policy(args.policy)
    except pol.PolicyError as e:
        print("POLICY INVALID -> launcher refuses to start the server: %s" % e)
        policy = {"version": 1, "projects": {}}
        ok = False
    print("== projects ==")
    for l in describe(policy):
        print(l)
    print("== effective (what the server process gets) ==")
    for name in sorted(policy["projects"]):
        e = pol.effective(policy, name)
        toks = e["TELEGRAM_EXPOSED_TOOLS"]
        ids = ",".join(mask(x) for x in e["TELEGRAM_ALLOWED_CHAT_IDS"].split(","))
        print("%s: %d tools, chats [%s]" % (name, 0 if toks == pol.ZERO_TOOLS else len(toks.split("+", 1)[1].split(",")), ids))
    print("any other project: 0 tools, chats [0] (zero access)")
    flags = pol.risk_flags(policy)
    print("== flags ==")
    if not flags:
        print("none: everything is read-only chat access")
    for name, ws in flags.items():
        for w in ws:
            print("WARN %s: %s" % (name, w))
    print("== fail-closed self-tests ==")
    for label, passed in self_tests():
        print("%s  %s" % ("PASS" if passed else "FAIL", label))
        ok = ok and passed
    print("== server tool lists ==")
    if not (Path(args.server_dir) / ".venv" / "Scripts" / "python.exe").is_file():
        print("skipped: no server venv at --server-dir")
    else:
        good, lines = server_tool_check(args.server_dir)
        ok = ok and good
        for l in lines:
            print(l)
    print("RESULT: %s" % ("OK" if ok else "PROBLEMS"))
    return 0 if ok else 1


def _admin(args, *extra):
    py = Path(args.server_dir) / ".venv" / "Scripts" / "python.exe"
    cmd = [str(py), "-I", str(Path(__file__).resolve().parent / "_admin_probe.py"), *extra]
    if args.shared:
        cmd.append("--shared")
    return subprocess.call(cmd, cwd=args.server_dir)


def _mutate(args, fn):
    data = json.loads(Path(args.policy).read_text(encoding="utf-8-sig"))
    before = copy.deepcopy(pol.validate(data))
    new = copy.deepcopy(data)
    fn(new)
    after = pol.validate(new)
    if before == after:
        print("no change")
        return 0
    print("before:"); [print("  " + l) for l in describe(before)]
    print("after:"); [print("  " + l) for l in describe(after)]
    if not args.yes:
        print("dry run: add --yes to write")
        return 0
    pol.save_policy(args.policy, new)
    print("written (backup: .bak)")
    return 0


def _chat(value):
    return int(value) if value.lstrip("-").isdigit() else value


def cmd_grant(args):
    def f(d):
        proj = d.setdefault("projects", {}).setdefault(args.project, {"note": "", "extra_tools": [], "grants": []})
        g = {"chat": _chat(args.chat), "label": args.label, "mode": "read-only"}
        if args.topic:
            g["topic"] = args.topic
        if args.note:
            g["note"] = args.note
        proj.setdefault("grants", []).append(g)
    return _mutate(args, f)


def cmd_revoke(args):
    def f(d):
        proj = d.get("projects", {}).get(args.project)
        if proj is None:
            raise pol.PolicyError("no such project")
        chat = pol._norm_chat(_chat(args.chat), "revoke")
        keep = [g for g in proj.get("grants", [])
                if not (pol._norm_chat(g["chat"], "g") == chat and g.get("topic") == args.topic)]
        if len(keep) == len(proj.get("grants", [])):
            raise pol.PolicyError("no matching grant")
        proj["grants"] = keep
    return _mutate(args, f)


def cmd_allow_send(args):
    def f(d):
        proj = d.get("projects", {}).get(args.project)
        if proj is None:
            raise pol.PolicyError("no such project")
        tools = proj.setdefault("extra_tools", [])
        if args.tool not in tools:
            tools.append(args.tool)
    return _mutate(args, f)


def cmd_deny_send(args):
    def f(d):
        proj = d.get("projects", {}).get(args.project)
        if proj is None:
            raise pol.PolicyError("no such project")
        proj["extra_tools"] = [t for t in proj.get("extra_tools", []) if t != args.tool]
    return _mutate(args, f)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--policy", default=DEFAULT_POLICY)
    ap.add_argument("--server-dir", default=DEFAULT_SERVER)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    sub.add_parser("doctor")
    p = sub.add_parser("list-chats"); p.add_argument("--filter"); p.add_argument("--shared", action="store_true")
    p = sub.add_parser("list-topics"); p.add_argument("chat"); p.add_argument("--shared", action="store_true")
    p = sub.add_parser("grant"); p.add_argument("project"); p.add_argument("chat")
    p.add_argument("--topic", type=int); p.add_argument("--label", required=True); p.add_argument("--note"); p.add_argument("--yes", action="store_true")
    p = sub.add_parser("revoke"); p.add_argument("project"); p.add_argument("chat")
    p.add_argument("--topic", type=int); p.add_argument("--yes", action="store_true")
    for n in ("allow-send", "deny-send"):
        p = sub.add_parser(n); p.add_argument("project"); p.add_argument("tool"); p.add_argument("--yes", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "show":
            for l in describe(pol.load_policy(args.policy)):
                print(l)
            return 0
        if args.cmd == "doctor":
            return cmd_doctor(args)
        if args.cmd == "list-chats":
            return _admin(args, "chats", *(["--filter", args.filter] if args.filter else []))
        if args.cmd == "list-topics":
            return _admin(args, "topics", args.chat)
        return {"grant": cmd_grant, "revoke": cmd_revoke, "allow-send": cmd_allow_send,
                "deny-send": cmd_deny_send}[args.cmd](args)
    except pol.PolicyError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
