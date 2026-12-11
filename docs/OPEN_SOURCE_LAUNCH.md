# HUGUR AI — Open-Source SEO, Discoverability & Launch Playbook

This guide provides the concrete execution path to position **HUGUR AI** (`hirushasuhan/Project-HUGUR`) for maximum organic discoverability across GitHub Search, Google Search, and developer communities.

---

## 1. GitHub Repository Metadata & SEO Settings (Day 1)

Apply these directly in **GitHub Repository -> Gear Icon (About)** on `https://github.com/hirushasuhan/Project-HUGUR`:

### Repository "About" Description (Max 350 characters, high keyword density)
> Local-first AI Agent Workstation (Tauri 2.0 + Rust Policy Core + Python). Runs Ollama & llama.cpp with GGUF KV-cache physics, offline air-gap mode, sandboxed code execution, Virtual Software Office (165 roles), Graphify AST maps, Generative UI (openui-lang), and SEP-1865 MCP Apps.

### Website Field
Set to the GitHub Pages portal (deployed by `.github/workflows/pages.yml` from `website/`):
`https://hirushasuhan.github.io/Project-HUGUR/`

### Recommended GitHub Topics (Up to 20 tags)
Copy and add these exact topics so GitHub internal search indexes HUGUR across all relevant ecosystems:
```text
ai-agent, local-llm, tauri, rust, python, ollama, llama-cpp, mcp, model-context-protocol, desktop-app, windows, generative-ui, multi-agent, privacy-first, air-gapped, sandbox, gguf, developer-tools, open-source-ai, autonomous-agents
```

### Community Health & Tab Settings
1. Enable **GitHub Discussions** (`Settings -> Features -> Discussions`) with categories:
   - `Show & Tell` (screenshots, workflows, custom MCP Apps)
   - `Q&A` (troubleshooting local GPU/RAM profiles)
   - `Ideas & Feature Proposals`
2. Add repository labels for external contributors:
   - `good first issue`
   - `help wanted`
   - `cross-platform` (Linux / macOS parity)
   - `mcp-apps`
   - `security`

---

## 2. Social Preview & Visual Proof Assets (Highest Conversion Lever)

GitHub links shared on X, Reddit, LinkedIn, Discord, and Hacker News use Open Graph metadata:

1. **Social Preview Image (`Settings -> General -> Social preview`):**
   - Upload the generated **1280 x 640 px** monochrome banner at `public/hugur-social-preview.png` (featuring `public/hugur-logo-512.png`, `HUGUR AI`, runtime stack, GGUF KV physics, OpenUI + MCP Apps, and T1–T55 security callouts).
2. **Copy-Paste Launch Assets (`docs/LAUNCH_KIT.md`):**
   - Use [LAUNCH_KIT.md](LAUNCH_KIT.md) for pre-written Awesome-List PRs, 5 `good first issue` templates, and Show HN / Reddit launch posts.
3. **Demo GIF / Video Walkthrough (Recommended Addition to `README.md`):**
   - Top-starred agent repos convert 2–4x higher when visitors see the software working within 5 seconds.
   - Record a crisp 20–30 second 1080p MP4/GIF (zero audio needed) showing:
     1. HUGUR Studio Monochrome UI + Hardware & KV Context Inspector (`v1.5.3-beta.5`)
     2. Streaming an interactive `openui-lang` dashboard card
     3. `@mention` multi-agent Virtual Office sprint + Offline Air-Gap toggle

---

## 3. Release Distribution Standards (`v1.5.3` Milestone)

Before announcing broadly, publish a clean GitHub Release (`v1.5.3` stable or highlighted beta) containing:
- Prebuilt `PAI-Setup-<version>-win-x64.exe` (or `HUGUR-Setup-...`) + Portable ZIP
- `SHA256SUMS.txt` checksums in the release body
- Exact copy-paste Quickstart instructions and changelog highlights

---

## 4. Ecosystem & Community Launch Path (Phased Rollout)

### Phase A — Curated "Awesome Lists" (Compounding Long-Term Traffic)
Submit clean, single-purpose Pull Requests strictly following each list's `CONTRIBUTING.md`:
1. **`tauri-apps/awesome-tauri`** — Under Desktop AI / Productivity Apps
2. **`punkpeye/awesome-mcp-servers` or MCP Client directories** — HUGUR's MCP Hub + SEP-1865 `ui://` MCP Apps Host
3. **`e2b-dev/awesome-ai-agents` / `kyrolabs/awesome-agents`** — Local-first multi-agent workstation + sandboxed execution
4. **`rust-unofficial/awesome-rust` / `awesome-selfhosted` (or `awesome-local-ai`)** — Dual Rust/Python policy architecture + Ollama/llama.cpp manager

### Phase B — Technical Launch Posts (High-Intent Developer Audiences)
Tailor the narrative to each community's technical values (never generic marketing hype):

1. **Hacker News (`Show HN`):**
   - *Suggested Title:* `Show HN: HUGUR AI – Local-first Tauri + Rust + Python AI workstation with GGUF KV physics and air-gap mode`
   - *Technical Hook:* Emphasize the Rust `#![deny(unsafe_code)]` policy core, differential fuzzing (`conformance.py --fuzz 10000`), System32-pinned NVML probe, AppContainer/Bubblewrap verify loop, and pure-Python GGUF KV calculator preventing Windows OOM crashes.
2. **Reddit (`r/LocalLLaMA`, `r/tauri`, `r/rust`, `r/opensource`):**
   - `r/LocalLLaMA`: Lead with GGUF header physics (`sequence_cap()`, `q8_0`/`q4_0` KV estimation), Hardware & KV Inspector, Offline Air-Gap mode, and Ollama/llama.cpp/sd.cpp orchestration.
   - `r/tauri` / `r/rust`: Lead with the hybrid Tauri 2.0 + Python Bridge + Rust `pai-core` architecture and cross-language conformance fuzzing.
3. **Product Hunt & Dev.to / Hashnode:**
   - Publish a deep-dive engineering blog post linked to [docs/FEATURES_AND_DIAGRAMS.md](FEATURES_AND_DIAGRAMS.md) explaining *"How we prevented local LLM OOMs and prompt injection using Rust, GGUF header math, and Topic DAGs"*.

### Phase C — Contributor Onboarding Loop
- Tag 5–10 small, self-contained tasks as `good first issue` (e.g., new read-only `openui_tools.py` diagnostic cards, Linux Wayland/X11 window telemetry parity, additional conformance vectors).
- Welcome early testers and pin an introductory "Architecture & First PR" thread in GitHub Discussions.
