# AGENTS.md — HUGUR AI (formerly Personal Agentic AI / PAI)

Guidance for AI coding agents and contributors working in `HUGUR` / `personal_agentic_ai`.

---

## 1. Mandatory Rule: Keep Trust Boundary Diagram & STRIDE Updated With Features

**Every feature change MUST update the threat documentation.** Whenever you add, modify, or remove any feature or boundary-crossing behavior, you **MUST** update:
1. [docs/TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md) — Update the Mermaid trust boundary diagrams and the `B1`–`B8`+ boundary inventory table.
2. [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md) — Evaluate all 6 STRIDE categories (**S**poofing, **T**ampering, **R**epudiation, **I**nformation Disclosure, **D**enial of Service, **E**levation of Privilege) for the feature and record implemented mitigations, tests, and honest open/residual gaps.
3. [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) — Add or update numbered Threat Register rows (`T1`–`T35`+) whenever threats, statuses, or boundaries change.

### Trigger Checklist (Updates Required When Any of These Change)
- **Desktop API / UI**: New or modified HTTP routes in `desktop/bridge_server.py`, CORS/auth headers, static assets/DOM rendering in `desktop/ui/`, or Tauri commands/permissions/CSP in `desktop/src-tauri/`.
- **CLI & Agent Commands**: New subcommands, slash commands, or flags in `research/hugur.py`, `research/pai.py`, `research/shell.py`, `research/main.py`, or `core/src/bin/` (`hugur-core.rs`, `pai-core.rs`, `pai_launcher.rs`).
- **Network & External Integrations**: New outbound URLs, cloud AI providers/custom endpoints (`research/cloud_ai.py`), web search/grounding (`research/internet_service.py`, `research/network_pipeline.py`), or GraphQL endpoints (`research/graphql_agent.py`).
- **Tools, MCP & Automation**: New MCP transports/servers (`research/mcp_client.py`), `ToolBroker` tools/grants (`research/capabilities.py`), desktop/browser automation (`research/automation.py`), or Antigravity steering (`research/antigravity_driver.py`).
- **Execution & Sandboxes**: Changes to `research/ast_guard.py`, `research/sandbox_win32.py`, `research/sandbox_linux.py`, `research/sandbox_policy.py`, `research/verify_loop.py`, `research/eval_harness.py`, or `core/src/verify_loop.rs`.
- **Local Storage, Secrets & Updates**: New persistent files under `~/.pai/` (`auto_memory.py`, `cowork.py`, `config.py`, `cloud_ai.json`), keyring/vault changes, or updater/installer changes (`research/updater.py`, `core/src/updater.rs`, `desktop/apply_pending_update.py`, `packaging/`).

### Accuracy Rules for Security Updates
- Never mark a control as enforced across the whole app if it only protects the CLI (`research/`) and is bypassed in `desktop/bridge_server.py` (or vice versa). Document the exact scope and open gaps honestly.
- Every new security guard requires at least one **negative-control test** per [docs/DEFINITION_OF_DONE.md](docs/DEFINITION_OF_DONE.md).

---

## 2. Repository Architecture

