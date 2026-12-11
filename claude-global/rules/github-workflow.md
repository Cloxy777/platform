# GitHub workflow (global)

Default, unless the repo's `.claude/merge-zones.yml` allows more (spec:
https://github.com/Cloxy777/platform/blob/main/docs/merge-zones.md):

- Work on a `claude/<topic>` branch. Never commit to `main` directly.
- Every change goes through a pull request. Report the PR link and CI status.
- Merge only after the owner says yes in chat for that specific PR. One yes
  covers one PR, not later ones. Use `gh pr merge <n> --squash --delete-branch`.

Merge zones (per repo, `.claude/merge-zones.yml`, owner-edited only):

- A zone lets you skip the owner yes for the paths it lists, nothing else.
  `auto-merge-pr`: open the PR, then `gh pr merge <n> --squash` (no
  `--delete-branch`) once checks pass. `direct-push`: `git push origin main`
  as its own command, never chained after a commit.
- The zone guard hook checks every changed path (renames and deletes count both
  paths) against the file on `origin/main`. Mixed changes take the strictest mode.
  `never` paths, a missing file or an invalid file mean PR + owner yes.
- Run `git push` / `gh pr merge` plain so the guard can read them. If it asks or
  denies, that change needs the owner's yes: do not look for a way around it.
- Never edit `.claude/merge-zones.yml`, `.claude/settings*.json` or
  `.claude/hooks/` without the owner's yes on that PR; no zone covers them.

Always, in every zone:

- Never use `--auto` or `--admin` merge, never force-push, never `--no-verify`,
  never bypass branch protection.
- Never delete a repo, branch or tag, change repo visibility, or create an
  account or token without an explicit ask in chat.
- End commit messages with the `Co-Authored-By` line and PR bodies with the
  Claude Code line, exactly as configured for the session.
- Update the docs in the same PR whenever a change affects other repos.
