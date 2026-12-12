<div align="center">

<img src="public/hugur-logo-512.png" alt="HUGUR AI Architectural Logo" width="96" />

# HUGUR AI

### Hardware-Aware, Privacy-Focused Local Agentic AI Workstation

**Local-First Desktop AI Studio (Tauri 2.0 + Rust Policy Core + Python Agent Engine) with GGUF KV-Cache Physics, Offline Generative UI, SEP-1865 MCP Apps, Graphify AST Intelligence, and Complete Air-Gap Mode.**

<p>
  <a href="https://github.com/hirushasuhan/Project-HUGUR/releases">
    <img src="https://img.shields.io/github/v/release/hirushasuhan/Project-HUGUR?include_prereleases&style=flat-square&label=Release&color=111111" alt="GitHub Release" />
  </a>
  <a href="https://github.com/hirushasuhan/Project-HUGUR/actions/workflows/windows-ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/hirushasuhan/Project-HUGUR/windows-ci.yml?branch=master&style=flat-square&label=Windows%20CI&color=1f2937" alt="Windows CI Status" />
  </a>
  <a href="https://github.com/hirushasuhan/Project-HUGUR/stargazers">
    <img src="https://img.shields.io/github/stars/hirushasuhan/Project-HUGUR?style=flat-square&label=Stars&color=111111" alt="GitHub Stars" />
  </a>
  <a href="https://github.com/hirushasuhan/Project-HUGUR/network/members">
    <img src="https://img.shields.io/github/forks/hirushasuhan/Project-HUGUR?style=flat-square&label=Forks&color=374151" alt="GitHub Forks" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/hirushasuhan/Project-HUGUR?style=flat-square&label=License&color=111111" alt="MIT License" />
  </a>
</p>

<p>
  <img src="https://img.shields.io/badge/Desktop-Tauri%202.0-111111?style=flat-square" alt="Tauri 2.0" />
  <img src="https://img.shields.io/badge/Policy%20Core-Rust%202021-1f2937?style=flat-square" alt="Rust 2021" />
  <img src="https://img.shields.io/badge/Orchestrator-Python%203.12%2B-374151?style=flat-square" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/Inference-Ollama%20%7C%20llama.cpp%20%7C%20sd.cpp-111111?style=flat-square" alt="Local Inference" />
  <img src="https://img.shields.io/badge/Protocol-MCP%20%2B%20SEP--1865%20%2B%20OpenUI-1f2937?style=flat-square" alt="MCP + OpenUI" />
</p>

<p>
  <a href="#30-second-quickstart">Quickstart</a>
  &nbsp;&middot;&nbsp;
  <a href="#system-architecture">Architecture</a>
  &nbsp;&middot;&nbsp;
  <a href="#interactive-feature-explorer">Features &amp; Diagrams</a>
  &nbsp;&middot;&nbsp;
  <a href="docs/FEATURES_AND_DIAGRAMS.md">Deep Diagrams</a>
  &nbsp;&middot;&nbsp;
  <a href="#security-and-defense-in-depth">Security</a>
  &nbsp;&middot;&nbsp;
  <a href="CONTRIBUTING.md">Contribute</a>
  &nbsp;&middot;&nbsp;
  <a href="https://github.com/hirushasuhan/Project-HUGUR/issues/new/choose">Report Issue</a>
</p>

</div>

---

