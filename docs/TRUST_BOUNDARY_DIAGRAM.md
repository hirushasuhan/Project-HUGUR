# Trust Boundary Diagram & Inventory

> **Living Security Architecture Document (synced 2026-12-08)**
>
> **Mandatory Maintenance Rule (see [AGENTS.md](../AGENTS.md)):** Whenever any feature, HTTP route, Tauri command, CLI subcommand, IPC channel, network integration, model/cloud provider, MCP server/plugin, automation target, persistent store, or sandbox/updater path is added, modified, or removed, this document and [STRIDE_THREAT_MODEL.md](STRIDE_THREAT_MODEL.md) **must be updated in the same change**.

---

## 1. End-to-End System Trust Boundaries

HUGUR AI (formerly Personal Agentic AI / PAI) follows a *defense in depth* architecture separating untrusted inputs, local orchestration, isolated execution, persistent local storage, and the offline-signed trust root. Every guarantee is tied to a named test or a named residual risk in [THREAT_MODEL.md](THREAT_MODEL.md) and [STRIDE_THREAT_MODEL.md](STRIDE_THREAT_MODEL.md).

```mermaid
flowchart TB
    subgraph Z_EXT["External Untrusted Zone"]
        WEB["Public Web / Search / Open-Meteo / Wikipedia"]
        GH["GitHub Releases API and Assets"]
        CLOUD["3rd-Party Cloud AI APIs and Custom Endpoints"]
        EXT_MCP["External MCP Servers (HTTP / STDIO)"]
    end

    subgraph Z_INPUT["Untrusted Local Content and Code Zone"]
        LOCAL_FILES["User Folders, Docs, CSVs, Workspaces"]
        GEN_CODE["Model-Generated Code and Repair Patches"]
    end

    subgraph Z_DESKTOP["Desktop Workstation Shell (Local Loopback)"]
        UI["HUGUR Studio Frontend (desktop/ui, strict CSP)"]
        TAURI["Tauri 2.0 Shell (hugur-desktop.exe / com.hugur.studio)"]
        BRIDGE["Python Bridge Server (127.0.0.1:dynamic_port + X-HUGUR-Token/X-PAI-Token)"]
        PICKER["Win32 Folder Picker (pai_folder_picker.exe)"]
    end

    subgraph Z_CORE["Core Orchestration and Policy Enforcement"]
        LAUNCHER["Native Launcher (launcher.c / hugur.exe & pai.exe)"]
        CLI["HUGUR / PAI CLI and REPL (hugur.py / pai.py / shell.py)"]
        NET_GUARD["Net Guard and Outbound Policy (net_guard.py / url_policy.rs)"]
        INGEST["Ingestion, Secret Scanner and Nonce Envelope (ingest.py / ingest.rs)"]
        RUST_CORE["Rust Policy Core (hugur-core / pai-core --bridge)"]
        ROUTER["Model Router and Config Validator (router.py / config.py)"]
        BROKER["Capability Broker and Audit Chain (capabilities.py)"]
        PURGE["Memory Management & Purge Controller (secure_buffer.py)"]
    end

    subgraph Z_EXEC["Isolated Execution and Local Inference Zone"]
        OLLAMA["Local Ollama Server (127.0.0.1:11434 via ServiceManager)"]
        SANDBOX["Tier-2 OS Sandbox (AppContainer / Bubblewrap / Windows Sandbox)"]
        AUTO_OS["Desktop Automation and Antigravity Driver (ToolBroker Gated)"]
    end

    subgraph Z_STORE["Host Local Persistence (~/.hugur, ~/.pai fallback, App Install)"]
        MEM_STORE["Auto-Memory, Cowork Tasks, Chat Sessions (Secret-Scanned)"]
        KEY_STORE["Cloud Keys (DPAPI Encrypted at Rest) and Configs"]
        TRUST_ROOT["Trust Root (research/trust.json, CONSTITUTION.md, Updater)"]
    end

    %% Boundary crossings
    WEB <-->|"B2: HTTP(S) / Raw Socket"| NET_GUARD
    NET_GUARD -->|"B2: Sanitized Payload"| INGEST
    LOCAL_FILES -->|"B3: Realpath + Secret Scan"| INGEST
    INGEST -->|"B3: Fenced Nonce Context"| CLI
    INGEST -->|"B3: Fenced Nonce Context"| BRIDGE

    UI <-->|"B1: IPC / WebView (Strict CSP)"| TAURI
    UI <-->|"B1: HTTP + X-HUGUR-Token/X-PAI-Token on 127.0.0.1:dynamic_port"| BRIDGE
    BRIDGE -->|"B1: Subprocess"| PICKER
    LAUNCHER -->|"B4: BCrypt SHA-256 + Clean Env"| CLI
    CLI <-->|"B4: JSON stdin/stdout"| RUST_CORE
    BRIDGE <-->|"B4: Policy Checks"| RUST_CORE

    ROUTER -->|"B5: Loopback Only + Allow-List"| OLLAMA
    BRIDGE -->|"B5: Loopback via ServiceManager"| OLLAMA
    CLI -->|"B5: Explicit Cloud Routing"| CLOUD
    BRIDGE -->|"B5: Cloud Pool / Net Guard SSRF Guard"| CLOUD

    GEN_CODE -->|"B6: Tier-1 AST + Tagged RPC"| SANDBOX
    CLI -->|"B6: ToolBroker Taint Gate"| BROKER
    BROKER -->|"B6: Allow-Listed Calls"| EXT_MCP
    BRIDGE -->|"B6: Scrubbed Env + ToolBroker Gating"| EXT_MCP
    BRIDGE -->|"B6: App Launch / No Skip-Perms"| AUTO_OS

    CLI -->|"B7: Zeroize on Exit"| PURGE
    BRIDGE <-->|"B7: JSON Persistence"| MEM_STORE
    BRIDGE <-->|"B7: DPAPI Encrypted Keys"| KEY_STORE
    GH -->|"B8: Release Download"| BRIDGE
    GH -->|"B8: Ed25519 + Constitution Check"| TRUST_ROOT
```

