# HUGUR AI — Feature Architecture & System Diagrams Reference

> Deep-dive visual architecture reference for every major subsystem in **HUGUR AI** (`v1.5.2` – `v1.5.3-beta.6`). All diagrams reflect implemented modules and verified boundaries in [ARCHITECTURE.md](ARCHITECTURE.md), [TRUST_BOUNDARY_DIAGRAM.md](TRUST_BOUNDARY_DIAGRAM.md), and [THREAT_MODEL.md](THREAT_MODEL.md).

---

## 1. End-to-End Hybrid Workstation Architecture

HUGUR AI separates desktop presentation, compiled Rust security policy, and Python agentic orchestration across isolated local boundaries:

```mermaid
flowchart TB
    USER(["User / Developer"])
    USER -->|"Desktop GUI"| TAURI["HUGUR Studio (Tauri 2.0 WebView2 + Strict CSP)"]
    USER -->|"Terminal / Scripts"| LAUNCHER["Native CLI Launcher (hugur.exe / pai.exe, BCrypt SHA-256)"]

    TAURI <-->|"127.0.0.1:port HTTP/SSE + X-HUGUR-Token / X-PAI-Token"| BRIDGE["Local Loopback Bridge (desktop/bridge_server.py)"]
    LAUNCHER -->|"Cleaned Env"| CLI["CLI & Interactive Shell (hugur.py / pai.py / shell.py)"]

    BRIDGE <-->|"stdin/stdout JSON-RPC"| RUST["Rust Policy Core (core/: tier.rs, url_policy.rs, ingest.rs, verify_loop.rs)"]
    CLI <-->|"stdin/stdout JSON-RPC"| RUST

    subgraph ORCH["Agentic Orchestration & Context Plane (research/)"]
        TOPIC["SemanticTopicRouter + ConversationDAG"]
        GRAPH["WorkspaceGraphBridge (AST + ReflectionStore)"]
        OFFICE["Virtual Software Office (OrgRoster + TicketBoard + BudgetPolicy)"]
        SKILLS["165 @Mention Roles + 334 ECC Skills + SkillDistiller"]
        OPTIM["Prompt Optimizer (TOON + SmartCrusher + CCRCache)"]
    end

    BRIDGE --> ORCH
    CLI --> ORCH

    subgraph EXEC["Local Inference, Hardware Physics & Isolation"]
        HW["hardware_deep_probe.py + model_resource_manager.py (GGUF KV Physics)"]
        OLLAMA["Local Ollama (127.0.0.1:11434)"]
        SIDECARS["Local C++ Sidecars (127.0.0.1:11435: llama-server, sd-cli)"]
        SANDBOX["Verify Loop Sandbox (AST Guard + Win32 AppContainer / Linux bwrap)"]
        MCP["MCP Hub + ToolBroker + SEP-1865 MCP Apps Host"]
    end

    ORCH <--> HW
    ORCH <--> OLLAMA
    ORCH <--> SIDECARS
    ORCH --> SANDBOX
    ORCH --> MCP
```

---

## 2. Virtual Software Office & Multi-Agent Control Plane

Inspired by organizational agent control planes, `research/office_control_plane.py`, `research/multi_agent.py`, and `research/agency_registry.py` coordinate multi-agent sprints with deterministic locks and hard budget circuit breakers:

```mermaid
flowchart LR
    PROMPT["Prompt / @mention / /office"] --> RESOLVE["Agency Registry (165 roles, <=5 mentions/turn)"]
    RESOLVE --> ROSTER["OrgRoster (Charters + Pause Holds)"]
    ROSTER --> TICKETS["TicketBoard"]
    TICKETS -->|"Single-Owner Atomic Checkout"| LOCK{"Already Claimed?"}
    LOCK -->|"Yes"| ERR409["Fail-Closed HTTP 409 Conflict"]
    LOCK -->|"No"| DAG["Acyclic Blocker Check (blocked_by)"]
    DAG --> BUDGET["BudgetPolicy Check"]
    BUDGET -->|"80% Consumed"| WARN["warning_80 Telemetry Alert"]
    BUDGET -->|"100% Exhausted"| PAUSE["paused_100 Auto-Hold"]
    BUDGET -->|"Within Budget"| TEAM["MultiAgentTeam (Sequential RAM Guard)"]
    TEAM --> SEC["Static CWE Harness (CWE-798, CWE-95, CWE-89, CWE-78)"]
    SEC --> PARA["PARA Memory (Secret-Screened + Defanged)"]
```

**Implemented Modules:** `research/office_control_plane.py`, `research/multi_agent.py`, `research/agency_registry.py`, `research/agency_agents_catalog.json` (165 roles), `research/ecc_skills_catalog.json` (334 skills), `research/ecc_commands_catalog.json` (96 commands).

---

## 3. Semantic Topic Router, Conversation DAG & Coreference Memory

