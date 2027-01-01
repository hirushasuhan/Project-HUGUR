# HUGUR AI — Ready-to-Use Open-Source Launch Kit

> Complete copy-paste assets, starter contributor issues, Awesome-List PR snippets, and technical community announcements for **Project-HUGUR** (`v1.5.3`). Zero emojis, strictly verified specs.

---

## 1. GitHub Repository Settings (Apply in Repo UI)

### About Description (292 characters)
```text
Local-first AI Agent Workstation (Tauri 2.0 + Rust Policy Core + Python). Runs Ollama & llama.cpp with GGUF KV-cache physics, offline air-gap mode, sandboxed code verification, Virtual Software Office (165 roles), Graphify AST maps, Generative UI (openui-lang), and SEP-1865 MCP Apps.
```

### Website URL
```text
https://hirushasuhan.github.io/Project-HUGUR/
```
*(Enable **Settings -> Pages -> Source: GitHub Actions** so `.github/workflows/pages.yml` deploys `website/` automatically.)*

### 20 GitHub Topics
```text
ai-agent, local-llm, tauri, rust, python, ollama, llama-cpp, mcp, model-context-protocol, desktop-app, windows, generative-ui, multi-agent, privacy-first, air-gapped, sandbox, gguf, developer-tools, open-source-ai, autonomous-agents
```

### Social Preview Banner
Upload `public/hugur-social-preview.png` (`1280 x 640 px`) under **Settings -> General -> Social preview**.

---

## 2. Recommended Contributor Labels

Create these labels under **Issues -> Labels -> New label** before opening starter issues:
- `good first issue` (`#1d76db`) — Self-contained tasks for first-time contributors
- `help wanted` (`#0e8a16`) — Community-welcomed enhancements
- `cross-platform` (`#5319e7`) — Linux and macOS parity improvements
- `mcp-apps` (`#006b75`) — SEP-1865 `ui://` panes and OpenUI cards
- `conformance` (`#d93f0b`) — Shared Rust/Python golden vectors and fuzzing

---

## 3. Five Ready-to-Open `good first issue` Templates

### Issue 1 — `[good first issue]: Add Linux Wayland / X11 window title telemetry support in desktop_control.py`
```markdown
**Summary:** Windows UIA inspection (`pai_ui_agent.cs`) exposes active window geometry cleanly on Windows, while Linux support in `research/desktop_control.py` can be extended for Wayland/X11 window enumeration.
**Scope:**
- Detect active desktop session (`XDG_SESSION_TYPE`) cleanly without requiring admin privileges.
- Route metadata strictly through `ingest.defang_envelope_markers()` (`T37`).
- Add unit tests with mocked subprocess outputs in `research/tests/test_desktop_control.py`.
```

### Issue 2 — `[good first issue]: Add read-only OpenUI network adapter Query() tool in openui_tools.py`
```markdown
**Summary:** Expose a safe read-only `hugur_network_adapters_report` tool inside `READONLY_BUILTIN_TOOLS` (`research/openui_tools.py`) backed by `pc_diagnostics.py`.
**Requirements:**
- Read-only (`Risk.READ`), secret-scrubbed via `_scrub_payload()`, no credential keys (never `key=clear`).
- Add negative-control and schema assertions to `research/tests/test_openui_integration.py`.
```

### Issue 3 — `[good first issue]: Add adversarial IPv6 transition & port edge vectors to conformance.py`
```markdown
**Summary:** Expand `research/conformance.py` URL vectors and verify parity between Python `research/net_guard.py` and Rust `core/src/url_policy.rs`.
**Acceptance:** Both `cargo run -- --conformance ../research/conformance` and `python research/conformance.py --fuzz 10000 --seed 42` pass with 0 mismatches.
```

### Issue 4 — `[good first issue]: Contribute calibrated hardware profiles for consumer GPUs/iGPUs`
```markdown
**Summary:** Expand `research/model_profiles.json` with cold-start RAM/VRAM delta benchmarks collected following `docs/MEASUREMENT_PROCEDURE.md` on 8 GB / 16 GB / 24 GB laptops and desktops.
```

### Issue 5 — `[good first issue]: Add keyboard navigation focus rings to HUGUR Studio Settings inspector`
```markdown
**Summary:** Ensure all inline hardware profile dropdowns and buttons in `desktop/ui/index.html` and `desktop/ui/style.css` include clear high-contrast `:focus-visible` outlines across both Dark and Light monochrome themes.
```