---

## 2. Detailed Sub-System Boundary Views

### 2.1 Desktop UI, Loopback Bridge & Local Persistence (`B1`, `B5`, `B7`, `B8`)

```mermaid
flowchart LR
    WEB_ORIGIN["Arbitrary Browser Tab (Untrusted Origin)"] -.->|"B1 Blocked: 403 on External Origin / Missing Token"| BRIDGE_API
    IDE_CLIENT["Local IDE / SDK Client (Cursor, Continue, cURL)"] <-->|"B1b Loopback 127.0.0.1:1234 (/v1/* only, optional Bearer + scoped CORS)"| OPENAI_SRV["OpenAILocalServer (isolated listener)"]
    OPENAI_SRV -.->|"Strict Route Isolation: 404 on /api/*, zero PAI_BRIDGE_TOKEN exposure"| BRIDGE_API
    UI_APP["HUGUR Studio WebView (Strict CSP + sanitizeUrl)"] <-->|"Tauri IPC (get_bridge_config) + 127.0.0.1:port"| TAURI_HOST["hugur-desktop.exe (Tauri Rust)"]
    TAURI_HOST -->|"Spawns pythonw.exe --port 0 with PAI_BRIDGE_TOKEN"| BRIDGE_API["bridge_server.py (127.0.0.1:dynamic_port)"]

    subgraph BRIDGE_CAPS["Bridge Capabilities and Crossings"]
        FS_API["/api/projects/file/* and /api/cowork/folders/*"]
        CLOUD_API["/api/cloud/* and cloud_ai.py"]
        TOOLS_API["/api/tools/* (detect, humanize, grammar, plagiarism, extract_file)"]
        MCP_API["/api/mcp/* and /api/plugins/*"]
        AGY_API["/api/antigravity/run and /api/team/*"]
        UPD_API["/api/update/* and apply_pending_update.py"]
    end

    BRIDGE_API --> FS_API
    BRIDGE_API --> CLOUD_API
    BRIDGE_API --> TOOLS_API
    BRIDGE_API --> MCP_API
    BRIDGE_API --> AGY_API
    BRIDGE_API --> UPD_API

    FS_API -->|"Path containment + ingest secret scan + AST guard"| WORKSPACE["Project / Cowork Folders"]
    CLOUD_API <-->|"DPAPI Encrypted at Rest (credential_store.py)"| CLOUD_JSON["~/.pai/cloud_ai.json"]
    TOOLS_API -->|"120k char cap + Secret Scan + SemanticGuard"| HUMANIZER["research/humanizer_engine.py"]
    MCP_API -->|"Scrubbed env + ToolBroker confirmation"| MCP_JSON["~/.pai/mcp_servers.json"]
    AGY_API -->|"Spawns bounded agy (no skip-perms) / MultiAgentTeam"| AGY_PROC["Antigravity IDE / agy CLI"]
    UPD_API -->|"Extracts verified ZIP with Ed25519 signature + anti-rollback"| INSTALL_DIR["%LOCALAPPDATA%\\Programs\\HUGUR (or PAI fallback)"]
```

### 2.2 Verify-Loop Code Execution & Sandbox Boundary (`B4`, `B6`)

```mermaid
flowchart LR
    LLM["Local or Cloud Model Output (Untrusted)"] -->|"Candidate Python Code"| AST["Tier-1 AST Guard (ast_guard.py)"]
    AST -->|"Static Pass"| STAGE["Exclusive Staging O_CREAT|O_EXCL (verify_loop.py)"]
    STAGE -->|"Frozen Spec + Hidden Tests Kept in Driver"| DRIVER["Trusted Grader Driver (_pai_hidden_driver.py)"]

    subgraph OS_SANDBOX["Tier-2 OS Isolation Boundary"]
        direction TB
        PROBE["Startup Capability Probe (Fail-Closed Exit 5)"]
        RUNNER["Win32 AppContainer + Job Object / Linux bwrap --unshare-net"]
        WORKER["Untrusted Worker (_pai_hidden_worker.py)"]
        PROBE --> RUNNER --> WORKER
    end

    DRIVER <-->|"Tagged JSON RPC (value_codec.py / core/src/verify_loop.rs)"| WORKER
    WORKER -->|"Constant-Time HMAC-SHA256 Verdict Frame"| DRIVER
    DRIVER -->|"Verified Verdict + Bounded Repair N<=3"| HOST_OUT["User Workspace Output"]

    UNTRUSTED_CODE["Untrusted Task Code"] -->|"Tier-2 WSB Policy (sandbox_policy.py)"| WSB["Windows Sandbox (Networking Disabled)"]
    WSB -->|"Hostile Output Channel: <=256KB results.json"| READER["read_sandbox_results()"]
```

