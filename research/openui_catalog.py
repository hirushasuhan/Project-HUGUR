"""OpenUI Lang Catalog, Tier-Aware System Prompt Builder & Fence-Aware Safeguards.

Loads component specifications exported from HUGUR's self-hosted OpenUI bundle
(`research/openui_spec.json`), selects a token-budget-appropriate prompt profile
(`off` | `tiny` | `micro` | `compact` | `full`), and provides fence-aware
sanitization and prose extraction for CommonMark & Fact-Checking pipelines.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from research import ingest
except ImportError:
    import ingest


_SPEC_PATH = Path(__file__).resolve().parent / "openui_spec.json"
_SPEC_CACHE: Optional[Dict[str, Any]] = None

_OPENUI_FENCE_RE = re.compile(
    r"```(?:openui-lang|openui)\b[\s\S]*?(?:```|$)",
    re.IGNORECASE,
)
_BARE_ROOT_RE = re.compile(r"(?m)^\s*root\s*=\s*(?:Card|Stack)\s*\(")
_SCRIPTS_MARKER_RE = re.compile(r"(?m)^\]\]>openui:scripts\b[\s\S]*$")
_DSL_ASSIGN_RE = re.compile(r"^\s*(?:\$?[A-Za-z_][A-Za-z0-9_]*)\s*=\s*.+$")

_INTERACTIVE_INTENT_RE = re.compile(
    r"\b("
    r"chart|charts|graph|graphs|plot|histogram|bar\s+chart|line\s+chart|pie\s+chart|area\s+chart|scatter|radar|"
    r"table|tables|spreadsheet|editable\s+table|matrix|compare|comparison|versus|vs\.?|"
    r"form|forms|survey|questionnaire|intake|wizard|dropdown|checkbox|slider|date\s*picker|"
    r"dashboard|kpi|kpis|metrics|breakdown|analytics|statistics|stats|trend|trends|forecast|"
    r"schedule|timeline|steps|tabs|accordion|cards|interactive|visuali[sz]e|visual"
    r")\b",
    re.IGNORECASE,
)

# Ultra-lean prompt (~850 tokens) for COMPRESSED (<=4096 num_ctx) local models
_LOCAL_TINY_PROMPT = """## Interactive UI Mode (openui-lang, Inline)