Prevents unrelated mid-session side questions from polluting active engineering threads or attaching unrelated workspace source files:

```mermaid
stateDiagram-v2
    [*] --> IncomingTurn: User submits prompt
    IncomingTurn --> ClassifyTopic: SemanticTopicRouter (<15ms local)
    ClassifyTopic --> SameTopic: High similarity -> Active TopicBranch
    ClassifyTopic --> ResumeTopic: Matches dormant -> Reactivate TopicBranch
    ClassifyTopic --> IsolatedSideBranch: Unrelated -> Spawn new branch (isolated_history = [])
    ClassifyTopic --> SoftBoundary: Transitional -> Attach 1-line anchor

    SameTopic --> WorkspaceGate
    ResumeTopic --> WorkspaceGate
    IsolatedSideBranch --> WorkspaceGate
    SoftBoundary --> WorkspaceGate

    WorkspaceGate --> AttachCodebase: should_attach_workspace() == True
    WorkspaceGate --> SkipCodebase: General Q&A (skip open repo context)
    AttachCodebase --> SecretScreen: scan_secret_content + defang markers
    SkipCodebase --> SecretScreen
    SecretScreen --> [*]: ContextWindowAssembler (TOON + SmartCrusher)
```

**Implemented Modules:** `research/topic_router.py`, `research/conversation_dag.py`, `research/thinking_engine.py`, `research/context_engine.py`, `research/prompt_optimizer.py`.

---

## 4. Graphify Workspace AST Engine & Time-Decayed Reflection Memory

Provides deterministic codebase topology, impact radius analysis, and experience-weighted lessons completely offline:

```mermaid
flowchart TB
    FILES["Workspace Files (FOLLOW_SYMLINKS=False, is_secret_file=False)"] --> SHA["Incremental SHA-256 Cache"]
    SHA --> PARSE["AST Extractor (Python ast + JS/TS/Rust/Go/C/MD)"]
    PARSE --> CLUSTER["Community Clustering (Leiden / Louvain / Label Prop)"]
    CLUSTER --> ANALYTICS["Structural Queries"]
    ANALYTICS --> GOD["god_nodes() (High-Centrality Symbols)"]
    ANALYTICS --> CYCLES["find_import_cycles()"]
    ANALYTICS --> BLAST["blast_radius() (Affected Nodes & Tests)"]

    OUTCOMES["Task Outcomes (useful / dead_end / corrected)"] --> REFLECT["ReflectionStore (memory_reflector.py)"]
    REFLECT -->|"30-Day Half-Life Decay"| WEIGHT["w(t) = 0.5 ^ (age_days / 30)"]
    WEIGHT -->|"Corroborated >= 2x"| PROMOTE["Promote to [Preferred] Lesson"]
    PROMOTE --> OVERLAY["Attach Overlay to query_context()"]
```

**Implemented Modules:** `research/graph_bridge.py`, `research/memory_reflector.py`.

---

## 5. Deep Hardware Telemetry, GGUF Physics & KV-Cache Sizing

Calculates real hardware capacity before model load so multi-billion parameter weights and KV caches do not crash host RAM or WDDM shared GPU memory:

```mermaid
sequenceDiagram
    autonumber
    participant UI as HUGUR Studio / Settings Inspector
    participant Probe as hardware_deep_probe.py (System32-pinned)
    participant GGUF as model_resource_manager.py
    participant Sidecar as local_sidecars.py / Ollama

    UI->>Probe: Request Hardware Snapshot (/api/hardware/deep_status)
    Probe-->>UI: CPU ISA, OS Commit Charge, NVML/DXGI VRAM (null if unreadable)
    UI->>GGUF: Evaluate Model Fit Matrix (/api/hardware/model_fit_matrix)
    GGUF->>GGUF: Parse GGUF Header (magic, ver<=3, <=8MiB scan, T52)
    GGUF->>GGUF: Compute sequence_cap() & q8_0/q4_0 KV Footprint
    GGUF-->>UI: Exact layer offload count, --cache-ram, COMPRESSED/BALANCED/HIGH tier
    UI->>Sidecar: Start Runtime on 127.0.0.1 (Gate 1 & Gate 3 Admitted)
    Note over Sidecar: Idle reaper stops inactive child processes after 300s
```

**Implemented Modules:** `research/hardware_deep_probe.py`, `research/model_resource_manager.py`, `research/model_family_spec.py`, `research/memory_optimizer.py`, `research/local_sidecars.py`.

---

## 6. Generative UI (`openui-lang`) & SEP-1865 MCP Apps Security Flow

Enables streaming interactive UI cards, charts, forms, and live workstation inspectors without exposing WebView DOM or bridge APIs to untrusted HTML/scripts:

