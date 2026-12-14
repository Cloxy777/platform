# Decisions

Numbered, newest last. Each entry: decision, why, consequence. Add new entries
at the bottom; never rewrite history, supersede instead.

## D1 - One public `platform` mono-repo (2026-11-26)

Instead of four repos (core, claude, mcp, template). A solo maintainer with ~10
repos and ~500 lines of shareable code does not benefit from four release
streams. Path-prefixed tags give independent versions inside one repo:
`v<semver>` (workflows), `telegram-kit-v<semver>`, `py-v<semver>`. The repo is
public with zero data so private repos consume it with no token. `template-domain`
may become a separate GitHub *template* repo later (it must be one to be a
template); everything else stays here.

## D2 - JS kit is vendored, not installed (2026-11-27)

npm cannot install a subdirectory of a git repo, and publishing to npm adds an
account, a token and a release pipeline for ~100 lines. So consumers copy
`packages/telegram-kit/src/index.js` to `src/vendor/telegram-kit.js` with a
header naming the source tag. Drift is guarded by a header test plus a local
byte comparison. Revisit if there are more than ~3 JS consumers or the kit
grows: then publish to the public npm registry from Actions.

## D3 - Python is a git-tag pin (2026-11-27)

`platform-notify @ git+https://github.com/Cloxy777/platform@py-vX#subdirectory=py`
in `requirements.txt`. pip supports subdirectories, so no copy is needed.
Consequence: every runner needs github.com reachable at install time
(Routine environments included) and installs are not cached across tag bumps.

## D4 - `firstSeen` fails open (2026-11-27)

A dropped real command is worse than a duplicate reply. If KV errors or the
update has no `update_id`, the update is processed. Dedup is best-effort, not
exactly-once.

## D5 - Compatibility shims over call-site rewrites (2026-11-27)

`automation-framework/scripts/notify_telegram.py` and the Worker's
`sendMessage`/`answerCallbackQuery`/`editMessage*` helpers keep their old
signatures and delegate to the kit. The production bot has ~1500 lines; touching
every call site adds risk for no gain. New code should call the kit directly.

## D6 - Parity-first migration of production code (2026-11-27)

Before changing the booking Worker, handler-level tests were written against the
old code and had to pass unchanged on the new code (17 tests), then new
behaviour (dedup) got its own tests. Use this pattern for any migration of a
production surface.

## D7 - `investment-framework` is private; merge is a direct squash (2026-11-25/26)

The repo exposed a broker account id and holdings. Auto-merge was removed from
all commands and Routine prompts because it is unavailable on free private
repos; Routines now squash-merge directly. Recorded in that repo's `decisions/`.

## D8 - Branch protection is not relied on (2026-11-24)

Unavailable on free private repos (HTTP 403). Safety comes from process: `claude/*`
branches, PRs, merge only on the owner's yes, CI, fine-grained tokens,
single-use callbacks (when built).

## D9 - Bot topology is per-domain today; grouping is a gateway concern (2026-11-24, refined 2026-11-27)

Bots are separate per domain and stay so until a gateway exists. The owner's
stated goal is flexible grouping (one bot for a batch of projects, or one bot per
project). That is a configuration problem solved by a gateway with a routing
table, not by sharing tokens between repos. See design.md section 2.

## D10 - Global vs project Claude assets are layered (2026-11-27)

