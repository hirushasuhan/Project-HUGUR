# Stitch Loop PR review snapshot

The existing Stitch Loop workspace `533bd69c-848b-46c9-a532-6daf30067a80` already has the **Safeguard pull request merges** Loop. `tools/stitch_pr_review_sync.py` adds a rolling GitHub review snapshot to that workspace. The Loop can use it to suggest which open PRs need review, while GitHub remains the source of truth for current heads, diffs, approvals, and CI.

## Data sent

The snapshot includes open PR numbers, head commit IDs, draft and mergeability state, change counts, Windows/Desktop CI conclusions and run IDs, and counts of shared changed files. It omits PR titles and bodies, comments, patches, raw logs, file paths, credentials, and local user data. File overlap alone does not establish that two PRs solve the same issue. A sample is limited to 100 open PRs, 100 files per PR, and 100 overlap pairs; truncation flags are included.

## Run locally

Use Node 20 or later and `@google/stitch` 0.14.1. The CLI must be signed in, and Git must have a GitHub credential or `GITHUB_TOKEN` must be set. Do not place either credential in this repository.

```powershell
stitch --version
stitch status --json
stitch create context --schema
python tools/stitch_pr_review_sync.py --dry-run
python tools/stitch_pr_review_sync.py
python tools/stitch_pr_review_sync.py --generate-insights
```

The live command validates a dry-run first, then creates contexts on its first run and edits them on later runs. `--generate-insights` also validates and requests suggestions from the existing PR review Loop. Open PRs are split into groups of 20 to stay within Windows CLI argument limits. The script passes the workspace ID explicitly, so it also works in a checkout without a local `.stitch.json`.

On Windows, run `tools/register_stitch_pr_review_task.ps1` to register a 09:30 local-time daily task for the signed-in user. It uses that user's existing Stitch OAuth and GitHub credential. The task runs when that user is logged in; `StartWhenAvailable` catches a missed run after sign-in. Run the registration script again from the final checkout after moving or merging the branch so the task points to the final path. If you enable the GitHub Actions secret below, disable the local task with `Disable-ScheduledTask -TaskName 'HUGUR Stitch PR Review Sync'` to avoid duplicate daily insight requests.

## Scheduled GitHub Actions sync

`.github/workflows/stitch-pr-review-sync.yml` runs daily at 04:00 UTC and on manual dispatch. Set a repository Actions secret named `STITCH_API_KEY` before expecting live sync. The workflow skips the upload when the secret is absent. Its `GITHUB_TOKEN` has read-only `actions`, `contents`, and `pull-requests` permissions. It runs the privacy tests, installs the pinned Stitch CLI, enables Loop on the fresh runner, sends data, then requests suggestions from the existing **Safeguard pull request merges** Loop (`FIQQU6jQ5KU`).

The script does not approve, merge, close, or comment on PRs. Recheck live GitHub state and required local tests before any integration decision. The 48-hour context expiry limits stale data if scheduled sync stops or the number of batches decreases.