HUGUR AI (PAI) uses a multi-tier architecture:
- **`core/` (Rust 2021, `pai-core` lib, `hugur-core` & `pai-core` binaries)**: Memory-safe policy core and JSON stdin/stdout bridge (`tier.rs`, `url_policy.rs`, `ingest.rs`, `verify_loop.rs`, `updater.rs`, `ed25519.rs`, `bridge.rs`, `conformance.rs`, `win32.rs`).
- **`research/` (Python 3.12+ CI target, stdlib-first)**: CLI (`hugur.py`, `pai.py`, `shell.py`, `main.py`), Rust IPC bridge (`pai_core_bridge.py` with shadow differential comparison), sandboxes (`sandbox_win32.py`, `sandbox_linux.py`, `sandbox_policy.py`, `ast_guard.py`), capability broker (`capabilities.py`), ingestion/network (`ingest.py`, `net_guard.py`, `outbound_policy.py`, `raw_http.py`, `data_verifier.py`), model routing/config (`router.py`, `config.py`, `service_manager.py`, `cloud_ai.py`, `quota_engine.py`), and agent orchestration (`agent_core.py`, `verify_loop.py`, `eval_harness.py`, `mcp_client.py`, `cowork.py`, `council.py`, `multi_agent.py`, `auto_memory.py`, `automation.py`, `antigravity_driver.py`).
- **`desktop/` (Tauri 2.0 + Python Loopback Bridge)**: Native Windows workstation (`desktop/src-tauri/`, `hugur-desktop.exe` / `pai-desktop.exe`, HUGUR Studio), frontend (`desktop/ui/`), local HTTP server on `127.0.0.1:8765` (`desktop/bridge_server.py`), Win32 folder picker (`desktop/bin/pai_folder_picker.cs`), and update applicator (`desktop/apply_pending_update.py`).
- **`hardware/` (C / C++)**: Phase 2 hardware telemetry daemon charter (see `hardware/README.md`).
- **`packaging/`**: Windows Inno Setup installer (`pai.iss`) and reproducible payload builder (`build_payload.py`), paired with the native Rust launcher entrypoint (`core/src/bin/pai_launcher.rs` -> `hugur.exe` / `pai.exe`) enforcing Ed25519 + SHA-256 verification and clean Python env.
- **`tests/`**: Cross-subsystem Python, Playwright browser accessibility, Node `.mjs`, UI JS (`tests/ui/`), and end-to-end security (`tests/e2e_security/`) test suites.
- **`tools/`**: Verification & release tooling (`check_pins.py`, `check_secrets.py`, `check_n_plus_1.py`, `windows_parity_run.py`, `sign_catalog.py`), with tool unit tests under `tools/tests/`.
- **`docs/`**: Specifications, ADRs (`docs/adr/`), Safety Constitution (`docs/CONSTITUTION.md`), [TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md), [STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md), and [THREAT_MODEL.md](docs/THREAT_MODEL.md).

---

## 3. Hard Repository Invariants

1. **Security Claims Policy (`research/tests/test_claims.py`)**:
   - Do **not** write unfalsifiable claims in docs, code comments, or UI (such as `"100% secure"`, `"fully verified"`, `"cannot be hacked"`, or `"zero memory leak"` — see `BANNED` regex in `research/tests/test_claims.py`; lines quoting banned phrases must include `claims-lint: quote`). <!-- claims-lint: quote -->
   - Use *defense in depth* and tie every security claim to a named test or a named residual risk in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).
2. **Rust `unsafe` Isolation (ADR-009)**:
   - `core/src/lib.rs` enforces `#![deny(unsafe_code)]`, and `core/src/bin/` entrypoints (`hugur-core.rs`, `pai-core.rs`, `pai_launcher.rs`) enforce `#![forbid(unsafe_code)]`.
   - `core/src/win32.rs` is the **only** file in `core/src/` permitted to contain `unsafe`. CI fails if `unsafe` appears in any other `.rs` file under `core/src/`.
3. **Cross-Language Conformance Parity (ADR-004)**:
   - Any logic shared between Python (`research/`) and Rust (`core/src/`) — `tier`, `url_policy`, `ingest`, `verify_loop`, `ed25519` — must update **both** implementations, regenerate/update `research/conformance/*.json`, and pass `conformance.py --fuzz 10000` and differential tests (`PAI_USE_RUST_CORE=0` and `1`).
4. **Safety Constitution & Trust Root (`docs/CONSTITUTION.md`, `research/trust.json`)**:
   - `research/trust.json` pins the SHA-256 hash of `docs/CONSTITUTION.md` and the Ed25519 public key (`rel-1`). Do **not** modify `docs/CONSTITUTION.md` or `research/trust.json` without explicit owner authorization.
5. **Secrets & Hygiene (`tools/check_secrets.py`, Threat T22)**:
   - Never commit `.env`, `cloud_ai.json`, `credentials.json`, `release.key`, `tokens.json`, or live API keys.
   - Secret-scanner test inputs in `research/conformance/` or `research/tests/` must be constructed dynamically at runtime (e.g., `text_parts` / `"".join(...)`) so `scan_secret_content` and `tools/check_secrets.py` stay clean at rest.
   - Do not record machine-specific absolute user paths (e.g., `C:\Users\...`) in `docs/evidence/` logs.
6. **Tree & Binary Pins (`tools/check_pins.py`, `tools/check_n_plus_1.py`)**:
   - `packaging/build_payload.py`, `tools/check_n_plus_1.py`, and `docs/FREEZE_CHECKLIST.md` pin git tree hashes for `core/` and `research/` plus `pai-core.exe` SHA-256. During an active release freeze or N+1 window, do not modify `core/` or `research/` without accounting for pin checks.
7. **Definition of Done (`docs/DEFINITION_OF_DONE.md`)**:
   - Every new check needs a failing negative control, platform test coverage must be reported honestly (never claim skipped checks passed), and numbers in docs/reports must come directly from tool output.

