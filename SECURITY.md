# Security Policy

**HUGUR AI** (`Project-HUGUR`) is engineered around verifiable *defense in depth* across process boundaries, local loopback IPC, network ingestion, sandboxed code execution, and cryptographic release verification. Security bugs and bypasses are treated as highest-priority engineering defects.

---

## Supported Versions

Security fixes are applied on the active `master` development branch and shipped through the latest `v1.5.x` desktop/CLI releases.

| Version Track | Security Support |
| :--- | :--- |
| `v1.5.x` (Active Desktop + CLI + Rust Core) | Supported |
| `< v1.5.0` | Upgrade to latest `v1.5.x` release |

---

## Verifying Release Artifacts

Every official GitHub Release built by `.github/workflows/release.yml` publishes GitHub native SLSA build provenance attestations (via `actions/attest-build-provenance@v2` and GitHub OIDC) for all four release assets:

- `pai-desktop-<version>-win-x64.zip`
- `pai-payload-<version>-win-x64.zip`
- `manifest.json`
- `SHA256SUMS.txt`

### Verify SLSA Build Provenance with GitHub CLI

Install [GitHub CLI (`gh`)](https://cli.github.com/) (v2.49.0 or later) and run:

```bash
gh attestation verify <file> --repo hirushasuhan/Project-HUGUR
```

For example, to verify a downloaded Windows archive or checksum file:

```bash
gh attestation verify pai-desktop-1.5.0-win-x64.zip --repo hirushasuhan/Project-HUGUR
gh attestation verify pai-payload-1.5.0-win-x64.zip --repo hirushasuhan/Project-HUGUR
gh attestation verify manifest.json --repo hirushasuhan/Project-HUGUR
gh attestation verify SHA256SUMS.txt --repo hirushasuhan/Project-HUGUR
```

To additionally pin verification to the official release workflow file:

```bash
gh attestation verify <file> \
  --repo hirushasuhan/Project-HUGUR \
  --signer-workflow hirushasuhan/Project-HUGUR/.github/workflows/release.yml
```

### Trust Boundary: CI Provenance vs. Offline Ed25519 Release Signing

- **GitHub SLSA Build Provenance** cryptographically binds each downloaded GitHub Release artifact to this repository, `.github/workflows/release.yml`, and the exact source commit SHA using ephemeral GitHub OIDC credentials. It does not require storing any private signing keys in GitHub Actions secrets.
- **Offline Ed25519 Manifest Signing ([ADR-005](docs/adr/ADR-005-release-trust.md))** is a separate, offline trust anchor (`research/sign_release.py` generating `manifest.json` and `manifest.sig`) used by the runtime updater (`research/updater.py`, `core/src/updater.rs`) together with the pinned `docs/CONSTITUTION.md` SHA-256 in `research/trust.json`. The offline Ed25519 private signing key never enters GitHub Actions secrets or repository files.

---

## Coordinated Vulnerability Disclosure

**Please do not report security vulnerabilities through public GitHub Issues, Discussions, or Pull Requests.**

To report a vulnerability privately:
1. Open a **GitHub Private Security Advisory** on [hirushasuhan/Project-HUGUR/security/advisories](https://github.com/hirushasuhan/Project-HUGUR/security/advisories).
2. Include in your report:
   - Affected boundary (`B1`–`B8`) or Threat ID (`T1`–`T55`, see [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)), if known.
   - Exact affected file paths, endpoints, or CLI flags.
   - Minimal reproducible proof-of-concept steps (without live personal credentials).
   - Impact assessment and any suggested mitigation.

### Response Targets
- **Initial acknowledgment:** Within 72 hours.
- **Triage & reproduction assessment:** Within 7 days.
- **Fix & threat-model disclosure:** Coordinated patch release paired with a negative-control regression test and updated [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md) / [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) entries.

---

## Scope & Threat Boundaries

### In Scope
- Loopback HTTP bridge authentication/CORS/Host bypasses (`desktop/bridge_server.py`).
- Tauri WebView CSP, OpenUI (`openui-lang`), or SEP-1865 `ui://` iframe sandbox escapes (`desktop/ui/`, `desktop/src-tauri/`, `research/openui_*`, `research/mcp_apps_host.py`).
- SSRF, DNS-rebinding, or offline air-gap bypasses (`research/net_guard.py`, `core/src/url_policy.rs`, `research/internet_service.py`, `research/cloud_ai.py`).
- Verify-loop AST Guard or AppContainer / Bubblewrap sandbox escapes (`research/verify_loop.py`, `research/sandbox_*`, `core/src/verify_loop.rs`).
- Secret scanner misses, DPAPI credential exposure, or path/symlink traversal (`research/ingest.py`, `core/src/ingest.rs`, `research/graph_bridge.py`).
- Auto-updater signature/checksum/anti-rollback bypasses or `launcher.c` verification bypasses (`research/updater.py`, `core/src/updater.rs`, `desktop/apply_pending_update.py`).

### Out of Scope (Known Shared Threat Assumptions)
As documented in [docs/THREAT_MODEL.md §4](docs/THREAT_MODEL.md):
- Physical machine access or hardware side-channel attacks.
- Already compromised host OS kernel or malicious administrator/same-user processes tampering with user-writable `%LOCALAPPDATA%` paths outside privilege boundaries.
- Vulnerabilities exclusively inside third-party upstream model weights or remote cloud providers once data has left the machine with user consent.
