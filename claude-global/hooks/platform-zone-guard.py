"""PreToolUse guard for per-repo merge zones (spec: docs/merge-zones.md).

Reads the hook JSON on stdin. For `git push` to the default branch and
`gh pr merge --squash` it reads `.claude/merge-zones.yml` from origin/<default>,
resolves the changed paths against the zones and prints one decision:
  allow  the change sits entirely inside a zone that permits this action
  ask    owner yes needed (PR merges outside any zone)
  deny   direct push outside a zone, or an unsafe form
Every other command prints nothing (normal permission flow). Fails closed: a
missing or invalid zone file, a git/gh error or an unparsable command never
yields `allow`. Stdlib only. The rule-level bans (force-push, --admin, --auto,
--no-verify, deletes, visibility) live in platform-guard.py and hold in every zone.

CLI helpers:
  platform-zone-guard.py --check FILE         lint a zone file (exit 1 + message if invalid)
  platform-zone-guard.py --permissions FILE   print the settings.json allow rules for the zones
"""
import json
import os
import re
import shlex
import subprocess
import sys
from collections import namedtuple

MODES = ("direct-push", "auto-merge-pr", "pr-owner-approval")  # loosest -> strictest
RANK = {m: i for i, m in enumerate(MODES)}
STRICTEST = "pr-owner-approval"
ZONE_FILE = ".claude/merge-zones.yml"
# Always PR + owner yes, whatever the zone file says: the zone file itself and the
# files that enforce the guard.
IMPLICIT_NEVER = (".claude/merge-zones.*", ".claude/settings*.json", ".claude/hooks/**")
REQUIRES = ("only-these-paths",)
CHECK_PASS = ("pass", "skipping")


class ZoneError(ValueError):
    """The zone file or a pattern is invalid. Callers fail closed."""


class EnvError(RuntimeError):
    """git/gh could not give a trustworthy answer. Callers fail closed."""


# ---------------------------------------------------------------- globs

class Glob:
    def __init__(self, pattern, regex):
        self.pattern = pattern
        self._rx = regex

    def match(self, text):
        return self._rx.fullmatch(text) is not None


def compile_glob(pat, ignore_case=False):
    """Path glob: `*` and `?` stay inside one segment, `**` crosses segments
    (`a/**` = everything under a, `**/x` = x at any depth, zero dirs included),
    `[abc]` / `[!abc]` classes. A pattern naming a folder also covers its files.
    Anything else odd is an error."""
    if not isinstance(pat, str) or not pat or pat != pat.strip():
        raise ZoneError("empty or padded glob %r" % (pat,))
    if pat[0] in "/!" or "\\" in pat or "{" in pat or "}" in pat or any(ord(c) < 32 for c in pat):
        raise ZoneError("unsupported glob %r" % pat)
    if any(seg in ("..", ".") for seg in pat.split("/")):
        raise ZoneError("dot segment in glob %r" % pat)
    if pat.endswith("/"):
        pat += "**"
    out, i, n = [], 0, len(pat)
    while i < n:
        c = pat[i]
        if pat.startswith("**", i):
            if pat.startswith("***", i):
                raise ZoneError("bad glob %r" % pat)
            if pat.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
            else:
                out.append(".*")
                i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            neg = j < n and pat[j] in "!^"
            if neg:
                j += 1
            k = pat.find("]", j + 1)  # a class has at least one member
            if k == -1:
                raise ZoneError("unclosed [ in glob %r" % pat)
            body = pat[j:k]
            if "/" in body or "[" in body:
                raise ZoneError("bad class in glob %r" % pat)
            out.append("[" + ("^" if neg else "") + re.sub(r"([\\^\]])", r"\\\1", body) + "]")
            i = k + 1
        elif c == "]":
            raise ZoneError("unbalanced ] in glob %r" % pat)
        else:
            out.append(re.escape(c))
            i += 1
    rx = "".join(out)
    if not pat.endswith("**"):
        rx += "(?:/.*)?"
    try:
        return Glob(pat, re.compile(rx, re.IGNORECASE if ignore_case else 0))
    except re.error as e:
        raise ZoneError("bad glob %r: %s" % (pat, e))


