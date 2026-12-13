# Contributing to HUGUR AI

Thank you for considering contributing to **HUGUR AI** (`Project-HUGUR`). Whether you are fixing a bug, expanding cross-platform hardware telemetry, adding differential conformance vectors, or building a new `ui://` MCP App pane, this guide outlines how to set up your environment and meet repository verification standards.

---

## 1. Development Environment Setup

### Prerequisites
- **Python 3.12+** (the core runtime uses Python standard library first; install test/build tools from `research/requirements.txt` if present, plus `cryptography` for release-signing tests).
- **Rust Toolchain (`rustup`)** with `rustfmt` and `clippy` components (`core/` and `desktop/src-tauri/`).
- **Windows SDK / MSVC Build Tools** (recommended on Windows for Tauri 2.0 WebView2, Win32 AppContainer tests, and `launcher.c` compilation).

### Clone & Bootstrap

```powershell
git clone https://github.com/hirushasuhan/Project-HUGUR.git
cd Project-HUGUR
.\install.bat
hugur doctor --skip-smoke
```

---

## 2. Engineering Invariants (Required Reading)

All pull requests are expected to satisfy the repository architectural invariants defined in [AGENTS.md](AGENTS.md):

1. **Trust Boundary & Threat Model Synchronization:**
   If your change adds or modifies HTTP bridge routes (`desktop/bridge_server.py`), Tauri IPC/CSP (`desktop/src-tauri/`), outbound network calls (`research/net_guard.py`, `internet_service.py`), sandbox/guard logic (`ast_guard.py`, `sandbox_win32.py`, `sandbox_linux.py`), local storage, or updater behavior, you **must** update:
   - [docs/TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md)
   - [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md)
   - [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
2. **Rust `unsafe` Isolation (`core/`):**
   `core/src/lib.rs` and `core/src/main.rs` enforce `#![deny(unsafe_code)]`. Only `core/src/win32.rs` is permitted to contain `unsafe` blocks for Win32 FFI.
3. **Cross-Language Conformance Parity:**
   Shared logic (`tier`, `url_policy`, `ingest`, `verify_loop`, `ed25519`) must be updated in **both** Python (`research/`) and Rust (`core/src/`), accompanied by updated golden vectors in `research/conformance/` and passing 10,000-case differential fuzzing.
4. **Security Claims Policy (`research/tests/test_claims.py`):**
   Do not introduce unfalsifiable marketing or security claims in documentation, comments, or UI. Frame controls accurately as *defense in depth* tied to named tests and residual risks.
5. **Secrets & Privacy Hygiene (`tools/check_secrets.py`):**
   Never commit API keys, `.env` files, `cloud_ai.json`, `release.key`, or machine-specific absolute user paths in `docs/evidence/`. Test fixtures involving secret patterns must be constructed dynamically in memory at runtime.
6. **Negative-Control Tests:**
   Every new security check, boundary guard, or parser ceiling requires at least one failing negative-control unit test per [docs/DEFINITION_OF_DONE.md](docs/DEFINITION_OF_DONE.md).
7. **Documentation Formatting:**
   Maintain a clear technical engineering tone without emojis in documentation files.

---

## 3. Running Verification Suites Before Submitting a PR

### Local Pre-Commit & Python Lint/Format (from Repository Root)
```powershell
pip install pre-commit ruff==0.17.6
pre-commit install
pre-commit run --all-files

ruff check --select E9,F601,F821,F823 .
ruff check --force-exclude <changed_files.py>
ruff format --check --force-exclude <changed_files.py>
```

### Python Research & Policy Suites
```powershell
cd research
python -m unittest discover -s tests -v
python -m unittest discover -s tests -p "test_claims.py" -v
python conformance.py --fuzz 10000 --seed 42
```

### Rust Core (`core/`)
```powershell
cd core
cargo fmt --all --check
cargo clippy --all-targets -- -D warnings -A clippy::needless_bool
cargo test
cargo run -- --conformance ../research/conformance
cargo build --release
```

### Repository-Wide Audits (from Repository Root)
```powershell
python tools/check_secrets.py
python tools/check_pins.py
python tools/test_shadow_ba_gate.py
```

---

## 4. High-Impact Contribution Areas

Look for issues tagged `good first issue` or `help wanted`, or propose improvements in:
- **Cross-Platform Parity:** Expanding Linux (`bubblewrap`, `/proc`) and macOS hardware/sandbox parity against Windows baseline tests.
- **OpenUI & MCP Apps (`ui://`):** Designing safe, structured interactive components and read-only `Query()` workstation diagnostics.
- **Conformance & Fuzz Vectors:** Adding adversarial edge-case vectors for URL parsing, GGUF header inspection, and RPC codec bounds.
- **Model Profiles & Benchmarks:** Measuring cold-start RAM deltas (`host_delta_mb`) on diverse consumer GPUs/iGPUs following [docs/MEASUREMENT_PROCEDURE.md](docs/MEASUREMENT_PROCEDURE.md).

---

## 5. Pull Request Workflow

1. Fork `hirushasuhan/Project-HUGUR` and create a topic branch (`git checkout -b feat/your-feature` or `fix/your-fix`).
2. Keep commits focused and descriptive using Conventional Commit prefixes (`feat:`, `fix:`, `docs:`, `security:`, `test:`).
3. Verify all relevant Python, Rust, claims-lint, and secret checks pass locally.
4. Open a Pull Request targeting `master` and complete every item in `.github/PULL_REQUEST_TEMPLATE.md`.

---

## Error Handling Conventions

To keep caller expectations predictable across `research/` and `desktop/`, modules follow a per-category error signaling convention:

1. **Security, Permission, and OS-Boundary Modules (`credential_store.py`, `sandbox_win32.py`, `net_guard.py`) — Raise on failure:**
   Callers must handle failures explicitly; silent returns could mask security boundary violations.
   ```python
   # Example (credential_store.py)
   secret = unprotect_secret(blob)  # raises CredentialStoreError on failure
   ```

2. **Utility and Classification Functions (`terminal_executor.assess_terminal_command`, `extract_permission_prefix`) — Return `Tuple[bool, str]` or `Tuple[str, str]`:**
   Callers consume classification results inline without boilerplate `try/except` blocks.
   ```python
   # Example (terminal_executor.py)
   tier, reason = assess_terminal_command("powershell", cmd, cwd=workspace)
   ```

3. **Tool-Result and JSON-Serializable Functions (`run_terminal_task`, `start_dev_server_task`, `stop_dev_server`) — Return `Dict[str, Any]` with `"success"` key:**
   Results are serialized directly to HTTP/UI responses in a uniform structure.
   ```python
   # Example (terminal_executor.py)
   result = start_dev_server_task("npm run dev", cwd=workspace)
   if not result["success"]:
       return result
   ```
