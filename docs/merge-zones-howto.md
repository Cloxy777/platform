# Merge zones: how-to (one page)

Spec: [merge-zones.md](merge-zones.md). Owner only; Claude never edits zone files.

**Add zones to a repo**
1. Copy `claude-global/merge-zones.example.yml` to `.claude/merge-zones.yml`.
2. Keep only zones you want. Be narrow: one folder, one branch pattern, and
   `requires: [only-these-paths]` for anything written by a job. Put secrets, CV or
   money files, `.github/**` and `.claude/**` under `never`.
3. Lint: `python claude-global/hooks/platform-zone-guard.py --check .claude/merge-zones.yml`.
4. Print the permission rules: `... --permissions .claude/merge-zones.yml`; paste them
   into `.claude/settings.json` under `permissions.allow`.
5. Sync the consumer to a platform tag that has the zone guard
   (`python claude-global/sync.py <repo> --tag <tag>`). This adds the hook and its
   settings entry. Until the repo is synced, zones do nothing.
6. One PR with the zone file, the rules and the sync. It touches `.claude/**`, so it
   needs your yes. The zones take effect once it is on `main` (the guard reads
   `origin/main`).

**Pick a mode**
- `auto-merge-pr` for job output with CI (needs at least one passing check).
- `direct-push` only for notes where an audit trail and CI add nothing. Prefer
  `auto-merge-pr`; it costs one PR and keeps history reviewable.
- Everything else: leave it out.

**Check one change by hand**: `git diff --name-only origin/main...HEAD`, then compare
with your globs. Rename or delete: both paths count. If any path is outside, the
whole change is PR + owner yes.

**When Claude is asked or denied**: the reason is in the hook message (no zone, branch
mismatch, path in `never`, checks pending, invalid file). Fix the cause or say yes in
chat; do not widen zones from inside the same PR (the guard ignores the PR's version).

**Branch protection**: see spec section 3. Do not change it unless you decide to.

**Scheduled tasks**: use `branch:` in the zone (task creates `claude/<job>-*`
branches). `actors:` also works if the task sets env var `CLAUDE_ZONE_ACTOR`.

**Rollback**: delete the zone file (everything returns to PR + owner yes) or remove
the hook entry from `.claude/settings.json`.
