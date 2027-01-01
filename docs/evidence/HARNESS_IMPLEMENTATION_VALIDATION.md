# HUGUR harness integration validation

Validation date: 2027-01-01. Local runtime checks used Windows 11 and Python 3.14.0. Mypy uses the repository's Python 3.12/Linux static target. Remote Windows/Linux and Desktop CI were subsequently observed on PR #770; the integration follow-up below distinguishes those results from the initial local checks.

## Delivered behavior

- NVIDIA skill import/update previews bind resource digests and revisions, publish immutable snapshots, compare expected versions, and support rollback. The public NVIDIA certificate is included as package data.
- Full plugin registration verifies the upstream OMS signature, rechecks resources on use, exposes project-scoped skills, and supports approved hooks and local stdio MCP servers. Hook/MCP execution requires a matching active digest and explicit confirmation. The authenticated Desktop route is `POST /api/plugins/runtime`.
- CLI/Desktop answer profiles, deduplicated project learning, budgeted skill optimization with independent validation scenarios, and Cowork artifact/completion checks are integrated with the refactored modules.
- The interrupted interactive rebase completed on `fix-731-rebase`. The original feature stash remains available as a recovery copy.

Usage and implementation scope are described in [HARNESS_INTEGRATION_PLAN.md](../HARNESS_INTEGRATION_PLAN.md). Hooks are dispatched explicitly. Processes retain the host user's OS privileges; process descendants, post-capture output allocation, local filesystem races and retained snapshot growth remain residual risks.

## Live model and publisher checks

The final matched matrix contains 192 scored local Ollama calls across six installed models, with zero request errors. Candidate pass rates were 62.5%, 75%, 50%, 50%, 75% and 75%. All promotion decisions were rejected because the 80% quality floor was not reached. These are public development fixtures, not held-out evidence of general research or autonomous agent quality. See [HARNESS_LIVE_BENCHMARKS.md](HARNESS_LIVE_BENCHMARKS.md) and its JSON reports.

The actual OMS verifier accepted the CUDA Python skill and the full DOCA plugin at catalog revision `8ddc5575d8af8bab9c21dd2641c02e559b1fd6a0`. DOCA registration captured 447 resource files. The verifier rejected both an added unsigned file and a changed signed file. The parent signature verification view excludes only detached child skill-signature metadata; the registration inventory still hashes those files. See [nvidia_signature_verification.json](nvidia_signature_verification.json).

## Runtime artifact provenance