### 2.3 Network Ingestion, Rust Policy Core & Update Trust Root (`B2`, `B3`, `B4`, `B8`)

```mermaid
flowchart LR
    EXT_NET["Internet Hosts"] -->|"URL Request"| URL_POL["url_policy.rs / net_guard.py"]
    URL_POL -->|"Scheme + Canonical CIDR + Redirect Check"| TRANS["raw_http.py (IP Pinned) / urllib"]
    TRANS -->|"Capped Stream + Timeout"| VERIF["data_verifier.py + core/src/ingest.rs"]
    VERIF -->|"Defang Markers + Per-Task Nonce"| ENVELOPE["--- UNTRUSTED DATA BEGIN [<nonce>] ---"]
    ENVELOPE -->|"tainted=True"| BROKER["ToolBroker (capabilities.py)"]
    BROKER -->|"Human Confirmation Required for Risk>=WRITE"| AUDIT["Hash-Chained Audit Log"]

    REL_SIGN["Offline Signer (sign_release.py)"] -->|"Ed25519 Manifest + Constitution Hash"| REL_PKG["Release Bundle"]
    REL_PKG -->|"Verify Signature, Anti-Rollback, TOCTOU"| UPD_CORE["updater.py / core/src/updater.rs"]
    TRUST_JSON["research/trust.json + CONSTITUTION.md"] -->|"Pinned Key + Hash"| UPD_CORE
```

---

## 3. Trust Boundary Inventory

