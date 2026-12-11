# Merge zones (spec)

Status: proposed in platform PR (see CHANGELOG Unreleased). Decision record: D16.

The global rule is: PR for every change, merge only after the owner's yes. Some paths
are low risk (a daily job writes `stats/`), and their PRs pile up. A repo may declare
**zones** in `.claude/merge-zones.yml` where Claude merges or pushes without a yes.
Everything not listed keeps the global rule. The file is checked in; only the owner
edits it.

## 1. File format

```yaml
version: 1                      # must be 1
default: pr-owner-approval      # optional; the only allowed value
zones:
  - name: daily-stats           # required, unique
    paths: ["stats/**"]         # required, globs
    mode: auto-merge-pr         # required
    requires: [only-these-paths]  # optional
    branch: claude/job-search-tracker-csv-*   # optional
    actors: [scheduled-task:my-job]           # optional
never: ["cv/master-data.md", ".claude/**"]    # optional
```

Modes, loosest first:

| Mode | Meaning |
|---|---|
| `direct-push` | commit and `git push origin main`, no PR. Never force-push. |
| `auto-merge-pr` | PR required; Claude may `gh pr merge <n> --squash` without asking when checks pass. |
| `pr-owner-approval` | PR + owner yes in chat per PR (the default). |

Globs: `*` and `?` stay inside one path segment, `**` crosses segments (`a/**` is
everything under `a`, `**/x` is `x` at any depth), `[abc]` and `[!abc]` classes. A name
without wildcards also covers what is beneath it. Matching is case-sensitive for zones
and case-insensitive for `never`. `branch` globs: `*` matches anything including `/`.
`actors` are opaque ids compared with the env var `CLAUDE_ZONE_ACTOR`.
`requires: [only-these-paths]`: the whole change may touch only this zone's paths.

The parser accepts a small YAML subset: maps, block or `[a, b]` lists, scalars,
comments. Quote values starting with `* & ! | > @ %` or containing `: `.

## 2. Resolution

1. Changed paths = every path the change touches. A rename or delete counts the old
   and the new path. For a push: every path touched by any commit in
   `origin/main..src` plus the net diff. For a PR: the PR file list with
   `previous_filename`.
2. A path in `never` (or an invalid path: absolute, `..`, backslash, control
   character) is PR-owner-approval, whatever the zones say. `never` always wins.
3. Implicit `never`, cannot be removed: `.claude/merge-zones.*`,
   `.claude/settings*.json`, `.claude/hooks/**`. Only the owner changes the guard.
4. A zone is eligible for a change only if its `branch` matches (PR head branch, or
   the pushed ref), its `actors` contains the current actor, and, with
   `requires: [only-these-paths]`, every changed path is inside it.
5. A path's mode = the strictest mode among eligible zones that match it. No match =
   `pr-owner-approval`.
6. The change's mode = the strictest path mode. So mixed changes fall back to the
   strictest. A change qualifies for a push only at `direct-push`, for a squash merge
   at `auto-merge-pr` or `direct-push`.
7. Fail closed. No file on `origin/main`, a parse error, an unknown key or mode, a bad
   glob, an empty change, or any git/gh error gives `pr-owner-approval`. The file is
   read from `origin/<default branch>` (fetched first), never from the working tree
   or the PR, so a change cannot widen its own zones.

Forbidden in every zone, enforced by `platform-guard.py` and the zone guard:
`--admin`, `--auto`, force-push (also `+ref`), `--no-verify`, bypassing branch
protection, deleting repos/branches/tags, changing visibility. The auto path also
refuses `--delete-branch`; turn on the repo setting "Automatically delete head
branches" instead (owner ask).

## 3. Enforcement

`claude-global/hooks/platform-zone-guard.py`, PreToolUse on Bash, synced to every
consumer next to `platform-guard.py`.

- `git push [origin] <ref>` to the default branch: allow when the change resolves to
  `direct-push`; otherwise **deny** with the reason. Unsafe forms (`--all`, `--mirror`,
  `+ref`, delete refspec, other remote, several refspecs, `git -c ...`) are denied. A
  push chained after other commands is denied (the commits do not exist yet when the
  hook runs, and an allow would cover the whole line).
- `gh pr merge <n> --squash`: allow when the PR is open, not a draft, same-repo, into
  the default branch, resolves to `auto-merge-pr` or looser, and all checks pass (at
  least one check must exist). Otherwise **ask**, not deny, so the owner's yes in chat
  still works. `--auto`/`--admin` are denied. Other forms (`--merge`, `--rebase`,
  `--delete-branch`, no number) ask.
- `gh api` writes to `pulls/N/merge`, `git/refs`, `contents`, and GitHub MCP write
  tools (`merge_pull_request`, `push_files`, ...) bypass the check: denied or asked.
- Every other command: no output, normal permission flow.
- CLI: `--check FILE` lints a zone file; `--permissions FILE` prints the matching
  `permissions.allow` rules.

Permission rules in the repo's `.claude/settings.json` let the auto-mode classifier
accept what the guard allows. Emit them with `--permissions`: only
`Bash(gh pr merge * --squash)` when a zone merges, `Bash(git push origin main)` only when
a `direct-push` zone exists. The patterns cannot see paths, so they are as wide as the
command; the guard supplies the path check and downgrades everything else to ask/deny.
Never add `--admin`, `--auto`, `--force` or `--delete-branch` rules.

Not covered: commands wrapped in `bash -c`, `xargs`, scripts, or tools other than Bash
and the listed MCP names. Wrapped ones ask; the rest still meets the normal permission
flow and branch protection.

### Branch protection (owner, not applied here)

If `main` is protected with "require a pull request", `direct-push` cannot work and
`auto-merge-pr` needs: required checks that Claude's PRs satisfy, no required
reviewer (or the owner's review would be required), and the Claude identity allowed to
merge. A path-limited bypass actor does not exist in classic protection; use a
**ruleset** with a bypass list for the Claude identity (`pull request` bypass only,
not `always`) and keep `.claude/**`, `.github/**` under CODEOWNERS review. Do not
change repo settings without an owner ask.

## 4. Actor identity (scheduled tasks)

The hook cannot learn a session id. Options, strongest first: (1) env var
`CLAUDE_ZONE_ACTOR` set in the scheduled task's environment (the hook process
inherits it; a Bash command cannot change it); (2) the branch name pattern in the zone
(`branch:`), which is what the pilot uses; (3) the `gh` login. `actors` is optional and
a zone with `actors` never matches when the variable is unset. Not verified: whether
Claude scheduled tasks can set env vars. Until then use `branch`.
