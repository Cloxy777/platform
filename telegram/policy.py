"""Per-project access policy for the telegram-mcp user-account server.

Pure logic, stdlib only, no I/O except load_policy/save_policy. Everything
here fails closed: any problem raises PolicyError, and the launcher then
refuses to start the server. There is no code path that yields "all tools"
or "no chat limit".

Policy file (private JSON, never in git), schema version 1:

  {
    "version": 1,
    "projects": {
      "<project>": {
        "note": "free text",
        "extra_tools": [],                  # optional, subset of SEND_TOOLS
        "grants": [
          {"chat": -1001234567890,          # signed id (int) or "@username"
           "topic": 12,                     # optional forum topic id
           "label": "Group name",           # human label, free text
           "note": "free text",             # optional
           "mode": "read-only"}             # only value allowed in v1
        ]
      }
    }
  }

Keys starting with "_" (at top level and inside a project) are comments and
are ignored. Any other unknown key is an error, so a typo cannot silently
widen or drop a restriction.
"""
import json
import os
import re
import subprocess
from pathlib import Path

VERSION = 1


class PolicyError(Exception):
    """Policy unreadable, invalid or unsafe. Callers must fail closed."""


# Chat-scoped read tools exposed to a granted project. Deliberately NOT the
# server's whole `read-only` set: that also includes contact lists, global and
# public search, privacy settings, media download and blocking lists, none of
# which are scoped to a granted chat. Every tool here takes a chat_id that the
# server checks against TELEGRAM_ALLOWED_CHAT_IDS (list_chats/get_chats filter
# their output by it).
READ_CHAT_TOOLS = (
    "get_chats",
    "list_chats",
    "get_chat",
    "get_history",
    "get_messages",
    "list_messages",
    "get_messages_after",
    "get_message_context",
    "get_pinned_messages",
    "get_message_link",
    "get_message_reactions",
    "search_messages",
    "list_topics",
)

# The only write-class tools a policy may ever add, per project, explicitly.
# Delete, edit, forward, admin, media upload etc. are never exposed.
SEND_TOOLS = ("send_message", "reply_to_message")

# Zero access: no usable tools, and an allowlist that matches no chat. The allowlist
# must be non-blank: unset or blank means "unrestricted" in telegram-mcp.
# `none` alone is rejected by telegram-mcp ("requires a +tool allowlist"), so zero
# access exposes a single tool that touches no chat (account labels only).
ZERO_TOOLS = "none+list_accounts"
ZERO_CHATS = "0"

_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_USERNAME_RE = re.compile(r"^@[A-Za-z][A-Za-z0-9_]{3,31}$")
_GRANT_KEYS = {"chat", "topic", "label", "note", "mode"}
_PROJECT_KEYS = {"note", "extra_tools", "grants"}
_TOP_KEYS = {"version", "projects"}


def _err(msg):
    raise PolicyError(msg)


def _ignorable(key):
    return isinstance(key, str) and key.startswith("_")


def _check_keys(obj, allowed, where):
    for key in obj:
        if _ignorable(key):
            continue
        if key not in allowed:
            _err("%s: unknown key %r" % (where, key))


def _norm_chat(value, where):
    """Return the canonical chat form: int (nonzero) or lowercase '@name'."""
    if isinstance(value, bool):
        _err("%s: chat must be an integer id or '@username'" % where)
    if isinstance(value, int):
        if value == 0:
            _err("%s: chat id 0 is reserved for zero access" % where)
        return value
    if isinstance(value, str) and _USERNAME_RE.match(value):
        return value.lower()
    _err("%s: chat must be an integer id or '@username'" % where)