| Boundary ID | Crossing | Untrusted Side | Trusted Side | Implemented Controls | Primary Source Files | Current Status / Known Gaps |
|---|---|---|---|---|---|---|
| **B1** | Browser / WebView / Local Client ↔ Desktop Bridge & Tauri | Browser pages, WebView DOM, `ui://` MCP App iframes, model-streamed `openui-lang` UI blocks, unauthenticated local HTTP callers | `hugur-desktop.exe` (and `pai-desktop.exe` alias), `bridge_server.py`, host filesystem | Per-launch `X-PAI-Token` / `X-HUGUR-Token` via `hmac.compare_digest` on `/api/*` and `/generated_images/*`, strict `Origin` echo (`tauri.localhost` / loopback port) with `Vary: Origin`, loopback `Host` check (403 on mismatch), ephemeral port (`--port 0`), strict Tauri CSP (`tauri.conf.json`, `com.hugur.studio`), startup splash window (`splash.html`, `"main"` hidden until `app_window_ready` with 14s fail-safe watchdog), native OS window chrome with Win32 `DwmSetWindowAttribute` theme sync (`set_window_theme` without bypassing WebView CSP or CloseRequested tray gating), self-hosted offline OpenUI Generative UI renderer (`desktop/openui_bundle/` -> `desktop/ui/assets/openui/openui-bundle.min.js`, `openui_host.js`, `openui_theme.css`, `openui_catalog.py`) with `jitless` Zod v4 validation, `hugurSanitizeHref`/`hugurSanitizeImageSrc` (`data:image/svg` and external `https://` image blocking), `]]>openui:scripts` stripping, `ElementErrorBoundary` fallback, token-authenticated SSE streaming (`GET /api/chat/stream`), and HITL-gated `POST /api/openui/tool_call` (`openui_tools.py`), SEP-1865 `ui://` MCP App host (`mcp_apps_host.py`, `desktop/ui/mcp_app_host.js` rendering built-in `ui://hugur/*` workstation panes via `textContent`-only native Studio DOM matching Light/Dark themes cleanly while rendering external `ui://` resources inside `<iframe sandbox="allow-scripts">` without `allow-same-origin`, enforcing `< 10 MiB` HTML caps, `_meta.ui.csp` `frameDomains: []` / external-connect blocking, and `confirm: true` on mutating `/api/mcp_apps/call` endpoints incl. `ui://hugur/hardware-resource-inspector` & `ui://hugur/eval-replay-matrix`), inline monochrome Hardware & Context Resource Manager controls (`#setting-hw-profile`, `#btn-reclaim-hw-mem`, `#hw-fit-matrix-list`) inside Settings, and DOM link/HTML sanitization via `sanitizeUrl` and `escapeHtml` across Markdown tables/links, graphical visual cards (`renderRichVisualCard`), and Tools Hub views (Web Knowledge + Humanizer & AI Detector heatmap/pattern panels). Covers Deep Think / Cowork lifecycle endpoints (`/api/cowork/tasks/{pause,resume,cancel,graph}`), Virtual Software Office live polling, sprint execution, and control-plane endpoints (`/api/team/{status,cancel,explore,debug,office_control,ticket,hire,budget,routine,para_memory}`), Graphify structural endpoints (`/api/graph/{overview,query,affected,reflect}`), deep hardware/KV telemetry & trace/eval/finetune routes (`/api/hardware/{deep_status,model_fit_matrix,tune_profile}`, `/api/traces/{recent,detail}`, `/api/eval/replay_compare`, `/api/finetune/{build_splits,telemetry}`), `/api/desktop/{dev_server_status,open_preview,open_url,verify_webapp}` (loopback-only URLs for `open_preview`, public-only `http(s)` + `net_guard(allow_private=False)` + offline air-gap block for `open_url`, Win32 fallback, `net_guard` SSRF block in `webapp_verifier.py`, and symlink/secret-screened `_resolve_static_preview_entry` / `_start_or_reuse_static_preview` static workspace preview), `/api/tools/{detect,humanize,grammar,plagiarism,extract_file}` (with 120k-char cap, 10 MiB archive/decompression limit, secret-scan gate before LLM/web queries, and `sanitizeUrl` on matched URLs), `/api/local-server/{status,start,stop,config,logs,logs/clear}` (controlling the isolated OpenAI loopback server), `/api/health`, `/api/system/diagnostics`, `/api/github/*`, and native Explorer image save-as (`POST /api/image/save_as`, validating image magic bytes & filename before writing only to user-picked folders). Single-instance Tauri plugin, path containment on project reads/saves. | `desktop/src-tauri/src/main.rs`, `desktop/src-tauri/tauri.conf.json`, `desktop/ui/splash.html`, `desktop/bridge_server.py`, `desktop/ui/app.js`, `desktop/ui/openui_host.js`, `desktop/ui/openui_theme.css`, `desktop/openui_bundle/src/hugurLibrary.tsx`, `research/openui_catalog.py`, `research/openui_tools.py`, `desktop/ui/mcp_app_host.js`, `research/mcp_apps_host.py`, `research/cowork.py`, `research/humanizer_engine.py`, `research/webapp_verifier.py` | **Mitigated (FINDING-01, FINDING-09, FINDING-12, T44, T50, T53, T55, T56):** Loopback bridge authentication, startup resource gate, strict CORS, CSP, self-hosted OpenUI sanitization/HITL gating, native `textContent` built-in workstation panes, and SEP-1865 iframe sandboxing active. Residual: UI rendering allows `'unsafe-inline'` styles for custom theme variables. |
| **B1b** | Local IDE / OpenAI SDK Client ↔ Isolated OpenAI Loopback Server (`127.0.0.1:1234`) | External local IDE agents (Cursor, Continue, Cline), SDK scripts, or local browser clients when CORS is explicitly enabled | Local inference runtimes (Ollama `127.0.0.1:11434`, `llama-server` GGUF sidecar) | Bound strictly to `127.0.0.1` on a separate configurable port (default `1234`, off by default unless started or `auto_start` enabled), serves `/v1/models` and `/v1/chat/completions` only (`404` on `/api/*`, zero `PAI_BRIDGE_TOKEN` or desktop filesystem exposure), loopback `Host` header validation (`403` on DNS rebinding), optional rotatable `Authorization: Bearer <key>` (`hmac.compare_digest`, persisted in `~/.pai/local_server_config.json` separate from `PAI_BRIDGE_TOKEN`), opt-in scoped CORS toggle (independent of internal bridge `_ALLOWED_ORIGINS`), 16 MiB body cap, and 500-entry bounded request log ring buffer with mandatory `Authorization` header redaction | `desktop/bridge_server.py` (`OpenAILocalServer`, `OpenAILocalHandler`), `desktop/ui/index.html`, `desktop/ui/app.js` | **Mitigated (T56):** Verified by `research/tests/test_openai_local_server.py`. Residual: when `require_auth` is disabled or `cors_enabled` is enabled by the user, any same-host process (or browser tab if CORS is on) can query local inference models on the configured loopback port. |
| **B2** | External Internet ↔ HUGUR Network & Grounding | Remote HTTP servers, DNS responses, redirects, HTML/JSON payloads | `DataVerifier`, `SecureBuffer`, Reasoner prompt | `net_guard.py` / `core/src/url_policy.rs` (87 golden vectors, blocked CIDRs incl. IPv6 transition prefixes), `outbound_policy.py` allowlist + `--offline` + visible log, byte/time caps, `DataVerifier` screening, `internet_service.py` (`filter_relevant_citations` topical overlap gate + full `html.unescape` entity decoding + skip on station-identity/greeting queries) and `graphql_agent.py` SSRF validation via `net_guard` and non-loopback cleartext HTTP rejection. Live GitHub MCP Registry sync (`/api/mcp/registry?refresh=1`) routes exclusively through `_guarded_urlopen` and fails closed offline. Complete offline air-gap mode (`is_internet_enabled()`) immediately fails closed for all web search, live weather, geocoding, grounding, and fact-checking calls with zero socket allocation; interactive UI confirmation modal prompts before disconnect; web search inputs and fact-checking toggle disabled while offline; chat UI supports collapsible/hideable Web Citations toggle. | `research/net_guard.py`, `core/src/url_policy.rs`, `research/outbound_policy.py`, `research/raw_http.py`, `research/network_pipeline.py`, `research/data_verifier.py`, `research/internet_service.py`, `research/mcp_hub.py`, `research/graphql_agent.py`, `desktop/bridge_server.py`, `desktop/ui/app.js` | **Mitigated (FINDING-07, FINDING-13, T36):** SSRF protection, citation relevance filtering, and complete fail-closed offline air-gap enforced across search, weather, GitHub MCP registry sync, and fact-checking services. Residual: `raw_http.py` pins validated IPs while standard `urllib` calls perform standard resolution. |
| **B3** | Local Files / Folders ↔ Ingestion & Context Builder | Local repositories, user documents, CSVs, workspace `SKILL.md` bundles (`.hugur/skills/`, opt-in `.claude/.cursor/skills/`), symlinks/junctions, Graphify AST caches & reflection sidecars | LLM context window, terminal output, export paths | Realpath/junction containment, `is_secret_file` (35+ patterns), `scan_secret_content`, size/file/depth caps, `sanitize_terminal_output` (OSC/C1/bidi strip), cryptographic nonce envelopes (`[[SRC:<nonce>:<src>]]`). Desktop codebase retrieval (`get_project_codebase_context` -> `context_engine.iterative_retrieve_workspace_context`), `graph_bridge.WorkspaceGraphBridge` (AST indexing + community/blast-radius graphs bounded by `HUGUR_MAX_GRAPH_BYTES` <= 512 MiB and `FOLLOW_SYMLINKS=False`), `_handle_project_file_content`, `_handle_project_file_save`, and `PluginBundleManager.load_workspace_skills` / `save_workspace_skill` enforce `is_secret_file`, `scan_secret_content`, symlink/reparse rejection, workspace `is_relative_to` boundary checks, 512 KB source file size caps, `PluginScanner.scan` trust scoring, safe key-value frontmatter parsing, and `ast_guard` on `.py`. `SemanticTopicRouter` (`topic_router.py`) suppresses unrelated open-workspace injection on isolated side-questions. | `research/ingest.py`, `core/src/ingest.rs`, `research/pai.py`, `research/context_engine.py`, `research/graph_bridge.py`, `research/topic_router.py`, `research/plugin_manager.py`, `desktop/bridge_server.py`, `research/multi_agent.py` | **Mitigated (FINDING-04, FINDING-08, T39, T49):** Iterative workspace retrieval, Graphify AST indexing, workspace `.hugur/skills/` discovery, topic-scoped workspace gating, and file endpoints filter secrets, scan instructions, and reject symlink traversal across CLI and Desktop. |
| **B4** | Python Orchestrator ↔ Native Rust / C Launcher & Win32 | Caller environment (`PYTHONPATH`, `HUGUR_CORE_SHA256` / `PAI_CORE_SHA256`), IPC payloads | `hugur-core.exe` / `pai-core.exe`, `hugur.py` / `pai.py`, Win32 telemetry | `launcher.c` (compiled into both `hugur.exe` and `pai.exe`) detects invoked basename to launch `research/hugur.py` or `research/pai.py`, runs BCrypt SHA-256 check of `pai-core.exe` vs root `manifest.json`, clears `PYTHONPATH`/`PYTHONHOME`/`PYTHONSTARTUP`, and sets safe DLL search order; `bridge_server.ensure_hugur_cli_on_path()` provisions `bin/hugur.exe` (or `bin/hugur.cmd` fallback if unsigned/missing) and registers validated CLI directories (`_validate_safe_cli_dir`) in User `PATH` via native `winreg` (`ensure_win32_user_path_dir`); `pai_core_bridge.py` supports `HUGUR_*` env vars with `PAI_*` fallback, shadow differential comparison + `ast.parse` re-check; `#![deny(unsafe_code)]` outside `core/src/win32.rs`. | `packaging/launcher/launcher.c`, `research/pai_core_bridge.py`, `desktop/bridge_server.py`, `core/src/bridge.rs`, `core/src/win32.rs`, `core/src/lib.rs` | **Mitigated (Native CLI) / Partial (Direct Python & `.cmd` Fallback):** Direct `python research/hugur.py` / `research/pai.py`, `desktop/bridge_server.py`, or fallback `hugur.cmd` shims (used only when native `bin/hugur.exe` or root `manifest.json` is absent) bypass `launcher.c` SHA-256 verification; `hardware/` C++ telemetry daemon named-pipe ACL (T9) remains Phase 2 work. |
| **B5** | Orchestrator ↔ Local Ollama & Cloud AI Providers | Untrusted prompts/context, model responses, remote cloud APIs, edited configs, local C++ sidecar weights, binary GGUF headers | Model router, API keys, host RAM/VRAM, KV-cache allocator | `router.py` CLI-only task class + verified catalog allowlist; `thinking_engine.compute_adaptive_context_budget` scales Ollama `num_ctx` by `HardwareTelemetry` tier (clamped `<= 4096` on `COMPRESSED` to bound host OOM); `hardware_deep_probe.py` loads `nvml.dll`/`psapi.dll`/`kernel32.dll` strictly via `LOAD_LIBRARY_SEARCH_SYSTEM32` (never CWD/PATH DLL planting, omitting CLI command lines) to read live CPU ISA, OS Commit Charge (`CommitTotal`/`CommitLimit`), and per-GPU VRAM + WDDM spillover risk; `model_resource_manager.py` validates GGUF binary headers with fail-closed count/string/8 MiB scan caps (`T52`) and computes Overmind `sequence_cap()` KV-cache admission (`--cache-ram`, `--fit-target`, `q8_0`/`q4_0`), plus `reserve_output()` context cascading & 3-Zone prefix determinism (`T54`); `service_manager.py` pinned `%LOCALAPPDATA%\Programs\Ollama\ollama.exe` + WinVerifyTrust + `OLLAMA_HOST=127.0.0.1:11434`; `local_sidecars.py` & `sidecar_installer.py` manage loopback `llama.cpp` (`127.0.0.1:11435` incl. `/slots` & `/metrics` introspection) and `stable-diffusion.cpp` (`sd-cli.exe`) strictly without `PATH` lookup, enforcing Gate 1/Gate 3 admission, zip-slip/symlink/SSRF archive guards, custom `models_path` storage sync, and PNG/JPEG header validation; `cloud_ai.py` encrypts keys at rest via DPAPI (`credential_store.py`), masks keys (`save_model` omits plaintext `api_key`), validates endpoints via `net_guard`, governs multi-agent execution via `assess_team_execution_policy`, and enforces offline air-gap fail-closed blocking. | `research/router.py`, `research/thinking_engine.py`, `research/hardware_telemetry.py`, `research/hardware_deep_probe.py`, `research/model_resource_manager.py`, `research/context_engine.py`, `research/service_manager.py`, `research/local_sidecars.py`, `research/sidecar_installer.py`, `research/config.py`, `research/cloud_ai.py`, `research/credential_store.py`, `research/quota_engine.py`, `research/multi_agent.py`, `research/memory_optimizer.py`, `desktop/bridge_server.py`, `desktop/ui/app.js` | **Mitigated (FINDING-07, FINDING-10, FINDING-11, T36, T40, T52, T53, T54):** Hardware probes reject CWD DLL planting, GGUF headers enforce bounded parsing, KV-cache physics bounds local model offloading, and prefix sorting respects TopicBranch/secret isolation. Residual: remote/keyless AI provider server-side data retention policies are external. |
| **B6** | Reasoner / User Commands ↔ Code Sandboxes, MCP & OS Automation | Model-generated code, external MCP servers (STDIO + HTTP/SSE), custom plugins / `SKILL.md` / `@agent` mentions, `agy` agent, GitHub remotes/APIs, host terminals (`PowerShell`/`CMD`), desktop apps, screen/UIA text | Host OS, user files, credentials, network | `ast_guard.py` (Tier 1), `sandbox_win32.py` (AppContainer + Job Object), `sandbox_linux.py` (`bwrap --unshare-net` + rlimits), fail-closed startup probe, two-process driver/worker + HMAC-SHA256 verdict frame (`verify_loop.rs`), `ToolBroker` (`capabilities.py`). `mcp_client.py` (with `nextCursor` 10-page cap preventing infinite pagination DoS) and `mcp_hub.py` (`BUILTIN_MCP_REGISTRY_CATALOG` curated GitHub official/starred MCP servers incl. `DeepWiki` & `ExcaliFlow` + air-gap/SSRF-gated `sync_github_verified_catalog` + role-scoped `ToolIndex`) scrub child env vars to strict allowlists (injecting vaulted tokens only via DPAPI `MCPVaultManager`), validate remote HTTP/SSE endpoints through `net_guard`, require explicit UI confirmation before adding or spawning registry servers, block unpinned `npx -y` without confirmation and shell interpreters, enforce `MCPServerPolicy` (`read_only`, `lockdown_mode`, `toolsets`), reject secret-harvesting `elicitation` Form schemas, redact secrets/markers from tool/resource outputs (`tainted=True`), and log every call in `ToolFirewall`. `plugin_manager.py` (with safe YAML frontmatter parsing via `parse_skill_md_frontmatter`, symlink-safe workspace discovery under `<workspace>/.hugur/skills/` and opt-in `.claude/.cursor/skills/`, stopword-filtered 3-stage progressive disclosure, and explicit `/<skill-slug>` resolution), `skill_learner.py` (`SkillDistiller` with `assess_workflow_worthiness()`, `distill_workflow_draft()`, `save_distilled_skill()`, literal generalization, Draft Review flow, and Karpathy-style `optimize_skill_with_autoresearch()`), and `agency_registry.py` (`agency_agents_catalog.json` 165 scope-pruned Agency+ECC roles, `ecc_skills_catalog.json` 334 curated/ECC skills, `ecc_commands_catalog.json`) scan all custom, curated/ECC catalog, workspace `.hugur/skills/`, external repo scans, `@mention` persona injections, mutated candidate `SKILL.md` edits, and distilled workflows via `PluginScanner`, `scan_secret_content`, and `defang_envelope_markers` prior to persistence or `<active_agency_agents>` / `<active_explicit_skill>` / `<learned_skills>` / `<ecc_command_workflow>` prompt injection, bounding summoned roles (`<= 5` per turn, `<= 3` per chat panel); `/api/skills/{preview_distill,save_distilled,read,update,optimize}` enforce `X-PAI-Token` (`B1`) and fail-closed scanner gates (`test_mcp_and_plugin_ecosystem.py`, `test_skill_learner_and_coref.py`, `test_awesome_integrations.py`). `finetune_studio.py` & `model_family_spec.py` screen training conversations via `scan_secret_content` + untrusted marker exclusion before writing group-isolated `train/dev/holdout` splits under `~/.pai/finetune/datasets/`, enforce `FamilySpec` assistant-only `-100` loss masking + optional composite-reward Stage-2 `GRPO` RL (`T54`), restrict base recipes to curated allowlists, validate containment under `~/.pai/finetune/`, monitor atomic `telemetry.json`/`stages.jsonl`, and execute QLoRA training only after HITL confirm via `shell=False` inside isolated `~/.pai/finetune_venv`. `trajectory_evals.py` & `replay_simulator.py` run AST-sandboxed deterministic `evaluate(span)` checks (`T51`: prohibiting imports/dunders) and side-effect-free `ReplayToolProvider` comparisons (`EPSILON=0.005`) while `agent_trace_otel.py` scrubs secrets/markers before persisting OTel-GenAI traces under `~/.pai/traces/`. Role-scoped Agent Cards, NEXUS handoff contracts, dynamically routed `@mention` specialist slots, and AI-Code Security Audit / Reality Checker gates in `multi_agent.py` enforce read-only MCP boundaries for Planner/QA roles and reject hardcoded secrets (`CWE-798`), `eval()` sinks (`CWE-95`), and placeholder stubs. `pc_diagnostics.py` executes read-only Wi-Fi (`netsh wlan` without `key=clear`), disk, battery, network, and process checks strictly via `shell=False` argv allowlists, with stdlib `/proc/net/dev` plus optional `ip -j addr show` (`shell=False`) and `/proc/<pid>/status` VmRSS Linux fallbacks for network adapters and processes; `terminal_executor.py` enforces catastrophic/credential blocklists fail-closed, rejects shell chaining on session-scoped workspace allowlists (`allow_prefix_for_session`), manages background dev servers safely (`start_dev_server_task`, `/api/desktop/stop_dev_server`), sanitizes `<propose_terminal>` tags (`extract_proposed_terminal_command`), while scanning & spawning CLI/core/MCP/sandbox workers silently via `research/subprocess_win32.py` (`no_window_kwargs` / `CREATE_NO_WINDOW`) to prevent spurious Win32 console flashes without altering security gates; `cloud_ai.py` + `bridge_server.py` route explicit and natural-language image synthesis safely via Imagen/DALL-E/HF/Cloudflare/Pollinations/AI Horde with magic-byte validation (`_extract_natural_image_prompt`, `_extract_llm_image_action_json`) while blocking non-visual code/website prompts and offline image calls; `github_tools.py` validates Git repo/branch slugs, checks `net_guard` + `is_internet_enabled()`, stores optional PATs via DPAPI (`credential_store`), and gates all mutating Git/GitHub operations behind explicit HITL confirmation; `antigravity_driver.py`, `automation.py`, `desktop_control.py`, and `windows_mcp_server.py` gate OS actions via `ToolBroker` and HITL confirmation. | `research/ast_guard.py`, `research/sandbox_win32.py`, `research/sandbox_linux.py`, `research/sandbox_policy.py`, `research/verify_loop.py`, `core/src/verify_loop.rs`, `research/capabilities.py`, `research/mcp_client.py`, `research/mcp_hub.py`, `research/plugin_manager.py`, `research/skill_learner.py`, `research/agency_registry.py`, `research/agency_agents_catalog.json`, `research/ecc_skills_catalog.json`, `research/ecc_commands_catalog.json`, `research/pc_diagnostics.py`, `research/terminal_executor.py`, `research/github_tools.py`, `research/context_engine.py`, `research/multi_agent.py`, `research/automation.py`, `research/desktop_control.py`, `research/desktop_verifier.py`, `research/windows_mcp_server.py`, `research/desktop_orchestrator.py`, `research/webapp_verifier.py`, `desktop/bin/pai_ui_agent.cs`, `research/antigravity_driver.py`, `desktop/bridge_server.py` | **Mitigated (FINDING-04, FINDING-05, FINDING-06, T33, T37, T39, T42, T43, T47):** MCP transports, plugins/learned skills, ECC skills/commands, `@agent` role summons, read-only PC diagnostics, HITL-gated PowerShell/CMD & GitHub mutations, NEXUS code gates, and UIA/Playwright autonomous verification gated by ToolBroker/ToolFirewall confirmation, CredentialGuard, ActionDeltaVerifier, SSRF guards, PluginScanner, `shell=False` allowlists, DPAPI vault, and HITL modals. Residual: AppContainer is weaker than full hardware-virtualized Hyper-V microVM; approved terminal commands execute with the active user's OS privileges. |
| **B7** | Ephemeral RAM ↔ Persistent Local Storage (`~/.hugur` / `~/.pai` fallback) | Working RAM buffers, swap/pagefile, crash dumps, untrusted session content, reasoning graphs, distilled workflow skills | User privacy, credentials, future prompts | `SecureBuffer` wipe-and-verify (`finally` in `agent_core.py`), `prompt_optimizer.py` bounded `CCRCache` (`max_items=64`, `max_total_bytes=512KB`) & `ContextWindowAssembler` SmartCrusher/TOON compaction, CLI shell `/history` memory-only. `finetune_studio.py` ShareGPT JSONL builder drops secret hits & `UNTRUSTED DATA` tainted turns and normalizes local usernames before writing `~/.pai/finetune/`. `credential_store.py` protects keys at rest using DPAPI (`CryptProtectData`) on Windows with atomic 0o600 fallback on POSIX. `auto_memory.py` (`detect_memory_intent`, `detect_implicit_preferences`) and `skill_learner.py` (`SkillDistiller`, including SHA-256 project-scoped `instincts.json` isolated across workspaces until multi-project promotion) scan and block secrets before persistence and defang XML-like injection markers; `ChatJobManager` persists chat sessions under `~/.pai/sessions/` for dual-layer intra-chat coreference hydration (`resolve_conversational_coreference`). `thought_graph.py` (`ThoughtGraph`, `SubconsciousBlackboard`) and `crash_reasoning_mcp.py` (`CRASHTracker`) sanitize all nodes via `ingest.scan_secret_content` and `defang_envelope_markers` and persist atomically under `~/.pai/cowork/`; `office_control_plane.py` (`OfficeControlPlane`, `ParaMemoryStore`, `TicketBoard`, `BudgetPolicy`) persists org charts, budget caps, activity-gated routines, and 3-layer PARA memory atomically under `~/.pai/office/` while rejecting secret leaks, reserved/invalid role slugs, circular ticket dependencies, and XML/script markers; `cowork.py` enforces `StuckDetectorWatchdog` stall bounds and objective quality + secret checks (`verify_task_quality`). | `research/secure_buffer.py`, `research/agent_core.py`, `research/auto_memory.py`, `research/skill_learner.py`, `research/credential_store.py`, `research/cowork.py`, `research/thought_graph.py`, `research/memory_reflector.py`, `research/crash_reasoning_mcp.py`, `research/conversation_dag.py`, `research/topic_router.py`, `research/skill_eval.py`, `research/office_control_plane.py`, `desktop/bridge_server.py` | **Mitigated (FINDING-08, FINDING-11, T30b, T38, T41, T46, T48, T49):** Sensitive credentials encrypted at rest; auto-memory, learned skills, project-scoped instincts, ConversationDAG branches, ThoughtGraph v2, ReflectionStore (.graphify_learning.json / LESSONS.md), SubconsciousBlackboard, and OfficeControlPlane PARA memory screened for secrets and defanged; long-horizon loops and team call/token budgets bounded. Residual: unswappable RAM zeroization for Python runtime allocations relies on OS page zeroing; chat sessions stored locally in plaintext JSON. |
| **B8** | External Releases & Trust Root ↔ Updaters & Installers | GitHub release JSON, Atom RSS / `expanded_assets` HTML fallback, downloaded `.zip` payloads, staged update files | Install directory (`%LOCALAPPDATA%\Programs\{HUGUR,PAI}`), `trust.json`, `CONSTITUTION.md` | `research/updater.py` & `core/src/updater.rs`: Ed25519 manifest signature, revocation check, anti-rollback version, pinned Constitution SHA-256, per-file SHA-256, TOCTOU check, `trust_root_is_protected()`; `desktop/bridge_server.py` (`PAIUpdateManager`) targets `hirushasuhan/Project-HUGUR`, screens REST API (`api.github.com`) and rate-limit-free `releases.atom` / `expanded_assets` URLs via `net_guard`, caps feeds at `2 MiB` rejecting `<!DOCTYPE`/`<!ENTITY`, restricts extracted download links strictly to `https://github.com/{owner}/{repo}/releases/download/...`, uses numeric SemVer comparison (`beta.10 > beta.2`), fetches `manifest.json` / optional `manifest.sig`, verifies archive SHA-256 + byte size + 250 MiB cap before staging, and registers validated CLI `bin` dirs into `HKCU\Environment\Path` via native `winreg` (`ensure_win32_user_path_dir`); `desktop/ui/app.js` defaults `-beta` builds to `beta` channel when unset and surfaces rate-limit/network errors honestly instead of claiming up-to-date; `desktop/apply_pending_update.py` invokes `research.updater.Updater` whenever `manifest.sig` or `PAI_REQUIRE_SIGNED_UPDATE=1` is present, and for CI-built GitHub releases without `manifest.sig` verifies `manifest.json` SHA-256, SemVer non-downgrade, and traversal/symlink/zip-bomb guards before syncing `ui/`, flat root UI, `assets/`, Tauri binaries, and `research/` modules without overwriting root `manifest.json` with `ui/manifest.json`. `tools/package_release.py` and `packaging/build_*.py` ship both `bin/hugur.exe` and `bin/pai.exe` with `manifest.json` SHA-256 entries, and `tools/create_desktop_shortcut.py` / `tools/update_installed_desktop_pai.py` create `HUGUR Studio.lnk` (`hugur-desktop.exe` + `assets/hugur.ico`). | `research/updater.py`, `core/src/updater.rs`, `core/src/ed25519.rs`, `research/trust.json`, `docs/CONSTITUTION.md`, `desktop/bridge_server.py`, `desktop/ui/app.js`, `desktop/apply_pending_update.py`, `tools/package_release.py`, `tools/create_desktop_shortcut.py`, `tools/update_installed_desktop_pai.py`, `packaging/build_payload.py`, `packaging/build_installer.py`, `packaging/build_portable_zip.py`, `tools/check_pins.py` | **Mitigated (FINDING-03 / Honest Scope):** Verified by `test_updater.py`, `test_updater_differential.py`, and `test_desktop_security.py` (`test_ensure_win32_user_path_dir_validation_and_registry`, `test_apply_pending_update_preserves_root_manifest_over_ui_manifest`, `test_updater_atom_fallback_semver_and_t28_negative_controls`). Signed releases enforce Ed25519 + Constitution verification; CI-built GitHub releases verify HTTPS + `manifest.json` SHA-256 + non-downgrade + archive safety. Residual: CI-built releases lack offline `release.key` Ed25519 signatures unless `PAI_REQUIRE_SIGNED_UPDATE=1` is paired with signed artifacts. |
