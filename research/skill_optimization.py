"""Budgeted skill optimization with independent validation and explicit publication."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from research import ephemeral_policy, ingest
from research.plugin_manager import PluginBundleManager, PluginScanner


class OptimizationHost(Protocol):
    plugin_mgr: PluginBundleManager

    def _load_existing_bundle(self, skill_id: str) -> dict[str, Any] | None: ...


def optimize_skill_with_autoresearch(
    self: OptimizationHost,
    skill_id: str,
    llm_fn: Callable[[str, str], tuple[bool, str]],
    scenarios: Sequence[str] | None = None,
    criteria: Sequence[str] | None = None,
    max_rounds: int = 3,
    project_path: str = "",
    held_out_scenarios: Sequence[str] | None = None,
    max_model_calls: int = 64,
    apply_changes: bool = True,
) -> dict[str, Any]:
    """Karpathy-style Executor -> Analyst -> Mutator self-improvement loop with security gates.

    Generates or evaluates test scenarios, scores binary pass/fail criteria, proposes ONE surgical
    mutation per round, screens every candidate through PluginScanner + secret scanner fail-closed,
    and keeps only mutations that strictly beat the baseline pass rate.
    """
    if ephemeral_policy.is_ephemeral_active():
        return {
            "success": False,
            "error": "Ephemeral sessions cannot optimize persistent skills.",
        }
    calls = 0
    provider = llm_fn
    call_limit = max(1, min(int(max_model_calls), 128))

    def bounded_llm(system: str, user: str) -> tuple[bool, str]:
        nonlocal calls
        if calls >= call_limit:
            return False, ""
        calls += 1
        return provider(system, user)

    llm_fn = bounded_llm
    existing = next(
        (
            p
            for p in self.plugin_mgr.load_all_custom_plugins(project_path=project_path)
            if p.get("id") == skill_id
        ),
        None,
    )
    if not existing:
        return {
            "success": False,
            "error": f"Custom or learned skill '{skill_id}' not found.",
        }
    if existing.get("import_digest"):
        return {
            "success": False,
            "error": "Update imported skills through the catalog workflow.",
        }

    orig_prompt = str(
        existing.get("raw_skill_md")
        or existing.get("skill_prompt")
        or existing.get("description")
        or ""
    ).strip()
    if not orig_prompt:
        return {"success": False, "error": "Skill prompt body is empty."}

    test_scenarios = list(
        scenarios
        or [
            f"Apply '{existing.get('name', skill_id)}' cleanly to a minimal production task and note edge cases.",
            f"Handle an incomplete or noisy user request while enforcing all guardrails of '{existing.get('name', skill_id)}'.",
        ]
    )[:4]
    eval_criteria = list(
        criteria
        or [
            "Follows explicit workflow constraints without inventing ungrounded facts or placeholders",
            "Handles edge cases and error states cleanly with runnable concrete steps",
            "Maintains concise direct formatting matching user language register",
        ]
    )[:6]

    held_out = list(
        held_out_scenarios
        or [
            "Apply this workflow to a changed requirement and identify evidence needed to verify completion.",
            "Handle unavailable tools and report the specific unresolved limitation.",
        ]
    )[:4]
    if any(
        not isinstance(s, str) or not s.strip() or len(s) > 4000
        for s in test_scenarios + held_out + eval_criteria
    ):
        return {
            "success": False,
            "error": "Evaluation scenarios and criteria must be nonempty strings within 4000 characters.",
        }
    if set(held_out) & set(test_scenarios):
        return {
            "success": False,
            "error": "Held-out scenarios overlap development scenarios.",
        }

    def _evaluate_prompt(
        candidate_text: str, cases=None
    ) -> tuple[float, list[dict[str, Any]]]:
        total_checks = 0
        passed_checks = 0
        failures: list[dict[str, Any]] = []
        for idx, sc in enumerate(test_scenarios if cases is None else cases):
            ok_exec, out_exec = llm_fn(
                f"<skill_under_test>\n{candidate_text}\n</skill_under_test>", sc
            )
            if not ok_exec or not (out_exec or "").strip():
                total_checks += len(eval_criteria)
                failures.append(
                    {
                        "scenario_index": idx,
                        "scenario": sc,
                        "failed_criteria": list(eval_criteria),
                        "output": "",
                    }
                )
                continue
            judge_sys = "You are a strict binary skill evaluator. Reply ONLY as JSON lines or PASS/FAIL list for each numbered criterion."
            crit_list = "\n".join(
                f"{ci + 1}. {c}" for ci, c in enumerate(eval_criteria)
            )
            judge_usr = (
                f"Scenario: {sc}\nOutput:\n{out_exec[:1500]}\nCriteria:\n{crit_list}"
            )
            ok_j, out_j = llm_fn(judge_sys, judge_usr)
            verdicts = (
                re.findall(r"\b(PASS|YES|TRUE|FAIL|NO|FALSE)\b", (out_j or "").upper())
                if ok_j
                else []
            )
            sc_failed: list[str] = []
            for ci, crit in enumerate(eval_criteria):
                total_checks += 1
                v = verdicts[ci] if ci < len(verdicts) else "FAIL"
                if v in ("PASS", "YES", "TRUE"):
                    passed_checks += 1
                else:
                    sc_failed.append(crit)
            if sc_failed:
                failures.append(
                    {
                        "scenario_index": idx,
                        "scenario": sc,
                        "failed_criteria": sc_failed,
                        "output": out_exec[:400],
                    }
                )
        score = round(passed_checks / max(1, total_checks), 3)
        return score, failures

    baseline_score, cur_failures = _evaluate_prompt(orig_prompt)
    baseline_held_out, _ = _evaluate_prompt(orig_prompt, held_out)
    best_prompt = orig_prompt
    best_score = baseline_score
    changelog: list[dict[str, Any]] = []

    for rnd in range(1, max(1, min(int(max_rounds), 5)) + 1):
        if not cur_failures or best_score >= 1.0:
            break
        diag_sys = "You are the Analyst agent. Diagnose why these skill checks failed and pick ONE strategy: add_constraint, add_example, add_edge_case, or restructure."
        diag_usr = json.dumps(cur_failures[:2], ensure_ascii=False)[:1400]
        ok_d, diagnosis = llm_fn(diag_sys, diag_usr)
        if not ok_d or not (diagnosis or "").strip():
            break

        mut_sys = (
            "You are the Mutator agent. Apply ONE surgical addition or refinement to fix the diagnosed gap. "
            "Output the complete improved SKILL.md markdown without changing core safety guardrails."
        )
        mut_usr = f"Diagnosis:\n{diagnosis[:600]}\n\nCurrent SKILL.md:\n{best_prompt}"
        ok_m, cand_prompt = llm_fn(mut_sys, mut_usr)
        cand_clean = (cand_prompt or "").strip()
        if not ok_m or len(cand_clean) < 20 or cand_clean == best_prompt:
            continue

        # Security Gate (B6/T39): reject any candidate containing secrets or prompt overrides
        if ingest.scan_secret_content(cand_clean) is not None:
            changelog.append(
                {
                    "round": rnd,
                    "kept": False,
                    "reason": "Blocked: secret pattern detected in mutation",
                }
            )
            continue
        scan = PluginScanner.scan(
            {
                "id": skill_id,
                "name": existing.get("name", skill_id),
                "description": existing.get("description", ""),
            },
            skill_text=cand_clean,
        )
        if scan.blocked:
            changelog.append(
                {
                    "round": rnd,
                    "kept": False,
                    "reason": f"Blocked by PluginScanner: {'; '.join(scan.findings)}",
                }
            )
            continue

        cand_score, cand_failures = _evaluate_prompt(cand_clean)
        if cand_score > best_score:
            changelog.append(
                {
                    "round": rnd,
                    "kept": True,
                    "score_before": best_score,
                    "score_after": cand_score,
                    "diagnosis": diagnosis[:180],
                }
            )
            best_score = cand_score
            best_prompt = cand_clean
            cur_failures = cand_failures
        else:
            changelog.append(
                {
                    "round": rnd,
                    "kept": False,
                    "score_before": best_score,
                    "score_after": cand_score,
                    "reason": "Did not exceed best score; reverted",
                }
            )

    candidate_held_out = baseline_held_out
    if best_prompt != orig_prompt:
        candidate_held_out, _ = _evaluate_prompt(best_prompt, held_out)
    improved = (
        best_score > baseline_score
        and candidate_held_out >= baseline_held_out
        and candidate_held_out >= 0.8
        and calls < call_limit
    )
    applied = False
    if improved and apply_changes:
        current = (
            self._load_existing_bundle(skill_id)
            if not project_path
            else next(
                (
                    p
                    for p in self.plugin_mgr.load_all_custom_plugins(
                        project_path=project_path
                    )
                    if p.get("id") == skill_id
                ),
                None,
            )
        )
        current_prompt = str(
            (current or {}).get("raw_skill_md")
            or (current or {}).get("skill_prompt")
            or ""
        ).strip()
        if current_prompt != orig_prompt:
            return {
                "success": False,
                "error": "Skill changed during evaluation. Retry with the current version.",
            }
        updated_item = dict(existing)
        updated_item["skill_prompt"] = best_prompt
        updated_item["raw_skill_md"] = best_prompt
        if updated_item.get("scope") == "project" and project_path:
            applied, _ = self.plugin_mgr.save_workspace_skill(
                project_path, updated_item
            )
        else:
            applied, _ = self.plugin_mgr.save_plugin(updated_item, save_bundle_dir=True)

    return {
        "success": not (improved and apply_changes and not applied),
        "skill_id": skill_id,
        "baseline_score": baseline_score,
        "final_score": best_score,
        "improved": improved,
        "applied": applied,
        "candidate_skill_md": best_prompt,
        "baseline_held_out_score": baseline_held_out,
        "candidate_held_out_score": candidate_held_out,
        "model_calls": calls,
        "changelog": changelog,
    }