Rules that are true everywhere (GitHub workflow, secret handling, "never invent
data", no broker orders) live in `platform` and reach repos through a plugin or
an import, never copy-paste. Domain behaviour (how investment actions are
decided) stays in the domain repo's `CLAUDE.md`/`.claude/`. See design.md
section 3. **Not built yet.**

## D11 - No MCP server for now (2026-11-24)

No custom MCP server exists in any repo and nothing needs one. Add only when a
concrete need appears.

## D12 - Booking dispatch suspension is intentional

The booking Worker's automatic dispatch of new bookings was suspended on
2026-10-23 by the owner (commit 4d6d4ce in `automation-framework`). Do not
re-enable without the owner's explicit request; reminders, auto-cancel and the
digest keep running.

## D13 - Global Claude assets ship as generated repo files, not a plugin (2026-11-27)

Docs check plus live Routine tests (design.md 3.3): a plugin cannot carry
always-on rules, repo-declared marketplaces are not loaded in cloud sessions,
while committed `CLAUDE.md` `@` imports, `.claude/rules` and a committed
`PreToolUse` hook all work in Routines. So `claude-global/sync.py` renders rules,
the guard hook and the hook wiring into each consumer as committed files, pinned
by a platform tag and checked by `check-claude-sync.yml`. This supersedes the
"plugin or import" wording in D10. A plugin remains optional for local use.
Consequences: global edits reach a repo only through a sync PR (that is the
review point); the guard hook enforces only the must-never rules, everything
else is advisory text. Merge consent stays a rule, not a hook, so Routine 2's
own squash-merge keeps working. Verified 2026-11-27 in a Routine on `ua-carry-trade` (pilot, v0.2.0): the
shipped command with `$CLAUDE_PROJECT_DIR` ran, blocked `echo $<SECRET_VAR>`,
allowed a harmless command, and the generated rule was in context.

## D14 - life-context reaches cloud sessions as a pinned read-only mirror (2026-11-27)

Cloud sessions check out one repo, so `../life-context/...` reads fail there. Options
were a mirror, merging the four repos, or submodules; the owner chose the mirror.
`context-sync/sync.py` copies the needed files into `context/` of each consumer with a
banner, a pinned source commit and a hash manifest; `check-context-sync.yml` fails on
hand edits. Upstream freshness is checked locally (`--check --source`), because CI
cannot read the private life-context repo. Canonical edits and the cross-repo write
rules stay in life-context (local sessions only). Cloud sessions treat `context/` as
read-only and never write restrictions.

## D15 - Health, sport and car domains are status-only (2026-11-27)

Their records are free-form markdown, so parsing them is fragile and, for health,
would read sensitive text. Each repo keeps a tiny hand-maintained `status.json`
(`counters` and `due` dates, nothing else) that Claude updates whenever it updates the
record. `telegram-kit/status-domain` lints it (label charset, integer counters, ISO
dates, no other keys, lint messages never echo values) and serves the contract handlers
from it, so the same code runs privacy `minimal` (health) and normal domains. Each
repo's CI lints its own `status.json`. Staleness shows as `status age days` and a
`status: stale` line.

## D16 - Per-repo merge zones, enforced by a hook (2026-12-11)

The global rule (PR for everything, merge on the owner's yes) is right for most files
and wrong for job output such as career-hub `stats/`, whose PRs the auto-mode
classifier blocks. Each repo may declare zones in `.claude/merge-zones.yml`
(docs/merge-zones.md). Choices: the zone file is read from `origin/main`, never from the
change itself; a missing or invalid file means the global rule; `never` and an implicit
never for the zone file and the guard files beat every zone; non-zone merges **ask**
(owner yes still works) while non-zone pushes to main **deny**; the file is a small
YAML subset parsed by stdlib code because platform stays dependency-free. Consumers get
the guard via `sync.py` at the next tag; zones only exist where the owner commits a file.

## D17 - The Telegram user account is its own trust tier; policy stays private (2026-12-14)

telegram-mcp logs in as the owner's personal account, so its session string is full-account
authority, unlike the bots (life-gateway, invest-bot, carry), which only reach chats they
joined. Decisions: (1) one user-scope registration that points at a platform launcher,
not per-repo `.mcp.json`, so the gate is not editable from the project it gates;
(2) default zero access, enforced per process through the server's own environment
(`TELEGRAM_EXPOSED_TOOLS=none+list_accounts`, `TELEGRAM_ALLOWED_CHAT_IDS=0`; blank would mean
unrestricted); (3) every error fails closed by not starting the server; (4) the policy file
holds chat ids, so it lives privately beside `INTEGRATION-REGISTRY.md` and this repo keeps
only schema, launcher, validator, docs and a fake-id example; (5) read-only chat-scoped
tools by default, send only by explicit per-project `extra_tools`, delete and admin never.
Limits accepted: the gate does not stop a session that can run shell (it can read the user
env vars); one string shared by several server processes is guarded by the server's shared
lock but its update state is not persisted. Details: docs/telegram-user-account.md.