def validate(data):
    """Validate a parsed policy; return a normalised copy. Raises PolicyError."""
    if not isinstance(data, dict):
        _err("policy root must be an object")
    _check_keys(data, _TOP_KEYS, "policy")
    if data.get("version") != VERSION:
        _err("policy: version must be %d" % VERSION)
    projects = data.get("projects")
    if not isinstance(projects, dict):
        _err("policy: 'projects' must be an object")
    out = {"version": VERSION, "projects": {}}
    seen_lower = {}
    for name, proj in projects.items():
        if _ignorable(name):
            continue
        where = "project %r" % name
        if not isinstance(name, str) or not _PROJECT_RE.match(name):
            _err("%s: invalid project name" % where)
        if name.lower() in seen_lower:
            _err("%s: duplicates %r (names are case-insensitive)" % (where, seen_lower[name.lower()]))
        seen_lower[name.lower()] = name
        if not isinstance(proj, dict):
            _err("%s: must be an object" % where)
        _check_keys(proj, _PROJECT_KEYS, where)
        extra = proj.get("extra_tools", [])
        if not isinstance(extra, list) or not all(isinstance(t, str) for t in extra):
            _err("%s: extra_tools must be a list of strings" % where)
        for t in extra:
            if t not in SEND_TOOLS:
                _err("%s: extra tool %r is not allowed (only %s)" % (where, t, ", ".join(SEND_TOOLS)))
        grants = proj.get("grants", [])
        if not isinstance(grants, list):
            _err("%s: grants must be a list" % where)
        norm_grants = []
        whole, topics = set(), set()
        for i, g in enumerate(grants):
            gw = "%s grant #%d" % (where, i + 1)
            if not isinstance(g, dict):
                _err("%s: must be an object" % gw)
            _check_keys(g, _GRANT_KEYS, gw)
            if "chat" not in g:
                _err("%s: missing chat" % gw)
            chat = _norm_chat(g["chat"], gw)
            topic = g.get("topic")
            if topic is not None:
                if isinstance(topic, bool) or not isinstance(topic, int) or topic < 1:
                    _err("%s: topic must be a positive integer" % gw)
            if g.get("mode", "read-only") != "read-only":
                _err("%s: mode must be 'read-only' (sending is a project-level extra_tools grant)" % gw)
            for k in ("label", "note"):
                if k in g and not isinstance(g[k], str):
                    _err("%s: %s must be a string" % (gw, k))
            key = (chat, topic)
            if key in whole or key in topics:
                _err("%s: duplicate grant" % gw)
            if topic is None:
                if any(c == chat for c, _ in topics):
                    _err("%s: chat is already granted by topic; use either whole chat or topics" % gw)
                whole.add(key)
            else:
                if (chat, None) in whole:
                    _err("%s: chat is already granted whole; use either whole chat or topics" % gw)
                topics.add(key)
            ng = {"chat": chat, "label": g.get("label", ""), "mode": "read-only"}
            if topic is not None:
                ng["topic"] = topic
            if g.get("note"):
                ng["note"] = g["note"]
            norm_grants.append(ng)
        out["projects"][name] = {
            "note": proj.get("note", "") if isinstance(proj.get("note", ""), str) else _err(where + ": note must be a string"),
            "extra_tools": list(extra),
            "grants": norm_grants,
        }
    return out


def load_policy(path):
    """Read and validate the policy file. Raises PolicyError on any problem."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as e:
        raise PolicyError("cannot read policy file: %s" % type(e).__name__)
    try:
        data = json.loads(text)
    except ValueError:
        raise PolicyError("policy file is not valid JSON")
    return validate(data)


def save_policy(path, data):
    """Validate, back up, and atomically write the policy file."""
    validate(data)
    p = Path(path)
    if p.exists():
        (p.with_suffix(p.suffix + ".bak")).write_bytes(p.read_bytes())
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def resolve_project(cwd):
    """Project key for a working directory, or None.

    Uses the main repository folder name (a git worktree resolves to its main
    repo via --git-common-dir). Not inside a git repo -> None (zero access).
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    common = Path(r.stdout.strip())
    if common.name != ".git":
        return None
    return common.parent.name or None


def effective(policy, project):
    """Env values for a project: dict with TELEGRAM_EXPOSED_TOOLS and
    TELEGRAM_ALLOWED_CHAT_IDS. Unknown project or no grants -> zero access."""
    zero = {"TELEGRAM_EXPOSED_TOOLS": ZERO_TOOLS, "TELEGRAM_ALLOWED_CHAT_IDS": ZERO_CHATS}
    if not project:
        return zero
    entry = None
    for name, proj in policy["projects"].items():
        if name.lower() == project.lower():
            entry = proj
    if not entry or not entry["grants"]:
        return zero
    tools = list(READ_CHAT_TOOLS) + [t for t in entry["extra_tools"] if t not in READ_CHAT_TOOLS]
    ids = []
    for g in entry["grants"]:
        token = str(g["chat"])
        if "topic" in g:
            token += ":%d" % g["topic"]
        ids.append(token)
    return {
        "TELEGRAM_EXPOSED_TOOLS": "none+" + ",".join(tools),
        "TELEGRAM_ALLOWED_CHAT_IDS": ",".join(ids),
    }


def risk_flags(policy):
    """{project: [warning, ...]} for anything beyond plain read-only chat access."""
    flags = {}
    for name, proj in policy["projects"].items():
        w = []
        if proj["extra_tools"]:
            w.append("SEND TOOLS exposed to all %d granted chat(s): %s"
                     % (len(proj["grants"]), ", ".join(proj["extra_tools"])))
        if proj["extra_tools"] and not proj["grants"]:
            w.append("extra_tools set but no grants: no effect (zero access)")
        if any(isinstance(g["chat"], int) and g["chat"] > 0 for g in proj["grants"]):
            w.append("grants a private (user) chat")
        if w:
            flags[name] = w
    return flags
