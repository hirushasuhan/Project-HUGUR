# Repository Ruleset Governance Runbook

This runbook documents how repository maintainers preview and apply `.github/rulesets/master-ci-gate.json` to `hirushasuhan/Project-HUGUR`, remove legacy branch protection rules, and provision or rotate the read-only GitHub App credentials (`vars.RULESET_AUDIT_APP_ID` and `secrets.RULESET_AUDIT_APP_PRIVATE_KEY`) used by `.github/workflows/ruleset-drift-audit.yml`.

## Governance Model and Safety Invariants

- **Versioned source of truth**: `.github/rulesets/master-ci-gate.json` defines the active branch ruleset covering `~DEFAULT_BRANCH`, `refs/heads/master`, and `refs/heads/build-stage` with `deletion`, `non_fast_forward`, `pull_request` (including `require_code_owner_review: true`, `dismiss_stale_reviews_on_push: true`, and `required_review_thread_resolution: true`), and strict `required_status_checks` (`ci-gate` and `Desktop CI Gate`).
- **No persistent CI admin write secrets**: Live ruleset mutations are executed interactively by a maintainer using a short-lived token (`Administration: Read and write`). Never store an admin write token as a GitHub Actions secret.
- **Read-only continuous drift audit**: `.github/workflows/ruleset-drift-audit.yml` runs with `permissions: contents: read` and mints a short-lived (1-hour) GitHub App installation token via a commit-SHA-pinned `actions/create-github-app-token` step using `vars.RULESET_AUDIT_APP_ID` and `secrets.RULESET_AUDIT_APP_PRIVATE_KEY` (`Administration: Read-only` only), passing the minted token through `RULESET_AUDIT_TOKEN`.
- **Fail-closed auditing**: `tools/check_ruleset_drift.py` exits with code `1` when `RULESET_AUDIT_TOKEN` is empty, expired, or lacks `Administration: Read-only` permission (including HTTP `401`, HTTP `403`, or omitted `bypass_actors` payloads), or when live rulesets drift or legacy branch protection is active on `master` or `build-stage`.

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

## 3. Provisioning the Read-Only Ruleset Audit GitHub App

Continuous drift checks mint short-lived (1-hour) installation tokens from a dedicated, read-only GitHub App rather than a 90-day personal access token.

### Register and Install the GitHub App

1. Open GitHub **Settings -> Developer settings -> GitHub Apps -> New GitHub App**.
2. Set **GitHub App name** to `project-hugur-ruleset-audit` (or another unique repository-scoped name) and set **Homepage URL** to `https://github.com/hirushasuhan/Project-HUGUR`.
3. Under **Webhook**, uncheck **Active** (the auditor does not receive webhooks).
4. Under **Permissions -> Repository permissions**, grant only:
   - **Administration**: `Read-only` (required to read repository rulesets, `bypass_actors`, and legacy branch protection).
   - Leave all other repository permissions (`Contents`, `Workflows`, `Pull requests`, etc.) and all account permissions set to `No access`. Never grant write permissions.
5. Under **Where can this GitHub App be installed?**, select **Only on this account**.
6. Click **Create GitHub App** and record the numeric **App ID** shown at the top of the App settings page.
7. Under **Private keys**, click **Generate a private key** to download the `.pem` file.
8. Open **Install App** in the left sidebar, choose your account, select **Only select repositories**, and select `hirushasuhan/Project-HUGUR` exclusively.

### Store Repository Variable and Secret

1. Open `hirushasuhan/Project-HUGUR` **Settings -> Secrets and variables -> Actions**.
2. Under the **Variables** tab, click **New repository variable**:
   - **Name**: `RULESET_AUDIT_APP_ID`
   - **Value**: the numeric GitHub App ID from step 6 above.
3. Under the **Secrets** tab, click **New repository secret**:
   - **Name**: `RULESET_AUDIT_APP_PRIVATE_KEY`
   - **Secret**: the full PEM contents of the downloaded private key file.
4. Securely delete the downloaded `.pem` file from your local workstation after saving the secret.

### Local Verification With a Read-Only Token

`tools/check_ruleset_drift.py` remains strictly read-only and credential-agnostic. For ad-hoc local verification, export a short-lived read-only token (with `Administration: Read-only`) in `RULESET_AUDIT_TOKEN`:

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
3. Confirm the step **Mint Read-Only GitHub App Token** succeeds and scopes the minted token to `permission-administration: read`.
4. Confirm the step **Verify Live GitHub Rulesets Match .github/rulesets/master-ci-gate.json** succeeds with exit code `0`, verifies `bypass_actors` on the live ruleset and absent legacy branch protection on `master` and `build-stage`, and writes `- **Status:** PASS` to `GITHUB_STEP_SUMMARY`.
5. Confirm subsequent `push` runs on `master` and `build-stage` and daily `schedule` runs (`06:00 UTC`) continue to pass without manual token rotation.

---

## 5. Private Key Rotation and Failure Recovery

- **Installation token lifetime**: Minted installation tokens expire automatically after 1 hour and are revoked at job completion by `actions/create-github-app-token`, avoiding 90-day PAT expiry outages.
- **Recommended private key rotation cadence**: Rotate the GitHub App private key annually or immediately upon suspected exposure.
- **Zero-downtime private key rotation steps**:
  1. Open the GitHub App settings page (**Settings -> Developer settings -> GitHub Apps -> `project-hugur-ruleset-audit`**).
  2. Under **Private keys**, click **Generate a private key** (GitHub Apps support multiple active private keys simultaneously).
  3. Update `secrets.RULESET_AUDIT_APP_PRIVATE_KEY` on `hirushasuhan/Project-HUGUR` with the new `.pem` contents.
  4. Trigger a `workflow_dispatch` run of **Ruleset Drift Audit** against `master` and confirm `- **Status:** PASS`.
  5. Delete the previous private key from the GitHub App settings page and delete the local `.pem` file.
- **Diagnosing fail-closed CI errors**:
  - **Empty credentials (`ruleset-drift-audit missing token`)**: Confirm `vars.RULESET_AUDIT_APP_ID` is set under Actions **Variables** and `secrets.RULESET_AUDIT_APP_PRIVATE_KEY` is set under Actions **Secrets**.
  - **HTTP `401` (`ruleset-drift-audit auth error (HTTP 401)`)**: The minted token or private key was rejected or revoked. Re-verify `vars.RULESET_AUDIT_APP_ID` and rotate `secrets.RULESET_AUDIT_APP_PRIVATE_KEY`.
  - **HTTP `403` (`ruleset-drift-audit permission error (HTTP 403)`)**: Confirm the GitHub App is installed on `hirushasuhan/Project-HUGUR` with `Administration: Read-only` permission.
  - **Omitted `bypass_actors` payload**: GitHub omits `bypass_actors` from ruleset responses when the token lacks `Administration: Read-only`. Confirm the App has `Administration: Read-only` and that the repository installation approved the updated permission.