def compile_branch_glob(pat):
    """Branch glob: `*` matches anything (slashes too), `?` one character."""
    if not isinstance(pat, str) or not pat or pat != pat.strip() or any(c.isspace() or ord(c) < 32 for c in pat):
        raise ZoneError("bad branch pattern %r" % (pat,))
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pat)
    return Glob(pat, re.compile(rx))


def valid_path(p):
    return (isinstance(p, str) and p != "" and not p.startswith("/") and "\\" not in p
            and not any(ord(c) < 32 for c in p)
            and not any(seg in ("", ".", "..") for seg in p.split("/")))


# ---------------------------------------------------------------- YAML subset

_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(?:\s+(.*))?$")


def _cut_comment(line):
    quote = None
    for i, c in enumerate(line):
        if quote:
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _scalar(tok, where):
    tok = tok.strip()
    if not tok:
        raise ZoneError("%s: empty value" % where)
    if tok[0] == '"':
        if len(tok) < 2 or tok[-1] != '"':
            raise ZoneError("%s: unterminated string" % where)
        body, out, i = tok[1:-1], [], 0
        while i < len(body):
            if body[i] == "\\":
                if i + 1 >= len(body) or body[i + 1] not in '"\\':
                    raise ZoneError("%s: unsupported escape" % where)
                out.append(body[i + 1])
                i += 2
            elif body[i] == '"':
                raise ZoneError("%s: stray quote" % where)
            else:
                out.append(body[i])
                i += 1
        return "".join(out)
    if tok[0] == "'":
        if len(tok) < 2 or tok[-1] != "'":
            raise ZoneError("%s: unterminated string" % where)
        body = tok[1:-1].replace("''", "\x00")
        if "'" in body:
            raise ZoneError("%s: stray quote" % where)
        return body.replace("\x00", "'")
    if tok[0] in "*&!|>@`%{}[]," or tok.endswith(":") or ": " in tok or " #" in tok or '"' in tok or "'" in tok:
        raise ZoneError("%s: quote this value: %s" % (where, tok))
    return tok


def _flow_list(tok, where):
    if not tok.endswith("]"):
        raise ZoneError("%s: unterminated [list]" % where)
    inner, items, cur, quote = tok[1:-1], [], [], None
    for c in inner:
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            cur.append(c)
        elif c == ",":
            items.append("".join(cur))
            cur = []
        elif c in "[]":
            raise ZoneError("%s: nested lists are not supported" % where)
        else:
            cur.append(c)
    if quote:
        raise ZoneError("%s: unterminated string" % where)
    if "".join(cur).strip() or items:
        items.append("".join(cur))
    return [_scalar(t, where) for t in items]


def _value(tok, where):
    tok = tok.strip()
    return _flow_list(tok, where) if tok.startswith("[") else _scalar(tok, where)