```mermaid
flowchart LR
    STREAM["Model SSE Stream (/api/chat/stream)"] --> PARSER["openui_catalog.py"]
    PARSER -->|"Strip ]]>openui:scripts & select prompt tier"| RENDER["Bundled OpenUI Host (Zod v4 jitless)"]
    RENDER --> SAN["hugurSanitizeHref & hugurSanitizeImageSrc (block SVG/remote img)"]
    SAN --> CARD["Interactive Tables, Charts, Tabs & Forms"]
    CARD -->|"Read-only Query()"| TOOLS["openui_tools.py (READONLY_BUILTIN_TOOLS + _scrub_payload)"]
    CARD -->|"State-changing Mutation()"| HITL["showPaiConfirm HITL Modal (confirm: true)"]

    MCP_URI["SEP-1865 ui:// Resource"] --> GATE{"Built-in or External?"}
    GATE -->|"ui://hugur/*"| NATIVE["Monochrome Native DOM (textContent only)"]
    GATE -->|"External ui://"| BOX["<iframe sandbox='allow-scripts'> (no allow-same-origin, frameDomains=[])"]
```

**Built-in Native Workstation Panes:**
- `ui://hugur/thinking-graph-explorer`
- `ui://hugur/desktop-autonomy-live`
- `ui://hugur/skill-eval-viewer`
- `ui://hugur/hardware-resource-inspector`
- `ui://hugur/eval-replay-matrix`

**Implemented Modules:** `desktop/openui_bundle/`, `desktop/ui/openui_host.js`, `research/openui_catalog.py`, `research/openui_tools.py`, `research/mcp_apps_host.py`, `desktop/ui/mcp_app_host.js`.

---

## 7. Closed-Loop Computer Use, Terminal Dock & Writing Tools Hub

### 7.1 Closed-Loop Desktop Control (`Observe -> Plan -> Act -> Verify`)

```mermaid
flowchart LR
    OBS["Observe: UIA Tree + Screen"] --> GUARD{"CredentialGuard"}
    GUARD -->|"Password Manager / .env"| PAUSE["Halt Capture & Require Human"]
    GUARD -->|"Safe Surface"| PLAN{"Needs Visual Grounding?"}
    PLAN -->|"Standard UIA"| ACT_UIA["Win32 UIA Action (pai_ui_agent.exe)"]
    PLAN -->|"Canvas / Chromium"| ACT_ZOOM["DPI-Calibrated Zoom ROI + Click"]
    ACT_UIA & ACT_ZOOM --> DELTA["ActionDeltaVerifier (UIA Hash + ROI dHash Diff)"]
    DELTA -->|"Changed"| NEXT["Advance Step (MAX_STEPS=10, Failsafe 0,0)"]
    DELTA -->|"3 Zero-Delta Stalls"| PIVOT["StuckPivotController: Pivot Strategy or Abort"]
```

### 7.2 Writing Tools Hub (`research/humanizer_engine.py`)

```mermaid
flowchart LR
    INPUT["Text or PDF/DOCX (<=10 MiB / 120k chars)"] --> SCRUB["Secret Scan & Watermark Scrubbing"]
    SCRUB --> DETECT["AI Detector v2.2 (ECOD + COPOD + Cosine-KNN + Ollama Logprobs)"]
    DETECT --> HUMANIZE["Deterministic Rewrite + SemanticGuard Anchor Check"]
    SCRUB --> CHECK["Grammar Checker & Air-Gap-Gated Plagiarism Check"]
    HUMANIZE --> OUT["Diff-Verified, Meaning-Preserved Output"]
```

**Implemented Modules:** `research/desktop_orchestrator.py`, `research/desktop_verifier.py`, `research/webapp_verifier.py`, `research/terminal_executor.py`, `research/github_tools.py`, `research/humanizer_engine.py`.

---

## 8. Observability, Replay Simulation & Skill Evolution Loop

```mermaid
flowchart LR
    RUN["Agent Execution Run"] --> TRACE["TraceCollector (OTel-GenAI JSONL, Secret-Scrubbed)"]
    TRACE --> REPLAY["ReplayToolProvider (3-Tier Match, Side-Effect-Free)"]
    REPLAY --> EVAL["Trajectory Evaluators (Outcome / WeakestStep / Efficiency / AST Sandbox)"]
    EVAL --> COMPARE["Paired Run Comparator (UNMEASURED != 0.0, EPSILON=0.005)"]
    RUN --> DISTILL["SkillDistiller -> SKILL.md + Project-Isolated Instincts"]
    DISTILL --> SKILL_EVAL["Blind A/B Grader + 60/40 Trigger Optimizer"]
```

**Implemented Modules:** `research/agent_trace_otel.py`, `research/replay_simulator.py`, `research/trajectory_evals.py`, `research/ast_chassis_verifier.py`, `research/skill_learner.py`, `research/skill_eval.py`, `research/finetune_studio.py`.