---

## 4. Build, Lint & Verification Commands

### Python Lint, Formatting & Pre-Commit (run from repo root)
```powershell
pip install ruff==0.17.6 pre-commit
pip install --require-hashes -r tools/requirements-mypy.txt
pre-commit install
git config blame.ignoreRevsFile .git-blame-ignore-revs

ruff check .                                         # Enforces E, F, W, I, UP, B, PLE, PLW, and S314 repo-wide (pyproject.toml; matches CI python-lint)
ruff format --check .                                # Strict repo-wide format check (matches CI python-lint)
python tools/check_mypy_ratchet.py                   # Mypy zero-error & legacy baseline ratchet check (local quick check)
python tools/check_mypy_ratchet.py --base-ref origin/master  # Mypy ratchet + base-branch monotonicity check (matches CI python-lint on PRs)
python -m unittest tools/tests/test_mypy_ratchet.py tools/tests/test_ruff_typing_gate.py -v  # Mypy ratchet, monotonicity & Ruff typing gate tests (matches CI python-lint)
python tools/check_subprocess_win32.py               # AST guard enforcing research/subprocess_win32.no_window_kwargs (matches CI python-lint)
python tools/check_import_boundaries.py              # AST guard enforcing T216 import boundaries & sys.path hygiene (matches CI python-lint)
python tools/check_workflow_hygiene.py               # Stdlib guard enforcing 40-char SHA action pins, job timeouts & no inline run: expressions (matches CI python-lint)
pre-commit run --all-files                           # Run ruff-check, ruff-format, check-secrets, check-subprocess-win32, check-import-boundaries, check-workflow-hygiene, check-mypy-ratchet, check-codeowners-parity, check-trust-root, ui-stylelint, ui-eslint, check-unsafe-isolation, validate-tauri-config, validate-tauri-ipc, and core/ + desktop/src-tauri/ Rust hooks
```

### Python Research & Policy Suites (run from `research/` unless noted)
```powershell
cd research
python -m unittest discover -s tests -v                         # Full unittest suite (incl. test_claims.py)
python -m unittest discover -s tests -p "test_claims.py" -v     # Security claims lint across repo docs/code
python conformance.py --fuzz 10000 --seed 42                    # Cross-language differential fuzz verification
```

### Rust Core (`core/`)
```powershell
cd core
cargo fmt --all --check
cargo clippy --all-targets -- -D warnings
cargo test
cargo run -- --conformance ../research/conformance
cargo build --release
cd ..
python tools/check_unsafe_isolation.py               # ADR-009 unsafe isolation guard (win32.rs only; matches CI rust-core, linux-portability & release)
python tools/tests/test_check_unsafe_isolation.py -v # Unsafe isolation guard unit & negative-control tests
```

### Desktop Verification (`desktop/` — matches `Desktop CI Gate`)
```powershell
# Desktop Rust / Tauri (desktop/src-tauri — Windows or Linux)
# On Ubuntu/Debian Linux, install WebKitGTK & GTK dev packages first:
# sudo apt-get update && sudo apt-get install -y --no-install-recommends libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev librsvg2-dev libxdo-dev libssl-dev pkg-config
cd desktop/src-tauri
cargo fmt --all --check
cargo clippy --all-targets -- -D warnings
cargo test

# OpenUI Bundle (desktop/openui_bundle)
cd ../openui_bundle
npm ci
npm run build

# Rich Markdown Vendor Bundle (desktop/rich_bundle)
cd ../rich_bundle
npm ci
npm run build

# Tauri Config, IPC Parity, Bridge Route Parity, Bundle/Spec Freshness & Capabilities Validation (run from repo root)
cd ../..
git diff --exit-code -- desktop/ui/assets/vendor desktop/ui/assets/openui research/openui_spec.json
# If research/openui_spec.json changed, refresh the research/ tree pin across
# packaging/release_pins.json, tools/check_n_plus_1.py, and docs/FREEZE_CHECKLIST.md,
# then verify with `python tools/check_pins.py --ref HEAD`.
python desktop/scripts/validate_tauri_config.py
python desktop/scripts/validate_tauri_ipc.py
python -m desktop.scripts.validate_bridge_routes
python -m unittest discover -s desktop/scripts -p "test_*.py" -v

# UI Stylelint Design-Token Governance (locked toolchain, run from repo root)
npm ci --prefix tools/stylelint
node tools/stylelint/node_modules/stylelint/bin/stylelint.mjs "desktop/ui/**/*.css"
python -m unittest tools/tests/test_ui_stylelint_gate.py -v

# UI ESLint JavaScript Static Analysis (locked toolchain, run from repo root)
npm ci --prefix tools/eslint
./tools/eslint/node_modules/.bin/eslint desktop/ui
python -m unittest tools/tests/test_ui_eslint_gate.py -v

# Unified Node.js Behavioral & Security-Regression Suites (zero skips, run from repo root)
python tools/ci_gate_runner.py js-suite

# Desktop UI Playwright Browser & Accessibility Suite (zero skips, run from repo root)
npm ci --prefix tools/axe
python tools/ci_gate_runner.py browser-suite
```

