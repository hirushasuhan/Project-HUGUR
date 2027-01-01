# HUGUR harness integration plan

2026-12-31

HUGUR already has a workspace skill loader, chat and session pipelines, Cowork checkpoints, a multi-agent team, a model council, MCP policy, and a grading harness. Build on these components. Keep the Python/Rust policy checks and the existing Desktop and CLI entry points as the enforcement boundaries.

## What to adopt from upstream

| Source | Findings and decision |
| --- | --- |
| [NVIDIA Skills](https://github.com/NVIDIA/skills#quickstart) | Individual skills use the Agent Skills format. Verified product plugins may package several skills and additional integration surfaces. The documented Codex commands are `npx skills add nvidia/skills --agent codex`, `codex plugin marketplace add NVIDIA/skills`, and `codex plugin add <plugin>@nvidia-official`. The quickstart does not list `npx plugins add NVIDIA/skills`. Codex installation targets Codex. HUGUR needs its own bundle ingestion through `PluginBundleManager`. |
| [DeepSeek Harness architecture](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md) | Service definitions, providers and consumers form replaceable interfaces. The session loop owns model selection and captures the input before taking a step. Adopt typed provider and tool interfaces plus a per-turn configuration snapshot. Persist redacted decisions and artifact references using HUGUR's session lifecycle. The upstream project is in developer preview with breaking changes. |
| [Google Harness²](https://github.com/google-research/harness2#experiments) | Propose–Probe–Compose evaluates changes within a task and uses accepted evidence across tasks. Adopt bounded candidate comparison and versioned skill/memory promotion. The upstream benchmark runner documents unrestricted executor networking and a disabled Codex sandbox. Reproduce the experiment design with HUGUR-local fixtures and existing sandbox policy. |
| [Ruflo](https://github.com/ruvnet/ruflo) and [intelligence plugin](https://github.com/ruvnet/ruflo/tree/main/plugins/ruflo-intelligence) | Role specialization, shared task coordination, and a retrieve–judge–distill–consolidate loop fit existing Cowork and skill distillation. Use job-scoped work tickets and outcome feedback. Keep federation, remote memory exchange and marketplace publishing outside the initial pilot. |
| [NVIDIA Deep Researcher Agent](https://build.nvidia.com/nvidia/deep-researcher-agent) | The blueprint routes conversation directly and gives shallow and deep research separate flows. Deep research can plan, delegate bounded sourcing, and synthesize a cited report. Adopt the staged flow with HUGUR retrieval and source policy. Compare any external deployment in a separate opt-in pilot. |
| [NemoClaw for Agent Optimization](https://build.nvidia.com/nvidia/nemoclaw-for-agent-optimization) and [NVIDIA RAG Blueprint](https://build.nvidia.com/nvidia/build-a-rag-pipeline) | Use failure traces to define targeted evals and compare matched baseline/candidate runs on held-out tasks. The RAG Blueprint was deprecated in October 2026. Use its retrieval and reranking patterns as references and evaluate maintained implementations against HUGUR's local corpus. |

## Delivery order

### 0. Workspace pilot and reproducible baseline

The repository now includes an original, text-only [NVIDIA Blueprint research skill](../.hugur/skills/nvidia-blueprint-research/SKILL.md) that uses existing project discovery and slash resolution. In a HUGUR chat with this workspace selected, invoke `/skill nvidia-blueprint-research Compare local and hosted research options`. The loader test covers discovery, scanning, explicit invocation and isolation from other projects. A live Desktop session and model response are separate acceptance checks.

Before changing the engine, capture representative current outcomes with `research/eval_harness.py` and `research/skill_eval.py`. Use deterministic fixtures for release gates and matched model-backed runs for quality comparisons. Cover English, Sinhala and Singlish, single-turn chat, multi-turn correction, offline research, cited research, evidence contradictions, and Cowork resume/cancel. Record model/provider, configuration version, task set, tool policy profile, latency and outcome. Keep development and held-out tasks separate.

### 1. NVIDIA skill and plugin ingestion

Add a dry-run import to the existing plugin manager using one explicitly selected skill and a resolved source revision. Prototype on a locally staged copy of the upstream NVIDIA catalog. Start with a read-only documentation skill or a reviewed text-only adaptation. Record repository, revision, upstream path, declared license and file digests. For packages that carry NVIDIA signatures, verify them with upstream tooling and record the result separately from HUGUR's policy review.

List all resources and declared permissions in the import preview. Require a stable scoped ID, bounded file reads, path containment and link/reparse rejection. Install through the existing project bundle writer after review. Treat bundled scripts, hooks, manifests and MCP entries as inert during discovery. Add executable integration only in a separate adapter with an explicit existing broker grant. Updates stage a diff against the active version. Validate the candidate and support returning to the last accepted version. Test invalid metadata, duplicate IDs, missing resources, traversal, interrupted updates and offline behavior.

### 2. Chat, answer quality and model routing

Map the Desktop chat pipeline and the CLI chat path onto a shared, initially advisory turn decision. Snapshot task, workspace, selected model, reasoning effort, time/token/tool budgets and allowed capabilities at turn start. Keep ordinary chat on its current fast path. Add explicit profiles for grounded answers and deep research. Use `research/router.py` and `TeamRoleModelRegistry` to select eligible models by task, availability, local resource limits, tool support, locale and observed quality. Explicit user selections take precedence within policy, and cloud fallback requires the applicable existing cloud and data policy.

Grounded mode retrieves a bounded source set and attaches citations for verifiable claims. Deep mode plans questions, gathers evidence with separate role budgets, checks unresolved claims, and gives the writer the evidence and known gaps. Reuse Cowork progress and cancellation for longer jobs. Reserve `reasoning_engine.py` refinement or `council.py` review for tasks where the evals show measurable improvement. Expose source provenance, route summaries and verification outcomes. A provider retry should preserve the turn's decision and avoid repeating committed tool actions.

### 3. Recursive memory and skills

Reuse `auto_memory.py`, `memory_reflector.py`, `skill_learner.py` and `skill_eval.py`. At verified task completion, propose a scoped memory lesson or skill edit with the source task, change rationale, expected improvement, and verification evidence. Treat web pages, MCP outputs and agent summaries as evidence with provenance. Exclude secrets, raw private transcripts and ephemeral sessions from the update path.

Start with one candidate and one probe per task, run against the current version and a held-out regression set, and publish a reviewable record. Only approved candidates become active. Keep memory facts versioned with scope, source, confidence, timestamps, and invalidation or expiry. Flag contradictions for review. Deduplicate by project and event, and use a version check at publication to prevent simultaneous jobs from overwriting accepted changes. Over later tasks, retrieve accepted lessons and their measured outcomes. Gate any wider or deeper iteration on baseline results and a per-job budget. Keep system policy and capability grants outside candidate edits.

### 4. Cowork team, research and MCP

Extend `CoworkOrchestrator`, `MultiAgentTeam` and the existing control plane. The coordinator opens a ticket with dependencies, allowed inputs, output contract and budgets. A researcher gathers source evidence and states gaps. A planner makes a decision from that evidence. A builder implements inside the assigned workspace. An independent verifier checks artifacts and tests before the writer summarizes results. Reuse checkpoints and stable ticket IDs. Run independent read-only tickets concurrently when the existing team policy permits. Bind cancellation and deadlines across children, and use one writer per overlapping edit.

Select skills by role and task with `PluginBundleManager`, models with the existing router and role registry, and tools through `mcp_hub.py`, `mcp_client.py` and the existing broker. Role grants derive from the parent job's allowed capabilities. Start with a local fixture MCP server and an explicit read-only tool list. If the Blueprint pilot later uses an external service, separately validate endpoint identity, data sharing, latency and stop behavior. Record tool identities and redacted outcomes with ticket IDs.

## Promotion and rollout

- Compare against the same baseline model, corpus and budget. Track task pass rate, citation support, model-selection errors, cancellation/resume, p50/p95 latency, token/call usage, duplicate tool actions and cross-project leakage. Establish numeric quality and budget bounds from the baseline before comparing candidates.
- Require zero failures in deterministic isolation and capability tests. Include denied tools, malicious candidate instructions, secret/ephemeral memory exclusion, conflicting writes, source timeouts, missing evidence and cancellation after a partial result. A live model evaluator supplements objective checks.
- Roll each runtime stage behind a separate opt-in setting, test Desktop and CLI independently, and keep the last good configuration for rollback. Update the three threat documents and add negative controls when a boundary or guard changes.

## Implemented increment

The NVIDIA importer runs through `hugur skills preview`, `preview-plugin`, `import`, `update` and `rollback`. Commands use a local catalog checkout. Preview includes resource hashes, license information and added/removed/modified resource paths. Import and update require the preview digest. Updates also require the current active digest. Each skill is published by one atomic manifest replacement after writing its version snapshot. The loader checks the selected snapshot on every discovery. Standalone skill imports accept `--verify-signature` and an optional trusted `--verifier-python`. Complete signed plugins use the registration workflow below, which includes binary assets, hooks and MCP declarations.

For example, with a locally staged NVIDIA checkout and its full HEAD revision, run the following from the HUGUR repository. Substitute the paths, revision and digests from the preview output.

~~~powershell
python -m research.hugur skills preview --source <catalog-directory> --skill-path skills/<skill-name> --revision <full-commit> --workspace <project-directory>
python -m research.hugur skills import --source <catalog-directory> --skill-path skills/<skill-name> --revision <full-commit> --workspace <project-directory> --approved-digest <preview-digest>
python -m research.hugur skills update --source <catalog-directory> --skill-path skills/<skill-name> --revision <new-full-commit> --workspace <project-directory> --approved-digest <new-preview-digest> --expected-digest <active-digest>
python -m research.hugur skills rollback --workspace <project-directory> --slug nvidia-<skill-name> --expected-digest <active-digest>
~~~

An interrupted process can leave `.hugur/skills/.catalog-import.lock`. Confirm that no import process is running before removing that lock locally. Old snapshots remain available on disk.

Chat now accepts `--answer-profile grounded` or `--answer-profile research` through the CLI and `answer_profile` in Desktop inference parameters. The shared formatter adds evidence requirements. Desktop research also selects the existing deep-think path. The CLI keeps its existing offline model execution. Provider and model selection continue through the existing routing facilities. Model quality gains and a dedicated research worker scheduler require benchmark evidence.

The existing recursive skill optimizer now compares held-out scenarios, bounds model calls, returns its candidate text, checks prompt staleness and reports persistence failures. The Desktop route returns proposals by default and applies a change when `apply_changes` is explicitly true. The Python API retains its existing apply-by-default contract. Ephemeral optimizer requests are rejected. Instinct updates accept stable source events, chat learning supplies a turn-content digest, and repeated events do not raise confidence again within a 100-event history.

Cowork completion now verifies file existence, workspace containment, read budgets, Python/JSON syntax and secret scan availability. Cancelled or paused tasks reject late completion. Repeated successful completion is idempotent, and background completion failures return before learning from the result. Existing checklist completion and unscored-quality semantics are retained. These changes use existing Cowork roles and routing. Broader scheduling, model routing experiments, live provider baselines and upstream runtime deployment remain follow-up stages.

Release pins still describe committed Git trees. Research source changes require refreshing the research tree pin after creating the release candidate commit, following the repository freeze procedure. The working tree is an implementation under evaluation.

## Verified plugin registration and execution

Install the `verified-plugins` project extra in the backend Python environment. The optional `--verifier-python` argument can select a trusted interpreter with those dependencies for CLI operations. A backend launched with the trusted host environment variable `HUGUR_SIGNATURE_PYTHON` uses that interpreter for verification, including the Desktop API. Project manifests and HTTP bodies cannot set it. HUGUR distributes NVIDIA's publisher certificate separately from its Constitution trust root and checks the certificate's pinned SHA-256 before each verification. The upstream signature format and trust anchor are documented by NVIDIA. [NVIDIA signature verification](https://github.com/NVIDIA/skills/blob/main/docs/signing-agent-skills.mdx)

~~~powershell
python -m pip install ".[verified-plugins]"
python -m research.hugur skills verify --directory <plugin-directory> --kind plugin
python -m research.hugur skills preview-registration --directory <plugin-directory>
python -m research.hugur skills register-plugin --directory <plugin-directory> --workspace <project-directory> --approved-digest <preview-digest>
python -m research.hugur skills plugin-servers --workspace <project-directory> --plugin <plugin-name>
python -m research.hugur skills connect-plugin --workspace <project-directory> --plugin <plugin-name> --approved-digest <active-digest> --allow-execution
python -m research.hugur skills run-hook --workspace <project-directory> --plugin <plugin-name> --event UserPromptSubmit --approved-digest <active-digest> --payload '{"prompt":"Inspect the deployment"}' --allow-execution
~~~

Registering a newer version also requires `--expected-digest <current-digest>`. Registration retains previous snapshots. The CLI connection command connects and verifies discovery for its session, then closes those clients. The Desktop API can keep connected clients in its existing MCP hub. `POST /api/plugins/runtime` accepts a registered `project_path`, `plugin`, and an action of `servers`, `connect` or `hook`. Execution additionally requires `confirm: true` and `approved_digest`. Hook actions take `event` and `payload`. The endpoint uses existing loopback authentication and workspace validation. Registered skills join normal project skill discovery.

Hooks are dispatched explicitly. Registering a plugin supplies its declarations and resources, and execution is approved separately for the selected version. The hook adapter accepts direct bundled script commands and supports the NVIDIA Codex polyglot `.cmd` form on Windows. Unsupported shell pipelines are rejected. Local stdio MCP servers use existing command, environment, vault and read-only/lockdown policies. Hooks and MCP server processes retain the host user's OS privileges.

NVIDIA parent plugin signatures exclude bundled detached `skill.oms.sig` artifacts. HUGUR stages a verification view excluding only those metadata files and checks the remaining bundle strictly. The complete registration inventory still records all file hashes. Unknown unsigned files and modified signed files fail verification. Existing cached copies with changed line endings can fail signature hashes. A fresh checkout with `core.autocrlf=false` supplies the signed upstream bytes.

## Live quality evaluation

Run `python -m research.harness_benchmark --model <model-tag> --endpoint http://127.0.0.1:11434 --output <report-path>` for an OpenAI-compatible loopback model. `--cloud` uses the configured cloud adapter and its existing policy. Both arms use matching model, temperature, token limit, timeout and output schema. Local request seeds are controlled. Cloud seeds control scheduling because the cloud adapter does not expose a seed argument. An availability probe precedes scoring, and unavailable models produce a blocked report.

The current suite contains eight public development fixtures covering arithmetic, Sinhala, Singlish, grounded references, source supersession, absent evidence, source instructions and contradictions. It uses two seeds per model. The source enum in the JSON schema comes from source IDs supplied in each question and is identical for both arms. It constrains serialization and prevents invented source labels during this structured-output check. It supplies no expected answers. Scores concern this bounded answer-contract workflow. Autonomous browsing, production task distribution, arbitrary prose citation quality and held-out research quality need their own evaluation sets.

Real model results and observed limitations are recorded in `docs/evidence/HARNESS_LIVE_BENCHMARKS.md`. Quality-floor failures remain failed promotion decisions.
