# Merge zones: proposed zone files per repo

Proposals only. Nothing here is applied. The owner reviews each repo's file and opens
(or asks for) the PR that adds it. Written without reading every job, so each has the
open questions that decide it. `default: pr-owner-approval` and `version: 1` are
implied in every file. Do not sync a repo to the zone-guard tag before its zone file
is on `main`: the guard turns plain `gh pr merge --squash` into an owner prompt.

| Repo | Proposal | Why |
|---|---|---|
| career-hub | pilot, see below | daily stats job |
| investment-framework | zone for routine output | Routine 2 merges its own PR |
| ua-carry-trade | no zones | state files drive money decisions |
| automation-framework | no zones | booking bot, Worker deploys |
| life-sport | one auto-merge zone | session log |
| life-health, life-car, life-context | no zones | health/records/restrictions |
| life-gateway, template-domain | no zones | merge to main deploys a Worker |
| trading-framework | no zones | no CI, EA code |
| game-scripts | optional direct-push | private scripts, no CI |
| platform | no zones | public, released tags |

## career-hub (pilot)
```yaml
version: 1
default: pr-owner-approval
zones:
  - name: daily-stats
    paths: ["stats/**"]
    mode: auto-merge-pr
    requires: [only-these-paths]
    branch: claude/job-search-tracker-csv-*
never:
  - "cv/master-data.md"
  - "cv/current-contract-terms.md"
  - "source-archive/**"
  - ".claude/**"
```
`.github/**` and env files are not in the owner's list; add them (cheap, no downside).

## investment-framework
```yaml
version: 1
zones:
  - name: routine-snapshots
    paths: ["portfolio/snapshots/**", "portfolio/performance/**"]
    mode: auto-merge-pr
    requires: [only-these-paths]
    branch: claude/*
never:
  - "portfolio/holdings.md"
  - "portfolio/accounts.md"
  - "portfolio/override-log.md"
  - "framework/**"
  - "decisions/**"
  - "routines/**"
  - "worker/**"
  - ".github/**"
  - ".claude/**"
  - "**/*.env*"
```
Open: which paths do Routines 2/7/8 actually write? (decision 2026-11-25 says direct
merge, no auto-merge.) Routine 2 merges its own PR today; without a zone covering what
it writes, the guard asks and a Routine has nobody to answer. No broker tool is ever
affected.

## ua-carry-trade
```yaml
version: 1
never: ["state/**", "tracker/**", "worker/**", ".github/**", ".claude/**", "**/*.env*"]
```
Open: does any job open PRs? (no `git push` found in its workflows).

## automation-framework
```yaml
version: 1
never: ["webhook/**", "data/**", ".github/**", ".claude/**", "**/*.env*"]
```
`reports/**` is pushed by Actions directly, not by Claude; no zone needed.

## life-sport
```yaml
version: 1
zones:
  - name: session-log
    paths: ["data/sessions/**"]
    mode: auto-merge-pr
    requires: [only-these-paths]
    branch: claude/*
never: ["data/health/**", "worker/**", ".github/**", ".claude/**", "**/*.env*"]
```
Open: is `data/sessions` free of health data? `worker/status.json` changes together with a
record, so mixed PRs stay owner-approved.

## life-health, life-car, life-context
```yaml
version: 1
never: ["**/*.env*", ".github/**", ".claude/**"]
```
(life-health privacy `minimal`; life-context holds `restrictions.md`.)

## life-gateway, template-domain
```yaml
version: 1
never: ["wrangler.toml", "registry*.json", "src/**", ".github/**", ".claude/**", "**/*.env*"]
```
Merging to `main` deploys to Cloudflare.

## trading-framework
```yaml
version: 1
never: ["mql5/**", "strategies/**", ".claude/**", "**/*.env*"]
```
No CI and no platform sync yet: `auto-merge-pr` cannot qualify without a check.

## game-scripts (optional)
```yaml
version: 1
zones:
  - name: scripts
    paths: ["**/*.ahk", "**/*.md"]
    mode: direct-push
never: [".claude/**", "**/*.env*"]
```
Not synced to claude-global yet; no CI. Owner decides if even this is wanted.

## platform
```yaml
version: 1
never: ["claude-global/**", ".github/**", "packages/**", "py/**", "docs/decisions.md", "CHANGELOG.md"]
```
Public repo with released tags: keep PR + owner yes.
