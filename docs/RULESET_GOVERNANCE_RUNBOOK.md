# Repository Ruleset Governance Runbook

This runbook documents how repository maintainers preview and apply `.github/rulesets/master-ci-gate.json` to `hirushasuhan/Project-HUGUR`, remove legacy branch protection rules, and provision or rotate the read-only `RULESET_AUDIT_TOKEN` secret used by `.github/workflows/ruleset-drift-audit.yml`.

## Governance Model and Safety Invariants

- **Versioned source of truth**: `.github/rulesets/master-ci-gate.json` defines the active branch ruleset covering `~DEFAULT_BRANCH`, `refs/heads/master`, and `refs/heads/build-stage` with `deletion`, `non_fast_forward`, `pull_request` (including `require_code_owner_review: true`, `dismiss_stale_reviews_on_push: true`, and `required_review_thread_resolution: true`), and strict `required_status_checks` (`ci-gate` and `Desktop CI Gate`).
- **No persistent CI admin write secrets**: Live ruleset mutations are executed interactively by a maintainer using a short-lived token (`Administration: Read and write`). Never store an admin write token as a GitHub Actions secret.
- **Read-only continuous drift audit**: `.github/workflows/ruleset-drift-audit.yml` runs with `permissions: contents: read` and authenticates to the GitHub REST API using `secrets.RULESET_AUDIT_TOKEN` (`Administration: Read-only` only).
- **Fail-closed auditing**: `tools/check_ruleset_drift.py` exits with code `1` when `RULESET_AUDIT_TOKEN` is missing, expired, or lacks permission, or when live rulesets drift or legacy branch protection is active on `master` or `build-stage`.

---

## 1. Dry-Run Preview

Create a short-lived fine-grained personal access token scoped to `hirushasuhan/Project-HUGUR` with **Administration: Read and write** (expiration: 1 day or shorter) and export it only in your interactive terminal session.

Run `tools/apply_ruleset.py` in default dry-run mode first. Dry-run never issues `POST`, `PUT`, or `DELETE` requests. When `--remove-legacy-protection` is passed without `--legacy-branch`, the tool inspects all explicit `refs/heads/*` branches in `.github/rulesets/master-ci-gate.json` (`master` and `build-stage`).

### PowerShell

```powershell
$env:GITHUB_TOKEN = "<short-lived-admin-token>"
python tools/apply_ruleset.py `
  --repo hirushasuhan/Project-HUGUR `
  --spec .github/rulesets/master-ci-gate.json `
  --remove-legacy-protection
```

### Bash

```bash
export GITHUB_TOKEN="<short-lived-admin-token>"
python3 tools/apply_ruleset.py \
  --repo hirushasuhan/Project-HUGUR \
  --spec .github/rulesets/master-ci-gate.json \
  --remove-legacy-protection
```

To target specific branches explicitly, pass repeatable `--legacy-branch` flags:

```bash
python3 tools/apply_ruleset.py \
  --repo hirushasuhan/Project-HUGUR \
  --spec .github/rulesets/master-ci-gate.json \
  --remove-legacy-protection \
  --legacy-branch master \
  --legacy-branch build-stage
```

Inspect the unified diff and planned actions (`Would create (POST)` / `Would update (PUT)` and `Would delete (DELETE)` for any active legacy branch protection).

---

## 2. Interactive Apply and Post-Apply Parity Check

Once the dry-run diff matches expectations, re-run with `--apply`. The tool applies the ruleset, deletes active legacy branch protection on the target branches, and immediately runs a read-only post-apply verification via `check_ruleset_drift.audit_rulesets()`. It exits with code `0` only if post-apply verification reports `PASS` with zero drift.

### PowerShell

```powershell
python tools/apply_ruleset.py `
  --repo hirushasuhan/Project-HUGUR `
  --spec .github/rulesets/master-ci-gate.json `
  --remove-legacy-protection `
  --apply
Remove-Item Env:GITHUB_TOKEN
```

### Bash

```bash
python3 tools/apply_ruleset.py \
  --repo hirushasuhan/Project-HUGUR \
  --spec .github/rulesets/master-ci-gate.json \
  --remove-legacy-protection \
  --apply
unset GITHUB_TOKEN
```

Revoke the short-lived write token in GitHub settings after confirming `- Post-apply verification: PASS`.

---

## 3. Provisioning `RULESET_AUDIT_TOKEN` (Read-Only)

Continuous drift checks require a dedicated read-only secret named `RULESET_AUDIT_TOKEN`:

1. Open GitHub **Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens -> Generate new token**.
2. Set **Token name** to `project-hugur-ruleset-audit-readonly`.
3. Set **Expiration** to **90 days** (maximum recommended cadence).
4. Under **Repository access**, select **Only select repositories** and choose `hirushasuhan/Project-HUGUR`.
5. Under **Repository permissions**, grant only:
   - **Administration**: `Read-only`
   - Leave all other permissions set to `No access`.
6. Generate the token and copy it once.
7. Open `hirushasuhan/Project-HUGUR` **Settings -> Secrets and variables -> Actions -> New repository secret**.
8. Set **Name** to `RULESET_AUDIT_TOKEN` and paste the token value.

### Local Verification With the Read-Only Token

Verify locally before triggering GitHub Actions:

```bash
export RULESET_AUDIT_TOKEN="<read-only-audit-token>"
python3 tools/check_ruleset_drift.py \
  --repo hirushasuhan/Project-HUGUR \
  --spec .github/rulesets/master-ci-gate.json \
  --legacy-branch master \
  --legacy-branch build-stage \
  --token-env RULESET_AUDIT_TOKEN
unset RULESET_AUDIT_TOKEN
```

Expected output includes `- **Status:** PASS` and exit code `0`.

---

## 4. Verifying Continuous Drift Audits in GitHub Actions

1. Navigate to **Actions -> Ruleset Drift Audit** (`.github/workflows/ruleset-drift-audit.yml`).
2. Click **Run workflow** (`workflow_dispatch`) against `master`.
3. Confirm the step **Verify Live GitHub Rulesets Match .github/rulesets/master-ci-gate.json** succeeds with exit code `0` and writes `- **Status:** PASS` to the job summary.
4. Confirm subsequent `push` runs on `master` and `build-stage` and daily `schedule` runs (`06:00 UTC`) continue to pass.

---

## 5. Rotation Cadence and Expired-Token Recovery

- **Token lifetime**: 90 days maximum.
- **Rotation cadence**: Rotate `RULESET_AUDIT_TOKEN` every **75 days** (15 days before expiry) to prevent scheduled audit interruptions.
- **Zero-downtime rotation steps**:
  1. Generate a new fine-grained PAT with the exact same scope (`hirushasuhan/Project-HUGUR`, `Administration: Read-only` only, 90-day expiry).
  2. Update the `RULESET_AUDIT_TOKEN` repository Actions secret with the new value.
  3. Trigger a `workflow_dispatch` run of **Ruleset Drift Audit** and confirm it passes.
  4. Revoke the previous fine-grained PAT in GitHub Developer settings.
- **If the token expires before rotation**:
  - `.github/workflows/ruleset-drift-audit.yml` will fail closed (HTTP `401` / exit code `1`) on `push` and daily `schedule` runs.
  - Follow the rotation steps above to mint a fresh read-only token, update `RULESET_AUDIT_TOKEN`, and re-run the workflow.