def parse_yaml(text):
    """Parse the tiny YAML subset zone files use (maps, block/flow lists, scalars,
    comments). Anything else raises ZoneError."""
    lines = []
    for no, raw in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
        body = _cut_comment(raw).rstrip()
        if not body.strip():
            continue
        if raw[: len(raw) - len(raw.lstrip())].count("\t"):
            raise ZoneError("line %d: tabs are not allowed" % no)
        lines.append([len(body) - len(body.lstrip(" ")), body.strip(), no])
    if not lines:
        raise ZoneError("empty file")
    if lines[0][2] == 1 and lines[0][1] in ("---",):
        lines.pop(0)
    pos = [0]

    def block(indent):
        if pos[0] >= len(lines):
            raise ZoneError("unexpected end of file")
        return seq(indent) if lines[pos[0]][1].startswith("-") else mapping(indent)

    def seq(indent):
        out = []
        while pos[0] < len(lines) and lines[pos[0]][0] == indent and lines[pos[0]][1].startswith("-"):
            ind, content, no = lines[pos[0]]
            if content != "-" and not content.startswith("- "):
                raise ZoneError("line %d: bad list item" % no)
            rest = content[1:].strip()
            where = "line %d" % no
            if not rest:
                pos[0] += 1
                if pos[0] >= len(lines) or lines[pos[0]][0] <= indent:
                    raise ZoneError("%s: empty list item" % where)
                out.append(block(lines[pos[0]][0]))
            elif _KEY.match(rest) and not rest.startswith(("'", '"')):
                lines[pos[0]] = [indent + (len(content) - len(rest)), rest, no]
                out.append(mapping(lines[pos[0]][0]))
            else:
                pos[0] += 1
                out.append(_value(rest, where))
        return out

    def mapping(indent):
        out = {}
        while pos[0] < len(lines) and lines[pos[0]][0] >= indent:
            ind, content, no = lines[pos[0]]
            where = "line %d" % no
            if ind != indent:
                raise ZoneError("%s: bad indentation" % where)
            m = _KEY.match(content)
            if not m:
                raise ZoneError("%s: expected `key: value`" % where)
            key, rest = m.group(1), (m.group(2) or "").strip()
            if key in out:
                raise ZoneError("%s: duplicate key %s" % (where, key))
            pos[0] += 1
            if rest:
                out[key] = _value(rest, where)
            elif pos[0] < len(lines) and (lines[pos[0]][0] > indent or
                                          (lines[pos[0]][0] == indent and lines[pos[0]][1].startswith("-"))):
                out[key] = block(lines[pos[0]][0])
            else:
                out[key] = None
        return out

    top = block(lines[0][0])
    if pos[0] != len(lines):
        raise ZoneError("line %d: unexpected content" % lines[pos[0]][2])
    if not isinstance(top, dict):
        raise ZoneError("top level must be a mapping")
    return top


# ---------------------------------------------------------------- zone file

Zone = namedtuple("Zone", "name globs mode only_these branch actors")
Config = namedtuple("Config", "zones never")
Decision = namedtuple("Decision", "mode reasons per_path")


def _need_list(val, where, allow_empty=False):
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val) or (not val and not allow_empty):
        raise ZoneError("%s must be a non-empty list of strings" % where)
    return val


def parse_zone_file(text):
    """Return a Config or raise ZoneError."""
    data = parse_yaml(text)
    extra = set(data) - {"version", "default", "zones", "never"}
    if extra:
        raise ZoneError("unknown top-level key: %s" % ", ".join(sorted(extra)))
    if data.get("version") != "1":
        raise ZoneError("version must be 1")
    if data.get("default", STRICTEST) != STRICTEST:
        raise ZoneError("default must be %s" % STRICTEST)
    zones, seen = [], set()
    raw_zones = data.get("zones")
    if raw_zones is not None and not isinstance(raw_zones, list):
        raise ZoneError("zones must be a list")
    for z in raw_zones or []:
        if not isinstance(z, dict):
            raise ZoneError("each zone must be a mapping")
        bad = set(z) - {"name", "paths", "mode", "requires", "branch", "actors"}
        if bad:
            raise ZoneError("unknown zone key: %s" % ", ".join(sorted(bad)))
        name = z.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in seen:
            raise ZoneError("zone name missing, invalid or duplicated: %r" % (name,))
        seen.add(name)
        mode = z.get("mode")
        if mode not in MODES:
            raise ZoneError("zone %s: unknown mode %r" % (name, mode))
        globs = [compile_glob(p) for p in _need_list(z.get("paths"), "zone %s paths" % name)]
        req = _need_list(z.get("requires"), "zone %s requires" % name, True) if z.get("requires") is not None else []
        if set(req) - set(REQUIRES):
            raise ZoneError("zone %s: unknown requires %s" % (name, sorted(set(req) - set(REQUIRES))))
        branch = compile_branch_glob(z["branch"]) if z.get("branch") is not None else None
        actors = _need_list(z["actors"], "zone %s actors" % name) if z.get("actors") is not None else []
        if any(not re.fullmatch(r"[A-Za-z0-9_.:@/-]+", a) for a in actors):
            raise ZoneError("zone %s: bad actor id" % name)
        zones.append(Zone(name, globs, mode, "only-these-paths" in req, branch, tuple(actors)))
    never_raw = data.get("never")
    never = [compile_glob(p, ignore_case=True) for p in (_need_list(never_raw, "never", True) if never_raw else [])]
    never += [compile_glob(p, ignore_case=True) for p in IMPLICIT_NEVER]
    return Config(zones, never)