> [!NOTE]
> **Release Tracks:** **Stable:** [`v1.5.3`](https://github.com/hirushasuhan/Project-HUGUR/releases/tag/v1.5.3) &middot; **Beta Preview:** `v1.5.4-beta.1`. HUGUR AI (named after the Icelandic word *Hugur*, meaning *mind / thought*; formerly Personal Agentic AI / PAI) ships both the native Windows desktop workstation (**HUGUR Studio**, `hugur-desktop.exe`) and the standalone developer CLI (`hugur` / `pai`) with backwards compatibility for existing `~/.pai` state directories.

---

## Why HUGUR AI?

Most AI wrappers treat your computer like a dumb terminal forwarding prompts to the cloud. **HUGUR AI** is engineered from first principles as a local-first workstation where a compiled **Rust Policy Core**, **Win32/System32 Hardware Telemetry**, and **Bounded Multi-Agent Orchestration** protect your RAM, privacy, and operating system before a single token is generated.

| Capability | Typical Web / Electron Wrappers | HUGUR AI (`Project-HUGUR`) |
| :--- | :--- | :--- |
| **Desktop Shell & Footprint** | Heavy Chromium/Electron runtime | Lightweight **Tauri 2.0** (`hugur-desktop.exe`) + monochrome theme synced to Win32 `DwmSetWindowAttribute` |
| **Memory & GPU Safety** | Blind model loading causes OOM freezes | **Deep Hardware Probe** + pure-Python **GGUF Parser** + Overmind `sequence_cap()` KV-cache sizing + `EmptyWorkingSet` trim |
| **Offline Air-Gap Control** | Best-effort offline hints | Fail-closed **Air-Gap Mode** (`AIRGAP_OFFLINE`) blocking all non-loopback sockets, cloud APIs, and search |
| **Code & Tool Sandboxing** | Unverified host execution or raw `eval` | Tier-1 **AST Guard** + Tier-2 **Win32 AppContainer / Linux Bubblewrap** + **ToolBroker** taint gating (`T1`–`T55`) |
| **Streaming Interactive UI** | Static Markdown text walls | Self-hosted offline **`openui-lang`** Generative UI + **SEP-1865 `ui://` MCP Apps Host** |
| **Multi-Agent Teams** | Unbounded runaway loops | Paperclip-inspired **Virtual Software Office** (`409` ticket lock, 80%/100% budget pause, **165 @mention roles**) |
| **Session Hygiene** | Linear chat degrades on side-questions | `<15ms` **Semantic Topic Router + Conversation DAG** isolating unrelated side-branches |

---

## System Architecture

HUGUR AI enforces strict separation between untrusted inputs, compiled Rust security policy, and local execution zones:

```mermaid
flowchart TB
    USER(["User / Developer"])
    USER -->|"Desktop UI"| TAURI["HUGUR Studio (Tauri 2.0 WebView2 + Strict CSP)"]
    USER -->|"CLI / Scripts"| LAUNCHER["Native Launcher (hugur.exe / pai.exe, BCrypt SHA-256)"]

    TAURI <-->|"127.0.0.1 HTTP/SSE + X-HUGUR-Token / X-PAI-Token"| BRIDGE["Local Loopback Bridge (desktop/bridge_server.py)"]
    LAUNCHER -->|"Sanitized Env"| CLI["CLI & Shell (hugur.py / pai.py / shell.py)"]

    BRIDGE & CLI <-->|"stdin/stdout JSON-RPC"| RUST["Rust Policy Core (core/: tier, url_policy, ingest, verify_loop, updater)"]

    subgraph AGENTS["Agentic Orchestration & Context Engine (research/)"]
        DAG["SemanticTopicRouter + ConversationDAG"]
        GRAPH["Graphify AST Bridge + ReflectionStore"]
        OFFICE["Virtual Office Control Plane (165 Roles + 334 ECC Skills)"]
        OPENUI["OpenUI Catalog + Tools Hub (Humanizer / Detector v2.2)"]
    end

    BRIDGE --> AGENTS
    CLI --> AGENTS

    subgraph LOCAL_RUNTIME["Hardware Physics, Local Inference & Sandboxes"]
        PROBE["Deep Hardware Probe (System32 NVML/DXGI) + GGUF KV Sizing"]
        OLLAMA["Managed Ollama (127.0.0.1:11434)"]
        SIDECARS["Loopback Sidecars (127.0.0.1:11435: llama-server, sd-cli)"]
        SANDBOX["Verify Loop (AST Guard + AppContainer / Bubblewrap)"]
        MCP["MCP Hub (DPAPI Vault) + SEP-1865 MCP Apps Host"]
    end

    AGENTS <--> PROBE
    AGENTS <--> OLLAMA
    AGENTS <--> SIDECARS
    AGENTS --> SANDBOX
    AGENTS --> MCP
```

> Explore every subsystem architecture diagram in detail inside [docs/FEATURES_AND_DIAGRAMS.md](docs/FEATURES_AND_DIAGRAMS.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Interactive Feature Explorer

Click any section below to expand architecture flows, implemented modules, and key capabilities:

<details open>
<summary><b>1. Virtual Software Office Control Plane, 165 @Mention Roles &amp; 334 ECC Skills</b></summary>

* **Organizational Control Plane (`research/office_control_plane.py`, `research/multi_agent.py`):**
  * **OrgRoster & Charters:** Structured reporting lines, per-role attached skills, custom specialist hiring, and independent pause holds.
  * **Atomic Ticket Board:** Goal ancestry, single-assignee checkout locks returning `409 Conflict` on contention, and cycle-checked `blocked_by` dependencies.
  * **Budget Circuit Breakers:** Per-sprint token/step ceilings triggering `warning_80` at 80% and automatic pause holds at 100%.
  * **Activity-Gated Routines & PARA Memory:** Recurring tasks inspect workspace `mtime` so idle projects spend zero inference cycles; organizational lessons persist under PARA directories after secret screening (`T46`).
* **165 Scope-Pruned @Mention Agency Roles & ECC Catalogs (`research/agency_registry.py`):**
  * Invoke specialist roles directly in chat (e.g., `@frontend-developer`, `@backend-architect`, `@ai-code-security-auditor`) backed by `research/agency_agents_catalog.json` (165 roles), `research/ecc_skills_catalog.json` (334 skills), and `research/ecc_commands_catalog.json` (96 commands).

```mermaid
flowchart LR
    P["@mention / Sprint Goal"] --> R["Agency Registry (165 roles)"]
    R --> T["Atomic TicketBoard (409 Lock)"]
    T --> B["BudgetPolicy (80% Warn / 100% Hold)"]
    B --> M["MultiAgentTeam (RAM Sequential Guard)"]
    M --> H["CWE Static Harness (CWE-798/95/89/78)"]
```

</details>

<details>
<summary><b>2. Deep Hardware Probe, GGUF Physics &amp; KV-Cache Resource Manager</b></summary>

* **System32-Pinned Telemetry (`research/hardware_deep_probe.py`):** Queries CPU ISA/topology, OS Commit Charge (`CommitTotal`/`CommitLimit`), NVML GPU VRAM/temperature, and WDDM spillover risk while loading native DLLs exclusively via `LOAD_LIBRARY_SEARCH_SYSTEM32` (`T53`) without exposing process command-line arguments.
* **GGUF Header Physics Engine (`research/model_resource_manager.py`, `research/model_family_spec.py`):** Pure-Python fail-closed binary parser (`version <= 3`, `tensor_count <= 32768`, `8 MiB` scan cap, `T52`) computing Overmind `sequence_cap()`, `q8_0`/`q4_0` KV-cache footprints, `--fit-target` offload margins, and 3-zone canonical prefix blocks.
* **Native Inspector & Memory Optimizer (`research/memory_optimizer.py`, `desktop/ui/app.js`):** Interactive **Hardware & KV Context Inspector** (`ui://hugur/hardware-resource-inspector`) and inline Settings controls (`#setting-hw-profile`, `#btn-reclaim-hw-mem`, `#hw-fit-matrix-list`) with Win32 `EmptyWorkingSet` memory reclamation.

</details>

<details>
<summary><b>3. Self-Hosted Generative UI (<code>openui-lang</code>) &amp; SEP-1865 MCP Apps Host</b></summary>

* **Offline Streaming Generative UI (`desktop/openui_bundle/`, `research/openui_catalog.py`, `research/openui_tools.py`):**
  * Renders live charts, structured comparison tables, tabs, KPIs, and interactive forms inline from streaming `openui-lang` blocks using a self-hosted offline Zod v4 (`jitless: true`) bundle.
  * Neutralizes `]]>openui:scripts`, `javascript:`, `data:image/svg+xml`, and external image URLs (`T55`).
  * Supports read-only `Query()` workstation diagnostics (`hugur_disk_report`, `hugur_battery_report`, `hugur_processes_report`, `hugur_wifi_report`, `hugur_network_adapters_report`, `hugur_hardware_snapshot`) and HITL-confirmed `Mutation()` tool calls via `/api/openui/tool_call`.
* **SEP-1865 `ui://` MCP Apps (`research/mcp_apps_host.py`, `desktop/ui/mcp_app_host.js`):**
  * Five native monochrome Studio panes rendered via `textContent`-only DOM (`thinking-graph-explorer`, `desktop-autonomy-live`, `skill-eval-viewer`, `hardware-resource-inspector`, `eval-replay-matrix`).
  * External `ui://` apps isolated inside `<iframe sandbox="allow-scripts">` (no `allow-same-origin`) with fail-closed `_meta.ui.csp` checks (`T50`).

</details>

<details>
<summary><b>4. Semantic Topic Router, Conversation DAG &amp; Graphify AST Engine</b></summary>

* **Topic-Branched Conversation DAG (`research/topic_router.py`, `research/conversation_dag.py`):**
  * Classifies incoming turns locally in `<15ms` into `same_topic`, `resume_topic`, `isolated_side_branch`, or `soft_boundary`, preventing unrelated side questions from polluting active engineering context (`T48`).
  * Gates project file injection via `should_attach_workspace()`.
* **Token Optimization (`research/prompt_optimizer.py`):** TOON tabular encoder (>= 15% savings threshold), `SmartCrusher` anomaly-preserving compression, and bounded `CCRCache`.
* **Graphify Workspace AST Engine & Time-Decayed Memory (`research/graph_bridge.py`, `research/memory_reflector.py`):**
  * Incremental SHA-256 cached AST extractor across Python, JS/TS, Rust, Go, C, and Markdown with community clustering, `god_nodes()`, `find_import_cycles()`, `blast_radius()`, sub-350 ms live watcher, and 30-day half-life `ReflectionStore` (`FOLLOW_SYMLINKS=False`, `T49`).

</details>

<details>
<summary><b>5. Closed-Loop Computer Use, Terminal Permission Dock &amp; GitHub Automation</b></summary>

* **Closed-Loop PC & Webapp Verification (`research/desktop_orchestrator.py`, `research/desktop_verifier.py`, `research/webapp_verifier.py`):**
  * Replaces blind coordinate clicking with **Observe -> Plan -> Act -> Verify**: `CredentialGuard` pauses capture near password managers or `.env` windows, DPI zoom ROI disambiguates small UI controls, perceptual dHash `ActionDeltaVerifier` + `StuckPivotController` halt after 3 stalls, and Playwright/loopback verification inspects local dev servers (`T47`).
* **Tiered PowerShell/CMD & GitHub Tools (`research/terminal_executor.py`, `research/github_tools.py`, `research/pc_diagnostics.py`):**
  * Catastrophic & download-execute cradle commands are blocked fail-closed; safe read-only diagnostics run immediately; general `/ps` and `/cmd` commands stage an **Interactive Permission Dock** (`Allow Once` / `Allow for Project` / `Decline`); GitHub repo/PR/CI actions use DPAPI-encrypted PATs and HITL approval cards (`T42`, `T43`).

</details>

<details>
<summary><b>6. Tools Hub (AI Detector v2.2 &amp; Humanizer), Skill Evolution &amp; OTel Evals</b></summary>

* **Writing Tools Hub (`research/humanizer_engine.py`):** Fuses PyOD-inspired **ECOD**, **COPOD**, and **Cosine-KNN** statistical scoring with local token logprobs to detect synthetic phrasing, performs deterministic rewriting guarded by `SemanticGuard` (preventing polarity or factual drift), checks grammar, gates plagiarism search behind offline air-gap checks, and parses PDF/DOCX uploads within strict `10 MiB` bounds (`T44`).
* **Self-Evolving Skills & Blind A/B Evals (`research/skill_learner.py`, `research/skill_eval.py`):** `SkillDistiller` distills validated engineering workflows into scanned `SKILL.md` bundles and project-isolated `instincts.json`, evaluated with Anthropic-style dual grading and 60/40 trigger optimization (`T39`, `T41`).
* **Fine-Tune Studio & OTel Observability (`research/finetune_studio.py`, `research/agent_trace_otel.py`, `research/replay_simulator.py`, `research/trajectory_evals.py`, `research/ast_chassis_verifier.py`):** Secret-scrubbed ShareGPT & zero-overlap GRPO dataset builders (`T45`, `T54`), OTel-GenAI JSONL trace collection (`T51`), side-effect-free 3-tier replay simulation, and AST-sandboxed trajectory evaluators.

</details>

---

## 30-Second Quickstart

Choose how you want to run **HUGUR AI**:

<details open>
<summary><b>Option A — Windows Desktop Workstation (HUGUR Studio)</b></summary>

1. Download the latest Windows installer (`PAI-Setup-<version>-win-x64.exe`) or portable zip from [GitHub Releases](https://github.com/hirushasuhan/Project-HUGUR/releases).
2. Launch **HUGUR Studio** (`hugur-desktop.exe`). No administrator privileges are required.
3. On first launch, HUGUR Studio verifies local prerequisites (Ollama / `llama-server` / `sd-cli`), detects available RAM/VRAM via System32 telemetry probes, and starts the authenticated loopback bridge on `127.0.0.1`.

</details>

<details open>
<summary><b>Option B — Developer CLI from Source (<code>hugur</code> / <code>pai</code>)</b></summary>

Requires Python `3.12+` (CI target; `3.8+` compatible, stdlib-first) and Git.

```powershell
# 1. Clone the repository
git clone https://github.com/hirushasuhan/Project-HUGUR.git
cd Project-HUGUR

# 2. Register repository root in your Windows User PATH (PowerShell / cmd.exe)
.\install.bat

# 3. Run HUGUR CLI commands (legacy 'pai' alias is also supported)
hugur doctor --skip-smoke                  # System diagnostics, Rust bridge check & telemetry
hugur analyze .\research                   # Read-only codebase, secret & dependency analysis
hugur chat "Explain Rust ownership"        # Local assistant chat via loopback Ollama
hugur docs README.md                       # Document ingestion & question answering
hugur code "Write binary search in python" # Tier-1 AST + Tier-2 Sandbox verify loop
hugur forecast --series data.csv           # Deterministic backtested time-series forecasting
```

Without modifying `PATH`, invoke directly from repo root:
```powershell
.\hugur.cmd doctor --skip-smoke
```

</details>

<details>
<summary><b>Option C — Build the Rust Policy Core &amp; Run Differential Conformance</b></summary>

Requires a Rust toolchain (`rustup`; MSVC build tools or MinGW linker on Windows).

```powershell
cd core
cargo fmt --all --check
cargo clippy --all-targets -- -D warnings -A clippy::needless_bool
cargo test
cargo run -- --conformance ../research/conformance
cargo build --release
```

Run the Python test suite (`70` test files) and differential fuzz check against Rust:
```powershell
cd research
python conformance.py --fuzz 10000 --seed 42
python -m unittest discover -s tests -v
```

</details>

<details>
<summary><b>Option D — Build the Tauri 2.0 Desktop Shell from Source</b></summary>

```powershell
cd desktop\src-tauri
cargo build --release
```

</details>

---

## CLI Command & Shortcut Reference

<details>
<summary><b>Click to view CLI Commands, Interactive Shell Directives &amp; Studio Shortcuts</b></summary>

| Entrypoint / Shortcut | Purpose |
| :--- | :--- |
| `hugur doctor` | Verify host RAM/VRAM telemetry, Rust `hugur-core` handshake, and Ollama availability |
| `hugur analyze <folder>` | Nonce-fenced, symlink-safe project structure and 35+ pattern secret scan |
| `hugur code "<task>"` | Synthesize code -> AST Guard -> AppContainer/Bubblewrap sandbox -> HMAC verdict |
| `hugur chat` / `shell.py` | Interactive local terminal assistant with `@agency-role` mentions and `/help`, `/clear`, `/exit` |
| `Ctrl+B` (HUGUR Studio) | Toggle collapsible 64px monochrome sidebar rail |
| `@role-slug` (Chat / Cowork) | Summon up to 5 scoped specialists from 165 Agency+ECC roles |
| `/ps` / `/cmd` (Chat) | Stage PowerShell or CMD execution inside the Interactive Permission Dock |

</details>

---

## Security & Defense in Depth

> [!IMPORTANT]
> **Security Claims Policy:** HUGUR AI aims for verifiable *defense in depth* rather than unfalsifiable promises. Every control is tracked in the Threat Register (`T1`–`T55`) across [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md), and [docs/TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md), and audited by automated negative controls (`research/tests/test_claims.py`, `tools/check_secrets.py`).

| Layer | Security Control | Primary Files |
| :--- | :--- | :--- |
| **B1 Desktop Bridge** | Per-launch `X-HUGUR-Token` / `X-PAI-Token` (`hmac.compare_digest`), strict `Origin`/`Host` loopback checks, ephemeral `--port 0`, Tauri CSP | `desktop/bridge_server.py`, `desktop/src-tauri/tauri.conf.json` |
| **B2 Network / Air-Gap** | Canonical CIDR SSRF blocklist (87 golden vectors), IP pinning (`raw_http.py`), visible egress log, fail-closed `AIRGAP_OFFLINE` | `research/net_guard.py`, `core/src/url_policy.rs`, `research/outbound_policy.py` |
| **B3 File & Graph Ingest** | `is_secret_file`, `scan_secret_content`, `FOLLOW_SYMLINKS=False`, `is_relative_to()` containment, cryptographic nonce envelopes | `research/ingest.py`, `core/src/ingest.rs`, `research/graph_bridge.py` |
| **B4 Native Core & CLI** | `#![deny(unsafe_code)]` outside `core/src/win32.rs`, BCrypt SHA-256 verification in `launcher.c`, clean Python env flags (`-E -s`) | `packaging/launcher/launcher.c`, `core/src/lib.rs`, `research/pai_core_bridge.py` |
| **B5 Inference & Secrets** | DPAPI encryption (`CryptProtectData`), System32-pinned telemetry DLLs, bounded GGUF parser, allowlisted local endpoints | `research/credential_store.py`, `research/hardware_deep_probe.py`, `research/model_resource_manager.py` |
| **B6 Tool & Code Sandbox** | Tier-1 AST Guard, Win32 AppContainer / Linux Bubblewrap, HMAC verdict frames, `ToolBroker` taint gating & HITL approval | `research/ast_guard.py`, `core/src/verify_loop.rs`, `research/capabilities.py` |
| **B8 Updates & Trust Root** | Ed25519 manifest signatures, `CONSTITUTION.md` SHA-256 pinning, non-downgrade SemVer checks, zip-slip rejection | `research/updater.py`, `core/src/updater.rs`, `desktop/apply_pending_update.py` |

See [SECURITY.md](SECURITY.md) for coordinated vulnerability reporting.

---

## Repository Structure

<details>
<summary><b>Click to expand complete HUGUR AI codebase map (103 Python modules, 11 Rust core files, 70 test suites)</b></summary>

```text
Project-HUGUR/
├── README.md                        # Project overview, interactive guides & quickstart
├── CHANGELOG.md                     # Release history through v1.5.3 / v1.5.4-beta.1
├── CONTRIBUTING.md                  # Contributor workflow, invariants, conformance & test guide
├── SECURITY.md                      # Coordinated vulnerability disclosure policy & boundaries
├── CODE_OF_CONDUCT.md               # Community standards (Contributor Covenant)
├── AGENTS.md                        # Engineering rules & trust-model sync checklist
├── LICENSE                          # MIT License
├── VERSION                          # Current version pin (1.5.4-beta.1)
├── hugur.cmd / pai.cmd              # Windows CLI wrappers
├── install.bat                      # User PATH setup helper
│
├── core/                            # Rust 2021 policy & verification core (hugur-core / pai-core)
│   ├── Cargo.toml
│   └── src/                         # tier, url_policy, ingest, verify_loop, updater, ed25519, win32, bridge
│
├── desktop/                         # HUGUR Studio native Windows desktop workstation
│   ├── src-tauri/                   # Tauri 2.0 shell (com.hugur.studio, CSP, DWM titlebar sync)
│   ├── openui_bundle/               # Self-hosted offline OpenUI Zod v4/React bundle builder
│   ├── ui/                          # Studio UI, splash.html, openui_host.js, mcp_app_host.js
│   ├── bridge_server.py             # Authenticated local loopback HTTP/SSE daemon
│   ├── apply_pending_update.py      # Atomic background update applicator
│   └── bin/                         # C# helpers (pai_folder_picker.cs, pai_ui_agent.cs)
│
├── research/                        # Python orchestration, hardware physics, tools & test suites
│   ├── hugur.py / pai.py / shell.py # Unified CLI & interactive terminal shell
│   ├── office_control_plane.py      # Paperclip-inspired OrgRoster, TicketBoard, BudgetPolicy & PARA
│   ├── multi_agent.py               # MultiAgentTeam, sequential RAM guard & static CWE harness
│   ├── agency_registry.py           # 165 @mention specialist roles + 334 ECC skills + 96 commands
│   ├── topic_router.py / conversation_dag.py  # <15ms semantic topic isolation & DAG memory
│   ├── graph_bridge.py / memory_reflector.py  # Graphify AST clustering & 30-day decay memory
│   ├── hardware_deep_probe.py       # System32-pinned NVML/DXGI/Commit Charge hardware probe
│   ├── model_resource_manager.py    # Pure-Python GGUF parser & Overmind KV-cache physics
│   ├── openui_catalog.py / openui_tools.py    # Tier-aware OpenUI prompts & HITL tool dispatch
│   ├── mcp_hub.py / mcp_apps_host.py          # MCP hub, DPAPI vault & SEP-1865 ui:// host
│   ├── humanizer_engine.py          # AI Detector v2.2 (ECOD/COPOD/KNN) + SemanticGuard Humanizer
│   ├── desktop_orchestrator.py / desktop_verifier.py # Closed-loop UIA/Zoom PC automation
│   ├── webapp_verifier.py / terminal_executor.py     # Loopback Playwright check & Terminal Dock
│   ├── github_tools.py / pc_diagnostics.py           # DPAPI GitHub PR/CI & safe diagnostics
│   ├── finetune_studio.py / skill_learner.py / skill_eval.py # QLoRA/GRPO & blind A/B evals
│   ├── agent_trace_otel.py / replay_simulator.py / trajectory_evals.py # OTel & replay
│   ├── conformance/                 # Golden vectors shared with Rust core
│   └── tests/                       # 70 automated unit, integration, differential & security tests
│
├── packaging/                       # Inno Setup installer, launcher.c & build_payload.py
├── tools/                           # check_pins.py, check_secrets.py, windows_parity_run.py
├── website/                         # GitHub Pages SEO landing & interactive subsystem portal
└── docs/                            # Specifications, Threat Models, ADRs (001-014) & Diagrams
```

</details>

---

## Documentation Hub

| Document | Focus |
| :--- | :--- |
| [docs/FEATURES_AND_DIAGRAMS.md](docs/FEATURES_AND_DIAGRAMS.md) | Visual Mermaid diagrams for Virtual Office, Topic DAG, Graphify, KV Physics, OpenUI & MCP Apps |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | End-to-end system specification, IPC schema v1, sidecars, memory optimizer & subsystems |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Phases 1–5, Track L, Workstation releases (`v1.2.0` – `v1.5.3`) & Risks `R1`–`R19` |
| [docs/TRUST_BOUNDARY_DIAGRAM.md](docs/TRUST_BOUNDARY_DIAGRAM.md) | Trust boundaries `B1`–`B8` and data-flow isolation controls |
| [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) | Threat Register `T1`–`T55`, mitigations, test coverage & honest residual risks |
| [docs/STRIDE_THREAT_MODEL.md](docs/STRIDE_THREAT_MODEL.md) | Complete STRIDE security evaluation matrix |
| [docs/PACKAGING_SPEC.md](docs/PACKAGING_SPEC.md) | Installer, native launcher verification & distribution specification |
| [docs/adr/README.md](docs/adr/README.md) | Architecture Decision Records (ADR-001 through ADR-014) |
| [docs/OPEN_SOURCE_LAUNCH.md](docs/OPEN_SOURCE_LAUNCH.md) | Repository SEO, GitHub Topics, social preview & community launch roadmap |
| [docs/LAUNCH_KIT.md](docs/LAUNCH_KIT.md) | Ready-to-use Awesome-list PRs, starter good-first-issues & Show HN / Reddit drafts |
| [website/index.html](website/index.html) | Static SEO showcase & interactive portal (deployed via `.github/workflows/pages.yml`) |

---

## Community, Growth & Open-Source Roadmap

Contributions from systems programmers, security researchers, Rust/Tauri engineers, and local-AI builders are welcome.

* Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening your first pull request (includes Rust conformance and claims-lint verification steps).
* Report bugs or propose subsystems via [GitHub Issue Templates](https://github.com/hirushasuhan/Project-HUGUR/issues/new/choose).
* Review our [Code of Conduct](CODE_OF_CONDUCT.md) and [Security Policy](SECURITY.md).

<details>
<summary><b>Live GitHub Star History</b></summary>

<br />
<a href="https://star-history.com/#hirushasuhan/Project-HUGUR&Date">
  <img src="https://api.star-history.com/svg?repos=hirushasuhan/Project-HUGUR&type=Date" alt="Project-HUGUR Star History Chart" width="680" />
</a>

</details>

---

## License & Attribution

* **License:** Distributed under the [MIT License](LICENSE). See also acceptable-use guidelines in [PACKAGING_SPEC.md §3](docs/PACKAGING_SPEC.md#3-agreement-and-acceptable-use-notice).
* **Originator & Maintainer:** **Hirusha Suhan** ([@hirushasuhan](https://github.com/hirushasuhan))
