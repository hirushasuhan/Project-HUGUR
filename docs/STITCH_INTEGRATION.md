# Stitch integration pilot

This workflow is a conservative integration gate, not a replacement for human
review or the Codex code and security reviewers. It operates only from the
trusted master workflow and only on open non-draft PRs by
`google-labs-stitch[bot]` with a head branch in this repository. Initially only
small plain-text modifications to README.md and docs/ROADMAP.md are eligible.
Runtime, UI, release, CI and security changes must follow normal owner review.

## Setup (owner only)

1. Merge the workflow PR through existing required CI and independent approval.
2. Create a GitHub Actions environment named `stitch-integration` with its
   deployment branch policy restricted to the exact `master` branch only.
   Verify the restriction before adding any credentials. A repository-wide
   secret is not suitable because Stitch pushes same-repository branches.
3. Create an expiring fine-grained GitHub token restricted to Project-HUGUR
   with Administration (read), Actions (read), Checks (read), Commit statuses
   (read), Contents (read), Metadata (read), Pull requests (read), and Issues
   (read). Add it as an environment secret
   `HUGUR_STITCH_MERGE_TOKEN`. Do not put a token in a PR, log, or chat.
4. Leave the repository Actions variable `HUGUR_STITCH_AUTOMERGE_ENABLED` unset
   or false. Run Stitch Integration Pilot manually from master and inspect the
   logs. Without a configured token the workflow takes no merge action.
5. Only after a successful dry-run with a genuinely eligible PR, replace the
   read-only token with an expiring repository-scoped token that grants Contents
   read/write in addition to the read permissions above. Never grant
   Administration write or branch bypass. Set the variable to true if you want
   the hourly workflow to merge eligible PRs. To stop it, unset the variable or
   revoke the token.

The token must be stored in the protected master-only environment, not as a
repository secret. It is accessed only by the trusted integration step; the workflow does
not check out PR code. It never approves, rewrites, closes or pre-arms a PR.
The existing required human approval remains in force. The merge API call
includes the reviewed head SHA and GitHub enforces branch protection. A
repository-scoped user token rather than the default Actions token is used for
merging so ordinary master push workflows can run.

## Gates and limitations

- Verify strict, admin-enforced branch protection, stale approval dismissal,
  conversation resolution, no force pushes/deletions and pinned required checks.
- Require a current master snapshot, a clean up-to-date head, a bounded complete
  diff in the documentation allowlist, no overlapping open PR and explicit
  latest-commit independent human approval.
- Require completed native Codex code and security reviews for the exact head,
  with affirmative clean evidence. The observed Codex summary/receipt format
  is not a documented stable API; unknown or ambiguous formats fail closed.
  Clean findings do not establish an absence of vulnerabilities.
- Verify all configured status checks and the current head/base Windows and
  Desktop Actions runs and applicable jobs. Conditional release preflight and
  Desktop implementation jobs can legitimately be skipped for documentation.
  Missing, failed, cancelled, or pending required checks hold the PR.
- Only one squash merge per run; recheck head, base, protection and CI before
  the merge. GitHub protection is authoritative if a race occurs. The workflow
  logs the head, resulting merge SHA and refreshed master SHA.

The current pilot deliberately leaves most existing Stitch PRs for manual
integration, including the owner draft integration branch. Some GitHub events
may not expose exact candidate check or workflow metadata; such PRs are held.
Before expanding the allowlist, review the trust model, add negative controls,
and verify the behavior in a real dry run. Do not weaken existing protections
to make a held PR eligible.

Offline guard tests:
`python -m unittest discover -s tools -p test_stitch_auto_merge.py -v`.
These are not a live end-to-end merge test.