def load_config(text):
    """(Config, error). Missing or invalid file -> the default-only Config and a
    reason. Fail closed."""
    if text is None:
        return default_config(), "no %s on the base branch" % ZONE_FILE
    try:
        return parse_zone_file(text), None
    except ZoneError as e:
        return default_config(), "invalid %s: %s" % (ZONE_FILE, e)


def default_config():
    return Config([], [compile_glob(p, ignore_case=True) for p in IMPLICIT_NEVER])


def resolve(config, touched, branch=None, actor=None):
    """Mode a change qualifies for: the strictest mode over all touched paths.
    `touched` holds every path the change reads as changed (renames and deletes
    list old and new path)."""
    paths = sorted(set(touched))
    if not paths:
        return Decision(STRICTEST, ["no changed paths"], {})
    never = {p for p in paths if not valid_path(p) or any(g.match(p) for g in config.never)}
    eligible, reasons = [], []
    for z in config.zones:
        hit = [p for p in paths if p not in never and any(g.match(p) for g in z.globs)]
        if not hit:
            continue
        if z.branch and not (branch and z.branch.match(branch)):
            reasons.append("zone %s: branch %r does not match %s" % (z.name, branch, z.branch.pattern))
        elif z.actors and actor not in z.actors:
            reasons.append("zone %s: actor %r is not allowed" % (z.name, actor))
        elif z.only_these and any(p in never or not any(g.match(p) for g in z.globs) for p in paths):
            reasons.append("zone %s: change touches paths outside the zone" % z.name)
        else:
            eligible.append(z)
    per_path = {}
    for p in paths:
        if p in never:
            per_path[p] = STRICTEST
            reasons.append("%s: never-list or invalid path" % p)
            continue
        modes = [z.mode for z in eligible if any(g.match(p) for g in z.globs)]
        if modes:
            per_path[p] = max(modes, key=RANK.get)
        else:
            per_path[p] = STRICTEST
            reasons.append("%s: no zone" % p)
    mode = max(per_path.values(), key=RANK.get)
    return Decision(mode, reasons, per_path)


def may_push(d):
    return d.mode == "direct-push"


def may_merge(d):
    return d.mode in ("direct-push", "auto-merge-pr")


def permission_rules(config):
    """settings.json `permissions.allow` rules matching the zones, no wider."""
    modes = {z.mode for z in config.zones}
    rules = []
    if modes & {"auto-merge-pr", "direct-push"}:
        rules.append("Bash(gh pr merge * --squash)")
    if "direct-push" in modes:
        rules.append("Bash(git push origin main)")
    return rules


# ---------------------------------------------------------------- git / gh