---

## 4. Curated Awesome-List Pull Request Snippets

*(Strictly verify each target repo's `CONTRIBUTING.md`, alphabetical sorting, and link rules before submitting a single-purpose PR.)*

- **`tauri-apps/awesome-tauri`:**
  `- [HUGUR AI](https://github.com/hirushasuhan/Project-HUGUR) - Local-first AI workstation combining a Tauri 2.0 shell, a Rust policy core, GGUF KV-cache physics, offline air-gap isolation, and MCP/OpenUI support.`
- **`punkpeye/awesome-mcp-servers` (Clients / Hosts section):**
  `- [HUGUR Studio](https://github.com/hirushasuhan/Project-HUGUR) - Native Windows desktop client and MCP Hub supporting STDIO, Streamable HTTP/SSE, DPAPI token vaulting, ToolFirewall scanning, and SEP-1865 ui:// MCP Apps.`
- **`rust-unofficial/awesome-rust` (Applications / AI):**
  `- [HUGUR AI](https://github.com/hirushasuhan/Project-HUGUR) - Hybrid Tauri 2.0 desktop shell and Rust policy core enforcing tier budgeting, URL SSRF checks, verify-loop HMAC verdicts, and Ed25519 release verification.`

---

## 5. Community Launch Drafts

### Hacker News (`Show HN`)
**Title:**
`Show HN: HUGUR AI – Local-first Tauri + Rust AI workstation with GGUF KV physics and air-gap mode`

**First Comment:**
> Hi HN, I built HUGUR AI (Project-HUGUR) because I wanted a local-first AI workstation that behaves like systems software instead of a glorified browser wrapper.
>
> Key architectural choices:
> - Rust Policy Core (`core/`, `#![deny(unsafe_code)]` outside `win32.rs`) enforcing URL SSRF CIDR rules, ingestion secret scanning, and verify-loop HMAC verdict checks — differential-fuzzed against the Python orchestrator (`43,330` cases per seed, 0 mismatches).
> - Deep Hardware Telemetry (`LOAD_LIBRARY_SEARCH_SYSTEM32`-pinned NVML/DXGI + OS Commit Charge) paired with a pure-Python GGUF header parser computing exact KV-cache memory footprints before loading models on consumer laptops.
> - Topic-Branched Conversation DAG (`<15ms` routing) and offline Graphify AST clustering so unrelated mid-chat questions stop poisoning engineering context.
> - Self-hosted offline Generative UI (`openui-lang` with jitless Zod v4) + SEP-1865 `ui://` MCP Apps + fail-closed `AIRGAP_OFFLINE` mode.
>
> Everything is MIT-licensed and documented with a 55-entry threat register (`docs/THREAT_MODEL.md`) and STRIDE analysis. Feedback from Rust, Tauri, and local-LLM builders is very welcome.

### Reddit (`r/LocalLLaMA`)
**Title:**
`[Open Source] HUGUR AI v1.5.3: Tauri + Rust local AI workstation with pure-Python GGUF KV-cache physics, offline OpenUI & true Air-Gap mode`

**Body Outline:**
- Highlight problem: Windows RAM/WDDM shared-VRAM thrashing when loading GGUF weights, context bleed across side questions, and opaque cloud fallbacks.
- Show solution: System32 hardware probe + `sequence_cap()` KV calculator + `llama-server`/`sd-cli`/Ollama orchestrator + fail-closed `AIRGAP_OFFLINE` + `<15ms` Topic DAG + MIT license.
- Link directly to `https://github.com/hirushasuhan/Project-HUGUR` and `docs/FEATURES_AND_DIAGRAMS.md`.

### Reddit (`r/tauri` / `r/rust`)
**Title:**
`Built HUGUR Studio with Tauri 2.0 + a #![deny(unsafe_code)] Rust policy core differential-fuzzed against Python`

**Body Outline:**
- Highlight hybrid IPC design: Tauri WebView2 (strict CSP, Win32 `DwmSetWindowAttribute` dark/light chrome sync) <-> authenticated loopback bridge (`X-HUGUR-Token`, `--port 0`) <-> Rust `hugur-core` (`tier.rs`, `url_policy.rs`, `ingest.rs`, `verify_loop.rs`, `updater.rs`).
- Highlight cross-language golden conformance vectors + CI differential testing on Windows and Linux.

<!-- ai-bot-smoke-test -->
