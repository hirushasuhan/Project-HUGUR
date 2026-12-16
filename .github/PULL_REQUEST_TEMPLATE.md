## Summary

Describe what this pull request changes and why. Reference any related issue (`Closes #...`).

## Subsystem(s) Modified

- [ ] Desktop Shell / UI (`desktop/`)
- [ ] Rust Policy Core (`core/`)
- [ ] Python Engine / Agents (`research/`)
- [ ] Packaging / Installer / Tooling (`packaging/`, `tools/`)
- [ ] Documentation / Threat Model (`docs/`)

## Mandatory Engineering & Security Checklist (`AGENTS.md`)

- [ ] Updated [docs/TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md), [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md), and [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) with matching header sync dates (`YYYY-MM-DD`) if any boundary, route, or capability changed (enforced by CI via `python tools/check_threat_model_sync.py --base origin/main`). For non-boundary refactors in sensitive files, add `Threat-Model-Exempt: <reason>` to this PR description (optionally with the `threat-model-exempt` label).
- [ ] Added negative-control unit test(s) for any new security guard, parser bound, or failure mode.
- [ ] Updated both Python and Rust implementations + `research/conformance/*.json` if shared policy logic changed.
- [ ] Confirmed no secrets, API keys, or machine-specific local paths (`C:\Users\...`) are included.
- [ ] Kept documentation professional and free of emojis.

## Verification Results

### Enforced CI Merge Gates (`Windows CI` / `ci-gate` and `Desktop CI` / `Desktop CI Gate`)

- [ ] PR branch is up to date with `master` or `build-stage` (strict ruleset requirement).
- [ ] `ci-gate` passed on the latest head commit, confirming `success` across required upstream jobs (`python-research`, `rust-core`, `linux-portability`, `packaging-ci`, `python-lint`, `trust-root-guard`, and `threat-model-sync`).
- [ ] `Desktop CI Gate` passed on the latest head commit (verifying `desktop-build`, `desktop-checks`, and `desktop-frontend-and-config` when desktop paths change, or passing automatically when desktop jobs are skipped for non-desktop changes).
- [ ] Code owner approval obtained if this PR modifies any path listed in `.github/CODEOWNERS` (new pushes dismiss stale reviews).

### Local Verification (Supplementary)

Paste the commands executed after your final edit and their observed results:

```powershell
# python tools/check_threat_model_sync.py --base origin/main
# python tools/check_secrets.py
# python -m unittest discover -s research/tests -p "test_claims.py" -v
# python -m unittest discover -s research/tests -v
# cd core; cargo fmt --all --check; cargo clippy --all-targets -- -D warnings -A clippy::needless_bool; cargo test
```