class Env:
    """Real git/gh access. Tests replace it with a fake of the same methods."""

    def _run(self, args, cwd, ok=(0,)):
        try:
            p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=30,
                               env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1"))
        except (OSError, subprocess.SubprocessError) as e:
            raise EnvError("%s failed: %s" % (args[0], type(e).__name__))
        if p.returncode not in ok:
            raise EnvError("%s %s failed (exit %d)" % (args[0], args[1] if len(args) > 1 else "", p.returncode))
        return p.stdout

    def default_branch(self, cwd):
        try:
            return self._run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd).strip().split("/", 1)[1]
        except (EnvError, IndexError):
            return "main"

    def current_branch(self, cwd):
        return self._run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd).strip()

    def zone_text(self, cwd, base):
        self._run(["git", "fetch", "--quiet", "origin", base], cwd)
        try:
            return self._run(["git", "show", "origin/%s:%s" % (base, ZONE_FILE)], cwd)
        except EnvError:
            return None  # absent on the base branch -> default

    def push_touched(self, cwd, src, base):
        """Every path any commit in origin/<base>..src touches, plus the net diff."""
        rng = "origin/%s..%s" % (base, src)
        if self._run(["git", "rev-list", "--merges", "--max-count=1", rng], cwd).strip():
            raise EnvError("range contains a merge commit")
        self._run(["git", "merge-base", "--is-ancestor", "origin/" + base, src], cwd)
        a = self._run(["git", "log", "--no-renames", "--name-only", "-z", "--format=", rng], cwd)
        b = self._run(["git", "diff", "--no-renames", "--name-only", "-z", "origin/%s" % base, src], cwd)
        return {p for p in (a + "\0" + b).split("\0") if p}

    def pr_info(self, cwd, number):
        info = json.loads(self._run(["gh", "pr", "view", str(number), "--json",
                                     "state,isDraft,isCrossRepository,baseRefName,headRefName,changedFiles"], cwd))
        raw = self._run(["gh", "api", "--paginate", "repos/{owner}/{repo}/pulls/%d/files" % number, "--jq",
                         '.[] | [.status, (.previous_filename // ""), .filename] | @json'], cwd)
        touched = set()
        count = 0
        for line in raw.splitlines():
            _status, old, new = json.loads(line)
            count += 1
            touched.add(new)
            if old:
                touched.add(old)
        if count != info.get("changedFiles") or count == 0:
            raise EnvError("file list incomplete (%d of %s)" % (count, info.get("changedFiles")))
        info["touched"] = touched
        return info

    def pr_checks_ok(self, cwd, number):
        out = self._run(["gh", "pr", "checks", str(number), "--json", "name,bucket"], cwd, ok=(0, 1, 8))
        rows = json.loads(out or "[]")
        return bool(rows) and all(r.get("bucket") in CHECK_PASS for r in rows)


# ---------------------------------------------------------------- command analysis