### Cross-Repo, Differential & Pin Audits (run from repo root)
```powershell
python tools/check_threat_model_sync.py --base origin/master  # Threat-model sync PR gate
python tools/check_codeowners_parity.py              # CODEOWNERS security-boundary & workflow-gate parity gate (matches CI codeowners-parity)
python -m unittest tools/tests/test_check_codeowners_parity.py -v   # CODEOWNERS & workflow-gate parity unit & negative-control tests
python tools/check_trust_root.py                     # Trust-root integrity & Constitution SHA-256 audit (matches CI trust-root-guard)
python tools/check_trust_root.py --pr-base-ref origin/master  # Trust-root & CI merge-gate PR diff guard
python tools/tests/test_ci_gate_workflow.py -v       # CI gate, ruleset, pre-commit & docs parity unit tests
python tools/tests/test_check_ruleset_drift.py -v    # Branch ruleset drift detector unit tests
python tools/check_secrets.py                        # Tracked-file secret leak scanner
python tools/check_import_boundaries.py              # AST import-boundary & sys.path mutation guard (enforced by tools-unit-suite)
python tools/check_release_version.py                # Release version alignment across VERSION, UI VERSION/HTML, Cargo, Tauri
python tools/publish_release.py --version <ver> --dry-run  # Local pre-release gate (clean git, version alignment, secrets, trust root, pins)
python tools/check_pins.py                           # Core/research tree & binary pin audit
python tools/tests/test_shadow_ba_gate.py            # Shadow BA/BB gate tests
python tools/windows_parity_run.py                   # Windows real-tree parity regression gate
python -m unittest tools/tests/test_docs_supported_exts.py -v
python -m unittest tools/tests/test_make_catalog_input.py -v
python -m unittest tools/tests/test_save_unit_test_evidence.py -v
python -m unittest tools/tests/test_sign_catalog.py -v
python -m unittest tools/tests/test_check_pins.py -v
python -m unittest tools/tests/test_check_n_plus_1.py -v
python -m unittest tests/e2e_security/test_harness_smoke.py -v
python tools/verify_release_archive.py --version <version> --dist-dir dist  # Release zip & manifest verification gate
python -m tools.package_release --version <version> --channel <channel> --output-dir dist  # Release packaging entrypoint (run from repo root)
python -m tools.sign_catalog --catalog <input_path> --private-key-file <key_path> --out <output_path>  # Offline model catalog signing
python -m packaging.build_installer --version <version> --tag <tag>         # Windows installer build from release tag
python -m unittest tools/tests/test_release_packaging.py -v                 # Release packaging, verifier negative controls & clean-PYTHONPATH subprocess smoke tests
python -m unittest discover -s tools/tests -p "test_release_packaging.py" -v  # Release packaging & verifier negative controls
```

### Differential Rust-vs-Python Integration Suites (from `research/`)
Run both `$env:PAI_USE_RUST_CORE="0"` and `$env:PAI_USE_RUST_CORE="1"` against:
- `tests/test_bridge_differential.py`
- `tests/test_ingest_differential.py`
- `tests/test_updater_differential.py`

### Mandatory Post-Feature Check Before Finishing Any Task
1. Confirm whether your change crossed or altered any boundary in [docs/TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md) or threat in [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md) / [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), and update all three with matching header sync dates (`YYYY-MM-DD`) if applicable. Run `python tools/check_threat_model_sync.py --base origin/master` from the repo root to verify locally before pushing. For non-boundary refactors in sensitive files (e.g., comments or typo fixes), add `Threat-Model-Exempt: <reason>` to the pull request description (optionally with the `threat-model-exempt` label).
2. Run `python -m unittest discover -s tests -p "test_claims.py" -v` (from `research/`) and `python tools/check_secrets.py` (from repo root) after final edits.
3. Run the relevant unit, conformance, and differential tests for the modified subsystem.