When charts, tables, forms, or structured cards help the user, output an ```openui-lang fenced block. For plain questions or code editing, reply in normal Markdown without openui-lang.

Syntax rules:
1. One statement per line: `name = Expression`
2. First line MUST be `root = Card([...])`
3. Positional arguments ONLY (never `key: value` named args).
4. Every defined variable (except `root`) must be referenced in `root` or a child.

Allowed components:
- Card(children: Component[]) — root container
- CardHeader(title?: string, subtitle?: string)
- TextContent(textMarkdown: string, variant?: "clear" | "card" | "sunk")
- Callout(variant: "info" | "warning" | "error" | "success", title: string, description: string)
- Table(columns: Col[]) & Col(label: string, data: any[])
- BarChart(labels: string[], series: Series[], variant?: "grouped" | "stacked")
- LineChart(labels: string[], series: Series[], variant?: "linear" | "natural" | "step")
- PieChart(slices: Slice[], variant?: "pie" | "donut") & Series(category: string, values: number[]) & Slice(category: string, value: number)
- Form(name: string, buttons: Buttons, fields: FormControl[])
- FormControl(label: string, input: Input | TextArea | Select)
- Input(name: string, placeholder?: string, type?: "text" | "email" | "number" | "url", rules?: object)
- TextArea(name: string, placeholder?: string, rows?: number, rules?: object)
- Select(name: string, options: SelectItem[], placeholder?: string, rules?: object) & SelectItem(value: string, label: string)
- Buttons(buttons: Button[]) & Button(label: string, action?: @ToAssistant(msg), variant?: "primary" | "secondary")
- FollowUpBlock(items: FollowUpItem[]) & FollowUpItem(text: string)

Example (LineChart + Table):
```openui-lang
root = Card([hdr, chart, tbl])
hdr = CardHeader("7-Day Weather", "Colombo forecast")
chart = LineChart(days, [sHi, sLo], "linear")
days = ["Mon", "Tue", "Wed"]
sHi = Series("Max °C", [30, 31, 29])
sLo = Series("Min °C", [24, 25, 24])
tbl = Table([cDay, cCond])
cDay = Col("Date", ["Mon", "Tue", "Wed"])
cCond = Col("Condition", ["Rain", "Cloudy", "Sunny"])
```
Rules: NEVER pass a title string to LineChart/BarChart (arg 1 MUST be `labels: string[]`); NEVER invent external https:// URLs or `]]>openui:scripts`; if `<grounded_web_context>` provides live numbers, plot those exact numbers rather than illustrative placeholders."""


@dataclass
class OpenUIPromptDecision:
    profile: str  # "off" | "tiny" | "micro" | "compact" | "full"
    prompt_block: str
    estimated_tokens: int
    intent_matched: bool
    reason: str


def load_openui_spec() -> Dict[str, Any]:
    """Load and cache `research/openui_spec.json`."""
    global _SPEC_CACHE
    if _SPEC_CACHE is not None:
        return _SPEC_CACHE
    if _SPEC_PATH.is_file():
        try:
            data = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _SPEC_CACHE = data
                return data
        except Exception:
            pass
    _SPEC_CACHE = {
        "version": "1.0.0",
        "root": "Card",
        "components": {},
        "compact_components": [],
        "micro_components": [],
        "full_prompt": "",
        "compact_prompt": "",
        "micro_prompt": "",
    }
    return _SPEC_CACHE


def select_openui_profile(
    user_prompt: str,
    *,
    ui_mode: str = "auto",
    client_surface: str = "desktop_studio",
    context_tier: str = "BALANCED",
    num_ctx: int = 8192,
    is_cloud: bool = False,
    is_team_mode: bool = False,
    is_council: bool = False,
    is_station_identity: bool = False,
    is_casual_greeting: bool = False,
    tool_names: Optional[List[str]] = None,
) -> OpenUIPromptDecision:
    """Choose the optimal OpenUI prompt profile for the current model & query."""
    mode_norm = (ui_mode or "auto").strip().lower()
    if mode_norm not in ("auto", "interactive", "markdown"):
        mode_norm = "auto"

    if client_surface != "desktop_studio":
        return OpenUIPromptDecision("off", "", 0, False, "non-desktop surface")
    if mode_norm == "markdown":
        return OpenUIPromptDecision("off", "", 0, False, "user selected Text Only mode")
    if is_team_mode or is_council or is_station_identity or is_casual_greeting:
        return OpenUIPromptDecision(
            "off", "", 0, False, "bypassed for team/council/identity/greeting"
        )

    intent_matched = bool(_INTERACTIVE_INTENT_RE.search(user_prompt or ""))
    tier_up = (context_tier or "BALANCED").upper()
    ctx_int = max(1024, int(num_ctx or 4096))

    if mode_norm == "auto":
        if ctx_int <= 4096 or tier_up == "COMPRESSED":
            chosen = "tiny" if intent_matched else "off"
        elif is_cloud or (tier_up == "HIGH" and ctx_int >= 16384):
            chosen = "full" if intent_matched else "compact"
        else:
            # Local BALANCED / larger local models
            if intent_matched and ctx_int >= 12288:
                chosen = "compact"
            elif intent_matched:
                chosen = "micro"
            else:
                chosen = "tiny"
    else:
        # Explicit "interactive" mode
        if ctx_int <= 4096 or tier_up == "COMPRESSED":
            chosen = "tiny"
        elif is_cloud or (tier_up == "HIGH" and ctx_int >= 16384):
            chosen = "full"
        elif ctx_int >= 12288:
            chosen = "compact"
        else:
            chosen = "micro"

    if chosen == "off":
        return OpenUIPromptDecision(
            "off", "", 0, intent_matched, "compressed tier without visual intent"
        )

    spec = load_openui_spec()
    if chosen == "full" and spec.get("full_prompt"):
        raw_prompt = str(spec["full_prompt"])
    elif chosen == "compact" and spec.get("compact_prompt"):
        raw_prompt = str(spec["compact_prompt"])
    elif chosen == "micro" and spec.get("micro_prompt"):
        raw_prompt = str(spec["micro_prompt"])
    else:
        raw_prompt = _LOCAL_TINY_PROMPT

    force_hint = ""
    if mode_norm == "interactive":
        force_hint = (
            "\n\n[Interactive UI Preference Active]: Prefer presenting structured results, "
            "comparisons, data, or multi-step inputs inside a ```openui-lang block (`root = Card([...])`). "
            'Always follow positional signatures (`LineChart(labels, [series], "linear")`, `Table([Col(...)])`) '
            "and plot exact live numbers from `<grounded_web_context>` when provided."
        )
    else:
        force_hint = (
            "\n\n[Data Fidelity]: When `<grounded_web_context>` provides live weather or factual numbers, "
            "plot and cite those exact numbers directly inside OpenUI charts/tables (never invent placeholders)."
        )

    tools_hint = ""
    if tool_names:
        safe_tools = ", ".join(str(t) for t in tool_names[:8] if t)
        if safe_tools:
            tools_hint = (
                f"\n\nAvailable live workstation Query() tools (read-only): {safe_tools}. "
                "Only call tools listed here."
            )

    block = f'<openui_generative_ui_spec profile="{chosen}">\n{raw_prompt}{force_hint}{tools_hint}\n</openui_generative_ui_spec>'
    est_tok = max(1, (len(block) + 3) // 4)
    return OpenUIPromptDecision(
        chosen,
        block,
        est_tok,
        intent_matched,
        f"selected {chosen} for {tier_up}/{ctx_int}",
    )


def sanitize_openui_response(text: str) -> str:
    """Strip disallowed `]]>openui:scripts` blocks and defang untrusted markers."""
    if not text:
        return ""
    cleaned = _SCRIPTS_MARKER_RE.sub("", text)
    cleaned = ingest.defang_envelope_markers(cleaned)
    return cleaned


def strip_openui_blocks_for_prose(text: str) -> str:
    """Extract only human prose from a hybrid Markdown + openui-lang reply for fact-checking."""
    if not text:
        return ""
    stripped = _OPENUI_FENCE_RE.sub("\n", text)
    # Also strip bare un-fenced root = Card(...) blocks if present
    m = _BARE_ROOT_RE.search(stripped)
    if m:
        before = stripped[: m.start()]
        after_lines = [
            ln
            for ln in stripped[m.start() :].splitlines()
            if not _DSL_ASSIGN_RE.match(ln)
        ]
        stripped = (before + "\n" + "\n".join(after_lines)).strip()
    return stripped.strip()


def extract_openui_blocks(text: str) -> List[str]:
    """Return all openui-lang DSL blocks present in a response."""
    if not text:
        return []
    blocks: List[str] = []
    for m in re.finditer(
        r"```(?:openui-lang|openui)\s*\r?\n([\s\S]*?)```", text, re.IGNORECASE
    ):
        body = sanitize_openui_response(m.group(1)).strip()
        if body:
            blocks.append(body)
    if not blocks:
        m_bare = _BARE_ROOT_RE.search(text)
        if m_bare:
            body = sanitize_openui_response(text[m_bare.start() :]).strip()
            if body:
                blocks.append(body)
    return blocks