The existing local `pai-core.exe` differed from the approved pin. Its previous bytes were backed up before an atomic replacement from [Rust integration CI run 52983586682](https://github.com/hirushasuhan/Project-HUGUR/actions/runs/52983586682), artifact `18337029787`.

- Downloaded archive SHA-256: `0ecf7f331998c47d0e215de1d57807ba6d9b301ea2c7ca03fec5ead692398046`.
- Approved binary SHA-256: `0d50d231f22a759b9afe5a7d892825b5e52fd5ab9fb7a8d5279e5683cefea37e`.
- The binary passed the current repository's handshake/vector identity check before replacement. The approved binary pin and the Constitution trust root were preserved.

## Initial local validation before current-master integration

| Check | Observed result |
| --- | --- |
| Root unittest discovery after fixes | 359 tests, OK; 1 symlink test skipped because this Windows user cannot create symlinks |
| Import/runtime/benchmark/memory/Cowork/shell/CLI regression group | 165 tests, OK; 0 skips; shell rendering probes are isolated from a live Ollama daemon |
| Python/Rust differential suites with `PAI_USE_RUST_CORE=0` | 104 tests, OK; 4 symlink tests skipped |
| Python/Rust differential suites with `PAI_USE_RUST_CORE=1` | 104 tests, OK; 4 symlink tests skipped |
| Conformance fuzz, seed 42, approved binary | 5,000 tier, 5,000 URL, 23,331 ingest and 9,999 verification cases; 0 mismatches |
| Mypy 2.4.1 ratchet and base monotonicity | Pass; 158 clean modules and 625 inherited errors within decreasing caps |
| Ruff S110/S112 ratchet | Pass; extracted modules stay strict and the inherited count decreases from 229 to 166 |
| Import/cycle/module-size audit | Pass; 0 violations |
| Bridge route and subprocess guards | Pass |
| Approved binary/source pins and threat-model synchronization | Pass against staged validation snapshot `6b5b5672a9d42469e587083ea97ff6751e0e848a` |
| Claims lint and tracked-file secret scan | Pass |

The symlink skips remain unexecuted coverage. No Windows developer-mode or administrator setting was changed to bypass them.

## Reproduction

Install the current hash-pinned dependencies from `tools/requirements-mypy.txt` and `tools/requirements-ruff.txt` (mypy 2.5.0 and Ruff 0.17.8 after integration). Install the locked frontend linters with `npm ci --prefix tools/eslint` and `npm ci --prefix tools/stylelint`. Windows validation needs the existing native verifier/installer prerequisites. Embedded-runtime tests use the official Python embed ZIP only after checking the SHA-256 recorded in `packaging/release_pins.json`.

```powershell
$env:PYTHONIOENCODING = "utf-8"
python -m unittest discover -s tests -q
python tools/check_mypy_ratchet.py --base-ref origin/master
python tools/check_s110_ratchet.py
python tools/check_import_boundaries.py
python research/conformance.py --fuzz 10000 --seed 42
python -m desktop.scripts.validate_bridge_routes
python tools/check_subprocess_win32.py
python tools/check_codeowners_parity.py
python tools/check_trust_root.py
python tools/check_secrets.py
```

For local test processes, inherited `GIT_CONFIG_*` injection was removed from the child environment. This avoids Windows empty-environment-value restoration corrupting temporary-repository fixtures. User Git configuration was not edited. The pinned mypy executable takes precedence over unrelated user-installed versions.

The initial checks used a staged snapshot; changes are now committed and pushed on `fix-731-rebase`. Current branch checks use HEAD. Published release tags are unchanged. Installer/release readiness still requires the project's ordinary reviewed CI and signing workflow.

```powershell
python tools/check_pins.py --ref HEAD
python tools/check_threat_model_sync.py --base origin/master --head HEAD
```

## Windows tools profiles

All Windows tools profiles passed. These profiles cover the same mapped tools modules as the all-profile run; the packaging-linux module set is included in packaging-win32. Profiles ran separately with the local aggregate timeout disabled (`--timeout-seconds 0`), after the combined run reached its 600-second limit. CI timeout configuration was preserved.

| Profile | Executed | Total | Skipped |
| --- | --- | --- | --- |
| core-tools | 133 | 133 | 0 |
| packaging-win32 | 73 | 74 | 1 |
| python-lint | 47 | 47 | 0 |
| trust-root-guard | 135 | 135 | 0 |
| threat-model-sync | 36 | 36 | 0 |
| codeowners-parity | 23 | 23 | 0 |
| unsafe-isolation | 13 | 13 | 0 |
| ui-eslint | 8 | 8 | 0 |
| ui-stylelint | 10 | 10 | 0 |

Totals across these disjoint Windows profiles: 478 executed, 479 total, 1 skipped. The remaining packaging skip requires Windows symlink privileges. The official embedded-runtime positive/negative tests and locked ESLint/Stylelint tests executed.

```powershell
python tools/ci_gate_runner.py tools-suite --profile <profile> --verbosity 1 --timeout-seconds 0
```


## Published branch integration follow-up (2027-01-01)

PR #770 integrates master `48b1c060` without rewriting the published branch. The answer-profile wiring now lives in `inference_params.py` and `chat_pipeline_context.py`; Cowork completion verification lives in `system_cowork.py`, preserving the upstream bridge split. Threat additions use T245-T247 because upstream now owns T244.

The first remote CI run exposed the standalone research-test bootstrap fallback and a mismatched mypy version in freeze-pin metadata. Test bootstraps now support direct discovery and package-relative invocation; the mypy gate/baseline use the upstream locked 2.5.0 toolchain and Ruff uses 0.17.8. Optional NumPy bindings are explicitly typed for the upgraded checker. Local mypy ratchet reports 239 production modules, 196 clean modules and 471 legacy errors, below master's 512. No baseline caps were increased. Desktop architecture discovery excludes generated dependency/compiler output, with a negative control retaining invalid production source.

Remote CI status is recorded on the PR. The trust-root diff guard requires the owner's `trust-root-approved` label for the reviewed governance/package changes; no guard was disabled to bypass that requirement.


Post-integration local regression checks: root discovery ran 386 tests successfully (one Windows symlink-privilege skip); the research/CLI group ran 165 successfully; the combined mypy/S110/workflow/import-boundary group ran 101 successfully. The latter used a child-process environment without inherited `GIT_CONFIG_*` overrides to avoid Windows dropping empty injected config values during test environment restoration. User approval was received and `trust-root-approved` was applied to PR #770. Remote lint additionally exercised an environment without NumPy; the optional bindings now use an explicitly typed dynamic import, verified locally both with and without NumPy available to mypy.


The next Linux full-suite run executed 2,574 tests and found three stale expectations: two sprint completion fixtures declared files without writing them, and the legacy CLI help comparison omitted the new `skills` command. The fixture now writes verified Python artifacts and adds a negative control proving missing artifacts leave the persisted task RUNNING. CLI coverage preserves historical help snapshots, adds `help_chat_profiles.txt`, tests the legacy alias explicitly, and filters the intentional new command before the setup-only comparison. The complete Cowork body-guard/setup regression group then passed 42 local tests. Production artifact checks and test floors were preserved. The preceding Desktop CI workflow and Windows packaging job passed; final branch CI remains authoritative.


Remote [Windows CI run 53117874329](https://github.com/hirushasuhan/Project-HUGUR/actions/runs/53117874329) passed Linux portability (2,537 executed / 2,575 total, 38 allowed skips), Rust core and Windows packaging; [Desktop CI run 53117874313](https://github.com/hirushasuhan/Project-HUGUR/actions/runs/53117874313) passed. Its Windows full suite ran 2,575 tests and reported five Cowork path-validation failures. A lexical workspace alias reproduced the defect locally: canonical root comparison was followed by relative-path derivation against the unresolved artifact spelling. The fix derives relative components against the trusted lexical or canonical workspace root, then applies the existing traversal/reparse and canonical containment checks. Regression coverage accepts relative/canonical/alias artifacts and rejects outside-root and parent traversal paths. The Cowork regression group passed 46 local tests; the completion/alias tests also passed with Rust required. All three threat documents describe this scope and the remaining filesystem-race gap. The PR checks record the final commit's CI outcomes.


PR #770 follow-up: Windows run 53119945945 narrowed the remaining failure to an absolute short-prefix artifact combined with a parent-component workspace spelling. `test_cowork_combined_lexical_and_canonical_workspace_aliases` reproduced this exact combination locally and failed before the fix. The workspace's normalized lexical spelling is now considered alongside its original and canonical spellings, while artifact descendants still pass unchanged through traversal/reparse validation. All 47 Cowork/body-guard regression tests passed with Rust required; the strengthened outside-file negative controls passed separately. Mypy/S110/import/format checks passed without increasing baseline caps. All three threat documents record the same scope and residual races.


Linux run 53123364151 exposed a test-isolation race in the model indexer concurrency fixture: fit enrichment intentionally runs after `_reindex_lock` is released and may inspect metadata again. The fixture now isolates `build_model_fit_matrix` while measuring the two forced scan reads, and asserts that exactly two scan reads occurred. No production indexer lock or test floor changed. All 35 Model Hub tests passed, the concurrency regression passed 20 consecutive runs, and replacing the scan lock with a no-op was rejected by the same test as a negative control.