GATED = re.compile(r"\bgit\b[^\n]*\bpush\b|\bgh\s+pr\s+merge\b")
OPS = re.compile(r"^[;&|()<>]+$")
PUSH_FLAGS = {"-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "-n", "--dry-run"}
WRAPPERS = {"bash", "sh", "zsh", "eval", "xargs", "sudo", "pwsh", "powershell", "cmd", "env", "command", "time"}
REF = re.compile(r"^[A-Za-z0-9_./@-]+$")


def _segments(cmd):
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    segs, cur = [], []
    for tok in lex:
        if OPS.match(tok):
            if cur:
                segs.append(cur)
            cur = []
            segs.append(None)  # operator marker
        else:
            cur.append(tok)
    if cur:
        segs.append(cur)
    return segs


def _verdict(kind, reason):
    return (kind, reason)


def _check_push(args, cwd, env, actor):
    base = env.default_branch(cwd)
    mains = {base, "main", "master"}
    try:
        cur = env.current_branch(cwd)
    except EnvError as e:
        return _verdict("deny", "push: cannot read the current branch (%s)" % e)
    pos = [a for a in args if not a.startswith("-")]
    flags = [a for a in args if a.startswith("-")]
    remote = pos[0] if pos else "origin"
    specs = pos[1:] if pos else []
    if not specs:
        specs = [cur]
    targets = []
    for s in specs:
        if s.startswith("+"):
            return _verdict("deny", "force refspec %s is not allowed" % s)
        src, _, dst = s.partition(":") if ":" in s else (s, "", s)
        if ":" in s and not src:
            dst = s.split(":", 1)[1]
            targets.append(("", dst))
            continue
        src = cur if src == "HEAD" else src
        dst = dst[len("refs/heads/"):] if dst.startswith("refs/heads/") else dst
        dst = cur if dst == "HEAD" else dst
        targets.append((src, dst))
    if "--all" in flags or "--mirror" in flags:
        return _verdict("deny", "--all/--mirror would push the default branch outside the zone check")
    if not any(dst in mains for _src, dst in targets):
        return None  # not a push to the default branch
    if len(targets) != 1 or remote != "origin" or not set(flags) <= PUSH_FLAGS:
        return _verdict("deny", "push to %s: use the plain form `git push origin <branch>`" % base)
    src, dst = targets[0]
    if not src or not REF.match(src) or src.startswith("-"):
        return _verdict("deny", "push to %s: cannot read the source ref" % base)
    try:
        cfg, err = load_config(env.zone_text(cwd, base))
        touched = env.push_touched(cwd, src, base)
    except EnvError as e:
        return _verdict("deny", "push to %s: cannot verify the zone (%s)" % (base, e))
    d = resolve(cfg, touched, branch=src, actor=actor)
    if may_push(d):
        return _verdict("allow", "merge-zones: every changed path is in a direct-push zone")
    why = err or "; ".join(d.reasons[:4]) or "mode %s" % d.mode
    return _verdict("deny", "push to %s needs a PR and the owner's yes (%s)" % (base, why))


def _check_merge(args, cwd, env, actor):
    if "--auto" in args or "--admin" in args:
        return _verdict("deny", "auto/admin merge is not allowed in any zone")
    pos = [a for a in args if not a.startswith("-")]
    flags = [a for a in args if a.startswith("-")]
    ask = lambda why: _verdict("ask", "merge needs the owner's yes: " + why)  # noqa: E731
    if len(pos) != 1 or not re.fullmatch(r"[0-9]{1,9}", pos[0]) or sorted(flags) not in (["--squash"], ["-s"]):
        return ask("zone auto-merge only covers `gh pr merge <number> --squash`")
    number = int(pos[0])
    try:
        info = env.pr_info(cwd, number)
        base = env.default_branch(cwd)
        cfg, err = load_config(env.zone_text(cwd, base))
        checks = env.pr_checks_ok(cwd, number)
    except (EnvError, ValueError, KeyError, TypeError) as e:
        return ask("cannot verify the zone (%s)" % e)
    if info.get("state") != "OPEN" or info.get("isDraft") or info.get("isCrossRepository") or info.get("baseRefName") != base:
        return ask("PR is not an open, non-draft, same-repo PR into %s" % base)
    d = resolve(cfg, info["touched"], branch=info.get("headRefName"), actor=actor)
    if not may_merge(d):
        return ask(err or "; ".join(d.reasons[:4]) or "mode %s" % d.mode)
    if not checks:
        return ask("zone matches but checks are missing, pending or failing")
    return _verdict("allow", "merge-zones: PR %d is inside a zone and checks pass" % number)


def check_command(cmd, cwd, env, actor=None):
    """Return (decision, reason) for a Bash command, or None to leave it alone."""
    if not GATED.search(cmd):
        return None
    try:
        segs = _segments(cmd)
    except ValueError:
        return _verdict("ask", "cannot parse a command that mentions git push / gh pr merge")
    cmds = [s for s in segs if s]
    results, actions = [], []
    for seg in cmds:
        toks = list(seg)
        if any(re.search(r"[`$]", t) for t in toks) and GATED.search(" ".join(toks)):
            return _verdict("ask", "substitution inside a push/merge command")
        i = 0
        while i < len(toks) and re.match(r"^[A-Za-z_]\w*=", toks[i]):
            i += 1
        toks = toks[i:]
        if not toks:
            continue
        if toks[0] == "git":
            j, odd = 1, False
            while j < len(toks) and toks[j].startswith("-"):
                if toks[j] == "-C" and j + 1 < len(toks):
                    j += 2
                elif toks[j] in ("-c", "--git-dir", "--work-tree", "--namespace") and j + 1 < len(toks):
                    odd = True
                    j += 2
                else:
                    odd = True
                    j += 1
            if j < len(toks) and toks[j] == "push":
                if odd or j != 1:
                    results.append(_verdict("deny", "git options before push (-C, -c, ...) are not supported by the zone guard"))
                else:
                    results.append(_check_push(toks[2:], cwd, env, actor))
                actions.append("push")
        elif toks[0] == "gh" and toks[1:3] == ["pr", "merge"]:
            results.append(_check_merge(toks[3:], cwd, env, actor))
            actions.append("merge")
        elif toks[0] in WRAPPERS:
            results.append(_verdict("ask", "wrapped push/merge: run it directly so the zone guard can check it"))
            actions.append("wrap")
    pairs = [(r, a) for r, a in zip(results, actions) if r]
    results, actions = [r for r, _ in pairs], [a for _, a in pairs]
    if not results:
        return None
    for kind in ("deny", "ask"):
        for r in results:
            if r[0] == kind:
                return r
    if len(cmds) > 1:
        # An allow would also cover the other chained commands, and commits made
        # earlier in the chain do not exist yet when the diff is read.
        if any(a == "push" for _r, a in zip(results, actions)):
            return _verdict("deny", "run the push alone (not chained) so the zone guard sees the commits")
        return _verdict("ask", "chained command: run the merge alone to skip the prompt")
    return results[0]


MCP_WRITE = re.compile(r"^(merge_pull_request|push_files|create_or_update_file|delete_file)$")
API_WRITE = re.compile(r"\bgh\s+api\b[^\n;&|]*(/pulls/\d+/merge|/git/refs|/contents/)")


def decide(tool_name, tool_input, cwd, env=None, actor=None):
    """(decision, reason) or None."""
    env = env or Env()
    name = tool_name or ""
    if name.startswith("mcp__"):
        if MCP_WRITE.match(name.split("__")[-1]):
            return _verdict("ask", "merge-zones: GitHub write tools bypass the zone guard; use gh/git or ask the owner")
        return None
    if name == "Bash":
        cmd = (tool_input or {}).get("command", "") or ""
        if API_WRITE.search(cmd) and re.search(r"-X\s*(PUT|POST|PATCH|DELETE)|--method", cmd, re.I):
            return _verdict("deny", "merge-zones: use `gh pr merge --squash` / `git push` so the zone guard can check it")
        return check_command(cmd, cwd, env, actor)
    return None


def main():
    argv = sys.argv[1:]
    if argv[:1] in (["--check"], ["--permissions"]) and len(argv) == 2:
        try:
            with open(argv[1], encoding="utf-8") as f:
                cfg = parse_zone_file(f.read())
        except (OSError, ZoneError) as e:
            print("INVALID: %s" % e, file=sys.stderr)
            return 1
        print(json.dumps(permission_rules(cfg), indent=2) if argv[0] == "--permissions" else "OK")
        return 0
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    cwd = data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        res = decide(data.get("tool_name"), data.get("tool_input"), cwd, actor=os.environ.get("CLAUDE_ZONE_ACTOR"))
    except Exception as e:  # fail closed on any bug in a gated path
        res = ("ask", "merge-zones: guard error (%s)" % type(e).__name__) if GATED.search(
            json.dumps(data.get("tool_input") or {})) else None
    if res:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": res[0],
            "permissionDecisionReason": "zone guard: " + res[1],
        }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
