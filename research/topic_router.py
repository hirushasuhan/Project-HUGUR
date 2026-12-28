"""Semantic Topic Router & Workspace Isolation Gate (Phase 1 / Plan 03).

Determines in <15ms locally whether a new chat turn:
  - continues the active topic branch (`same_topic`),
  - switches back to an earlier dormant topic (`resume_topic`),
  - starts an unrelated mid-chat side question cleanly (`isolated_side_branch`, zero prior bleed), or
  - sits on a soft boundary (`soft_boundary`, 1-line anchor only).

Also guards `get_project_codebase_context()` and project-scoped skills via
`should_attach_workspace()` so unrelated general questions never inherit random open repo files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

if __package__ == "research":
    from research import ingest
    from research.conversation_dag import ConversationDAG, TopicBranch
    from research.thinking_engine import (
        _CONTINUATION_PHRASE_RE,
        _COREF_FILLER,
        _STRONG_PRONOUN_RE,
        CoreferenceResolution,
        _extract_topic_salience_terms,
        resolve_conversational_coreference,
    )
else:
    import ingest
    from conversation_dag import ConversationDAG, TopicBranch
    from thinking_engine import (
        _CONTINUATION_PHRASE_RE,
        _COREF_FILLER,
        _STRONG_PRONOUN_RE,
        CoreferenceResolution,
        _extract_topic_salience_terms,
        resolve_conversational_coreference,
    )


_EXPLICIT_RESUME_RE = re.compile(
    r"(?:\b(back to|returning to|return to|regarding that earlier|about our earlier|continue the|resume the)\b|"
    r"\b(ara kalin|kalin hadapu|kalin api|kalin prashne|kalin eka)\b)",
    re.IGNORECASE,
)

_MEMORY_RECALL_RE = re.compile(
    r"(?:\b(remember|what did i|what did we|what have we|we talked|we discussed|earlier|previous(?:ly)?|before this|"
    r"our chat|this chat|conversation history|so far|above|remind me|my name|i told you)\b|"
    r"\b(kalin chat|kalin katha|kalin kiwwa|kalin ewa|mathakada|matakada|api katha karapu)\b)",
    re.IGNORECASE,
)

_EXPLICIT_STANDALONE_SHIFT_RE = re.compile(
    r"^\s*(?:"
    r"(?:who|what|when|where|why|how|which)\s+(?:is|are|was|were|did|does|do|can|to|wrote|invented|won|founded)\b|"
    r"(?:explain|define|compare|difference between|summarize|translate|tell me about|write a)\b|"
    r".+\b(?:kiyanne mokakda|kiyanna mokakda|gana kiyanna|gena kiyanna|mokadda|mokakda|explain karanna)\b"
    r")",
    re.IGNORECASE,
)

# Singlish definite-article usage ("Photosynthesis process eka explain karanna") vs bare anaphor ("eeka", "eka gana")
_SINGLISH_DEFINITE_NOUN_EKA_RE = re.compile(
    r"\b[a-z]{4,}(?:\s+[a-z]{3,}){0,2}\s+eka\b(?=.*\b(?:explain|mokakda|kiyanne|define|summarize|karanna)\b)",
    re.IGNORECASE,
)

_EXPLICIT_WORKSPACE_RE = re.compile(
    r"(?:@workspace|@codebase|\b(?:this\s+(?:repo|repository|project|codebase|app|file|folder)|"
    r"our\s+(?:repo|code|codebase|app|project)|in\s+(?:research|desktop|core|src)/|"
    r"mage\s+(?:project|app|code)|ape\s+(?:project|code|repo))\b|"
    r"[\w./\\-]+\.(?:py|js|ts|tsx|jsx|rs|go|c|cpp|h|html|css|json|toml|yaml|yml|md)\b)",
    re.IGNORECASE,
)

_DOMAIN_LEXICONS: Dict[str, Set[str]] = {
    "software_dev": {
        "python",
        "javascript",
        "typescript",
        "react",
        "vue",
        "html",
        "css",
        "rust",
        "cargo",
        "fastapi",
        "flask",
        "django",
        "node",
        "npm",
        "api",
        "endpoint",
        "server",
        "database",
        "sql",
        "sqlite",
        "postgres",
        "bug",
        "error",
        "traceback",
        "exception",
        "function",
        "class",
        "module",
        "test",
        "unittest",
        "pytest",
        "async",
        "await",
        "game",
        "canvas",
        "sprite",
        "shader",
        "webgl",
        "component",
        "state",
        "refactor",
        "git",
        "branch",
        "commit",
    },
    "os_networking": {
        "windows",
        "linux",
        "powershell",
        "cmd",
        "bash",
        "dns",
        "ip",
        "tcp",
        "udp",
        "http",
        "ssl",
        "tls",
        "cert",
        "firewall",
        "port",
        "localhost",
        "proxy",
        "vpn",
        "wifi",
        "router",
        "ethernet",
        "ipconfig",
        "netsh",
        "flushdns",
        "registry",
        "driver",
        "bsod",
        "service",
        "process",
        "pid",
        "memory",
        "cpu",
        "disk",
        "ntfs",
    },
    "pc_automation": {
        "click",
        "screen",
        "window",
        "mouse",
        "keyboard",
        "shortcut",
        "screenshot",
        "browser",
        "playwright",
        "chrome",
        "notepad",
        "whatsapp",
        "telegram",
        "email",
        "desktop",
        "uia",
    },
    "math_science": {
        "photosynthesis",
        "biology",
        "physics",
        "chemistry",
        "quantum",
        "gravity",
        "entropy",
        "calculus",
        "derivative",
        "integral",
        "matrix",
        "eigenvalue",
        "equation",
        "theorem",
        "proof",
        "molecule",
        "cell",
        "mitochondria",
        "orbit",
        "planet",
        "thermodynamics",
    },
    "finance_crypto": {
        "bitcoin",
        "btc",
        "ethereum",
        "eth",
        "crypto",
        "stock",
        "price",
        "usd",
        "lkr",
        "market",
        "inflation",
        "interest",
        "rate",
        "bank",
        "trading",
        "portfolio",
        "tariff",
    },
    "writing_docs": {
        "poem",
        "story",
        "essay",
        "letter",
        "email",
        "translate",
        "sinhala",
        "grammar",
        "summarize",
        "rewrite",
        "tone",
        "docx",
        "pdf",
        "xlsx",
        "presentation",
        "slides",
    },
}

_ROUTER_STOPWORDS: Set[str] = _COREF_FILLER | {
    "please",
    "help",
    "need",
    "want",
    "make",
    "give",
    "show",
    "using",
    "with",
    "from",
    "into",
    "about",
    "there",
    "their",
    "which",
    "would",
    "could",
    "should",
    "fixed",
    "fix",
    "working",
    "work",
    "issue",
    "problem",
    "question",
    "answer",
    "explanation",
    "mokada",
    "karanna",
    "puluwanda",
    "one",
    "oni",
    "gana",
    "gena",
    "mata",
    "oyaa",
    "oya",
}


def _tokenize_topic_terms(text: str) -> List[str]:
    raw_tokens = re.findall(r"[A-Za-z0-9_.\-/]{2,}", (text or "").strip())
    out: List[str] = []
    seen: Set[str] = set()
    for tok in raw_tokens:
        clean = tok.strip(".,!?;:\"'()[]").lower()
        if len(clean) < 2 or clean in _ROUTER_STOPWORDS:
            continue
        if clean not in seen:
            seen.add(clean)
            out.append(clean)
        if "/" in clean or "\\" in clean or "." in clean:
            for sub in re.split(r"[/\\.]+", clean):
                if len(sub) >= 2 and sub not in _ROUTER_STOPWORDS and sub not in seen:
                    seen.add(sub)
                    out.append(sub)
    return out


def infer_query_domain(text: str) -> str:
    tokens = set(_tokenize_topic_terms(text))
    if not tokens:
        return "general_knowledge"
    best_domain = "general_knowledge"
    best_hits = 0
    for domain, lex in _DOMAIN_LEXICONS.items():
        hits = len(tokens & lex)
        if hits > best_hits:
            best_hits = hits
            best_domain = domain
    return best_domain


def compute_topic_overlap(
    query: str, branch: TopicBranch, recent_turns_text: str = ""
) -> float:
    """Computes hybrid 0.0-1.0 similarity between current query and a TopicBranch."""
    q_tokens = set(_tokenize_topic_terms(query))
    if not q_tokens:
        return 0.0

    b_text = " ".join(
        [
            branch.label or "",
            branch.branch_summary or "",
            " ".join(branch.centroid_terms or []),
            recent_turns_text or "",
        ]
    )
    b_tokens = set(_tokenize_topic_terms(b_text))

    # 1. Weighted lexical & entity overlap (Jaccard boosted by recall against query)
    inter = q_tokens & b_tokens
    if b_tokens:
        recall_q = len(inter) / max(1, len(q_tokens))
        jaccard = len(inter) / max(1, len(q_tokens | b_tokens))
        lex_score = min(1.0, (0.65 * recall_q) + (0.55 * jaccard))
    else:
        lex_score = 0.0

    # 2. High-salience identifier/proper-noun or file-path match bonus
    q_salient = {t.lower() for t in _extract_topic_salience_terms(query, max_terms=6)}
    b_salient = {t.lower() for t in (branch.centroid_terms or [])} | set(
        _tokenize_topic_terms(branch.branch_summary)
    )
    q_files = {
        m.lower()
        for m in re.findall(
            r"[\w./\\-]+\.(?:py|js|ts|tsx|jsx|rs|go|html|css|json|md)\b", query
        )
    }
    b_files = {
        m.lower()
        for m in re.findall(
            r"[\w./\\-]+\.(?:py|js|ts|tsx|jsx|rs|go|html|css|json|md)\b", b_text
        )
    }
    salient_overlap = (q_salient & b_salient) | (q_files & b_files)
    if salient_overlap:
        salience_score = max(
            0.85, min(1.0, len(salient_overlap) / max(1, min(len(q_salient), 2)))
        )
    else:
        salience_score = 0.0

    # 3. Domain agreement
    q_dom = infer_query_domain(query)
    if q_dom == branch.domain and q_dom != "general_knowledge":
        dom_score = 0.35
    elif (
        branch.domain != "general_knowledge"
        and q_dom != "general_knowledge"
        and q_dom != branch.domain
        and not inter
    ):
        dom_score = -0.15
    else:
        dom_score = 0.05 if q_dom == branch.domain else 0.0

    combined = (
        (0.45 * lex_score) + (0.40 * salience_score) + (0.15 * max(0.0, dom_score))
    )
    if salient_overlap:
        combined = max(combined, 0.48)
    if dom_score < 0 and not inter and not salient_overlap:
        combined = max(0.0, combined - 0.12)
    return round(min(1.0, max(0.0, combined)), 3)


def should_attach_workspace(
    query: str,
    decision: str,
    has_project: bool = False,
    graph_symbols: Optional[Sequence[str]] = None,
    branch_uses_workspace: bool = False,
    symbol_matcher: Optional[Callable[[Iterable[str]], bool]] = None,
) -> bool:
    """Decides whether mounted IDE workspace files belong in this turn's prompt."""
    if not has_project:
        return False
    q = (query or "").strip()
    if not q:
        return False

    # 1. Explicit workspace/file mention always attaches
    if _EXPLICIT_WORKSPACE_RE.search(q):
        return True

    # 2. Exact symbol match against WorkspaceGraph / project symbol index
    if symbol_matcher is not None:
        q_tokens = _tokenize_topic_terms(q)
        if q_tokens and symbol_matcher(q_tokens):
            return True
    elif graph_symbols:
        q_tokens = set(_tokenize_topic_terms(q))
        sym_low = {
            str(s).strip().lower() for s in graph_symbols if len(str(s).strip()) >= 3
        }
        if q_tokens & sym_low:
            return True

    # 3. Continuation on an active coding topic with dev/automation domain keeps workspace bound
    q_dom = infer_query_domain(q)
    if (
        decision in ("same_topic", "resume_topic")
        and branch_uses_workspace
        and q_dom in ("software_dev", "pc_automation")
        and not _EXPLICIT_STANDALONE_SHIFT_RE.search(q)
    ):
        return True

    # General, math/science, OS troubleshooting, or isolated side-questions suppress unrelated project files
    if decision == "isolated_side_branch":
        return False

    # Coding action verbs on fresh session when workspace is mounted
    if q_dom == "software_dev" and bool(
        re.search(
            r"\b(fix|debug|refactor|implement|edit|add|update|bug|test|run|build|deploy|endpoint)\b",
            q,
            re.I,
        )
    ):
        return True

    return False


@dataclass
class TopicRoutingDecision:
    decision: (
        str  # "same_topic" | "isolated_side_branch" | "resume_topic" | "soft_boundary"
    )
    target_topic_id: str
    target_topic_label: str
    similarity_active: float
    best_dormant_id: Optional[str]
    similarity_dormant: float
    attach_workspace: bool
    attach_project_skills: bool
    coref: CoreferenceResolution
    isolated_history: List[Dict[str, str]] = field(default_factory=list)
    soft_anchor_text: str = ""
    aligned_search_query: str = ""
    reason: str = ""


def _safe_spawn_branch(
    dag: ConversationDAG,
    *,
    label: str,
    fallback_label: str,
    domain: str = "general_knowledge",
    parent_topic_id: Optional[str] = None,
    uses_workspace: bool = False,
    centroid_terms: Optional[Sequence[str]] = None,
    source_text: Optional[str] = None,
) -> TopicBranch:
    """Spawns a branch for internal routing, falling back to a static label on T48 secret hits."""
    if source_text and ingest.scan_secret_content(source_text):
        return dag.spawn_branch(
            label=fallback_label,
            domain=domain,
            parent_topic_id=parent_topic_id,
            uses_workspace=uses_workspace,
            centroid_terms=[],
        )
    safe_terms = [
        t for t in (centroid_terms or ()) if not ingest.scan_secret_content(str(t))
    ]
    try:
        return dag.spawn_branch(
            label=label or fallback_label,
            domain=domain,
            parent_topic_id=parent_topic_id,
            uses_workspace=uses_workspace,
            centroid_terms=safe_terms,
        )
    except ValueError:
        return dag.spawn_branch(
            label=fallback_label,
            domain=domain,
            parent_topic_id=parent_topic_id,
            uses_workspace=uses_workspace,
            centroid_terms=[],
        )


def build_dag_from_legacy_history(
    history: Sequence[Dict[str, Any]],
    session_id: str = "legacy",
) -> ConversationDAG:
    """Segments a flat message array deterministically into TopicBranches on the fly."""
    dag = ConversationDAG(session_id=session_id)
    if not history or not isinstance(history, (list, tuple)):
        return dag

    valid_msgs: List[Dict[str, str]] = []
    for item in history:
        if isinstance(item, dict):
            role = item.get("role") or ("user" if item.get("is_user") else "assistant")
            content = (item.get("content") or item.get("text") or "").strip()
            if content and role in ("user", "assistant"):
                valid_msgs.append({"role": role, "content": content})

    if not valid_msgs:
        return dag

    # Walk chronological turns, opening new branches whenever a user turn shifts topic
    for msg in valid_msgs:
        if msg["role"] == "assistant":
            active = dag.get_active_branch()
            if active is None:
                active = dag.spawn_branch(
                    label="Initial Topic", domain=infer_query_domain(msg["content"])
                )
            try:
                dag.append_turn(active.topic_id, "assistant", msg["content"])
            except ValueError:
                # Secret-bearing legacy turn skipped fail-closed from DAG storage (T48)
                continue
            continue

        # User turn
        active = dag.get_active_branch()
        if active is None:
            dom = infer_query_domain(msg["content"])
            b = _safe_spawn_branch(
                dag,
                label=(msg["content"][:54] or "Topic"),
                fallback_label="Topic",
                domain=dom,
                uses_workspace=bool(
                    _EXPLICIT_WORKSPACE_RE.search(msg["content"])
                    or dom == "software_dev"
                ),
                source_text=msg["content"],
            )
            try:
                dag.append_turn(b.topic_id, "user", msg["content"])
            except ValueError:
                pass
            continue

        # Check overlap against active branch using accumulated recent text
        recent = " ".join(
            m["content"] for m in dag.get_branch_history(active.topic_id, max_turns=2)
        )
        sim = compute_topic_overlap(msg["content"], active, recent_turns_text=recent)
        has_pronoun = bool(
            _STRONG_PRONOUN_RE.search(msg["content"])
            or _CONTINUATION_PHRASE_RE.search(msg["content"])
        )
        standalone_shift = (
            bool(_EXPLICIT_STANDALONE_SHIFT_RE.search(msg["content"]))
            and not has_pronoun
        )
        if sim < 0.18 and not has_pronoun or (standalone_shift and sim < 0.28):
            dom = infer_query_domain(msg["content"])
            b = _safe_spawn_branch(
                dag,
                label=(msg["content"][:54] or "Side Topic"),
                fallback_label="Side Topic",
                domain=dom,
                parent_topic_id=active.topic_id,
                uses_workspace=bool(_EXPLICIT_WORKSPACE_RE.search(msg["content"])),
                source_text=msg["content"],
            )
            try:
                dag.append_turn(b.topic_id, "user", msg["content"])
            except ValueError:
                pass
        else:
            try:
                dag.append_turn(active.topic_id, "user", msg["content"])
            except ValueError:
                pass

    return dag


class SemanticTopicRouter:
    """Routes each incoming query cleanly onto the matching or isolated ConversationDAG branch."""

    def route_explicit(
        self,
        query: str,
        *,
        dag: Optional[ConversationDAG] = None,
        parent_turn_id: Optional[str] = None,
        topic_id: Optional[str] = None,
        history: Optional[Sequence[Dict[str, str]]] = None,
        has_project: bool = False,
        graph_symbols: Optional[Sequence[str]] = None,
        symbol_matcher: Optional[Callable[[Iterable[str]], bool]] = None,
    ) -> TopicRoutingDecision:
        """Builds a validated TopicRoutingDecision for explicit parent_turn_id / topic_id continuations."""
        clean_q = (query or "").strip()
        explicit_tid = str(topic_id or "").strip()
        explicit_pid = str(parent_turn_id).strip() if parent_turn_id is not None else ""

        target_tid = ""
        if dag is not None:
            if explicit_tid and explicit_tid in dag.branches:
                target_tid = explicit_tid
            elif explicit_pid and explicit_pid in dag.turns:
                target_tid = dag.turns[explicit_pid].topic_id
            else:
                target_tid = dag.active_topic_id or ""
        else:
            target_tid = explicit_tid

        target_branch = (
            dag.branches.get(target_tid) if (dag is not None and target_tid) else None
        )
        isolated_hist = [m for m in (history or ()) if isinstance(m, dict)]
        coref = resolve_conversational_coreference(isolated_hist, clean_q)
        uses_ws = should_attach_workspace(
            clean_q,
            "same_topic",
            has_project=has_project,
            graph_symbols=graph_symbols,
            branch_uses_workspace=bool(target_branch.uses_workspace)
            if target_branch
            else False,
            symbol_matcher=symbol_matcher,
        )
        return TopicRoutingDecision(
            decision="same_topic",
            target_topic_id=target_tid,
            target_topic_label=target_branch.label
            if target_branch
            else "Main Conversation",
            similarity_active=1.0,
            best_dormant_id=None,
            similarity_dormant=0.0,
            attach_workspace=uses_ws,
            attach_project_skills=uses_ws,
            coref=coref,
            isolated_history=isolated_hist,
            aligned_search_query=coref.resolved_search_query or clean_q,
            reason="Explicit DAG parent_turn_id / topic_id branch continuation.",
        )

    def route(
        self,
        query: str,
        *,
        dag: Optional[ConversationDAG] = None,
        legacy_history: Optional[Sequence[Dict[str, Any]]] = None,
        has_project: bool = False,
        graph_symbols: Optional[Sequence[str]] = None,
        symbol_matcher: Optional[Callable[[Iterable[str]], bool]] = None,
    ) -> Tuple[TopicRoutingDecision, ConversationDAG]:
        clean_q = (query or "").strip()
        if dag is not None:
            if dag.branches or not legacy_history:
                working_dag = dag
            else:
                working_dag = build_dag_from_legacy_history(
                    legacy_history, session_id=dag.session_id
                )
        else:
            working_dag = build_dag_from_legacy_history(legacy_history or [])

        active = working_dag.get_active_branch()
        if active is None:
            dom = infer_query_domain(clean_q)
            uses_ws = should_attach_workspace(
                clean_q,
                "same_topic",
                has_project=has_project,
                graph_symbols=graph_symbols,
                branch_uses_workspace=(dom == "software_dev"),
                symbol_matcher=symbol_matcher,
            )
            branch = _safe_spawn_branch(
                working_dag,
                label=clean_q[:54] or "New Chat",
                fallback_label="New Chat",
                domain=dom,
                uses_workspace=uses_ws,
                centroid_terms=_extract_topic_salience_terms(clean_q, max_terms=6),
                source_text=clean_q,
            )
            coref_empty = resolve_conversational_coreference([], clean_q)
            return (
                TopicRoutingDecision(
                    decision="same_topic",
                    target_topic_id=branch.topic_id,
                    target_topic_label=branch.label,
                    similarity_active=1.0,
                    best_dormant_id=None,
                    similarity_dormant=0.0,
                    attach_workspace=uses_ws,
                    attach_project_skills=uses_ws,
                    coref=coref_empty,
                    isolated_history=[],
                    aligned_search_query=clean_q,
                    reason="Fresh conversation initialized.",
                ),
                working_dag,
            )

        active_hist = working_dag.get_branch_history(active.topic_id, max_turns=16)
        active_recent_text = " ".join(m["content"] for m in active_hist[-2:])
        sim_active = compute_topic_overlap(
            clean_q, active, recent_turns_text=active_recent_text
        )

        # Check all dormant branches for explicit/semantic resumption
        best_dormant: Optional[TopicBranch] = None
        best_dormant_sim = 0.0
        for db in working_dag.get_dormant_branches():
            d_hist = working_dag.get_branch_history(db.topic_id, max_turns=12)
            d_recent = " ".join(m["content"] for m in d_hist[-2:])
            s_d = compute_topic_overlap(clean_q, db, recent_turns_text=d_recent)
            if s_d > best_dormant_sim:
                best_dormant_sim = s_d
                best_dormant = db

        has_strong_pronoun = bool(_STRONG_PRONOUN_RE.search(clean_q))
        has_cont_phrase = bool(_CONTINUATION_PHRASE_RE.search(clean_q))
        definite_singlish_noun = (
            bool(_SINGLISH_DEFINITE_NOUN_EKA_RE.search(clean_q))
            and not has_strong_pronoun
        )
        explicit_resume = bool(_EXPLICIT_RESUME_RE.search(clean_q))
        standalone_shift = (
            (
                bool(_EXPLICIT_STANDALONE_SHIFT_RE.search(clean_q))
                or definite_singlish_noun
            )
            and not has_strong_pronoun
            and not has_cont_phrase
        )
        coref_active = resolve_conversational_coreference(active_hist, clean_q)
        if definite_singlish_noun and sim_active < 0.18:
            # Override bare "eka" coref false-positive when phrasing is "<NewSubject> eka explain karanna"
            coref_active = CoreferenceResolution(
                needs_resolution=False,
                active_topic="",
                resolved_search_query=clean_q,
                referenced_entities=[],
                context_hint="",
            )

        # Decision Tree (strict anti-bleed ordering)
        # 1. Dormant branch resumption
        if best_dormant is not None and (
            (explicit_resume and best_dormant_sim >= 0.14)
            or (
                not has_strong_pronoun
                and best_dormant_sim >= 0.36
                and best_dormant_sim > sim_active + 0.10
            )
        ):
            working_dag.switch_active_branch(best_dormant.topic_id)
            resumed_hist = working_dag.get_branch_history(
                best_dormant.topic_id, max_turns=8
            )
            coref_res = resolve_conversational_coreference(resumed_hist, clean_q)
            uses_ws = should_attach_workspace(
                clean_q,
                "resume_topic",
                has_project=has_project,
                graph_symbols=graph_symbols,
                branch_uses_workspace=best_dormant.uses_workspace,
                symbol_matcher=symbol_matcher,
            )
            return (
                TopicRoutingDecision(
                    decision="resume_topic",
                    target_topic_id=best_dormant.topic_id,
                    target_topic_label=best_dormant.label,
                    similarity_active=sim_active,
                    best_dormant_id=best_dormant.topic_id,
                    similarity_dormant=best_dormant_sim,
                    attach_workspace=uses_ws,
                    attach_project_skills=uses_ws,
                    coref=coref_res,
                    isolated_history=resumed_hist,
                    aligned_search_query=coref_res.resolved_search_query
                    if coref_res.needs_resolution
                    else clean_q,
                    reason=f"Resumed dormant branch '{best_dormant.label}' (sim={best_dormant_sim:.2f} > active={sim_active:.2f}).",
                ),
                working_dag,
            )

        # 2. Same topic continuation (coreference, explicit conversation recall, or semantic continuity)
        is_memory_recall = bool(_MEMORY_RECALL_RE.search(clean_q))
        if is_memory_recall:
            recalled_hist: List[Dict[str, str]] = []
            if legacy_history:
                for item in legacy_history[-16:]:
                    if isinstance(item, dict):
                        r = item.get("role") or (
                            "user" if item.get("is_user") else "assistant"
                        )
                        c = (item.get("content") or item.get("text") or "").strip()
                        if c and r in ("user", "assistant"):
                            recalled_hist.append({"role": r, "content": c})
            if not recalled_hist:
                recalled_hist = active_hist
            uses_ws = should_attach_workspace(
                clean_q,
                "same_topic",
                has_project=has_project,
                graph_symbols=graph_symbols,
                branch_uses_workspace=active.uses_workspace,
                symbol_matcher=symbol_matcher,
            )
            return (
                TopicRoutingDecision(
                    decision="same_topic",
                    target_topic_id=active.topic_id,
                    target_topic_label=active.label,
                    similarity_active=max(sim_active, 0.5),
                    best_dormant_id=best_dormant.topic_id if best_dormant else None,
                    similarity_dormant=best_dormant_sim,
                    attach_workspace=uses_ws,
                    attach_project_skills=uses_ws,
                    coref=coref_active,
                    isolated_history=recalled_hist[-16:],
                    aligned_search_query=clean_q,
                    reason="Conversation memory recall detected; preserved recent session turns.",
                ),
                working_dag,
            )

        if (
            coref_active.needs_resolution
            or has_strong_pronoun
            or has_cont_phrase
            or (not standalone_shift and sim_active >= 0.34)
        ):
            uses_ws = should_attach_workspace(
                clean_q,
                "same_topic",
                has_project=has_project,
                graph_symbols=graph_symbols,
                branch_uses_workspace=active.uses_workspace,
                symbol_matcher=symbol_matcher,
            )
            aligned_q = (
                coref_active.resolved_search_query
                if coref_active.needs_resolution
                else clean_q
            )
            if (
                (has_strong_pronoun or has_cont_phrase)
                and not coref_active.needs_resolution
                and active.centroid_terms
            ):
                aligned_q = f"{' '.join(active.centroid_terms[:2])} {clean_q}".strip()
            return (
                TopicRoutingDecision(
                    decision="same_topic",
                    target_topic_id=active.topic_id,
                    target_topic_label=active.label,
                    similarity_active=sim_active,
                    best_dormant_id=best_dormant.topic_id if best_dormant else None,
                    similarity_dormant=best_dormant_sim,
                    attach_workspace=uses_ws,
                    attach_project_skills=uses_ws,
                    coref=coref_active,
                    isolated_history=active_hist,
                    aligned_search_query=aligned_q,
                    reason=f"Continued active branch '{active.label}' (sim={sim_active:.2f}, coref={coref_active.needs_resolution}).",
                ),
                working_dag,
            )

        # 3. Isolated unrelated mid-chat side question (zero history bleed!)
        if sim_active < 0.18 or standalone_shift:
            new_dom = infer_query_domain(clean_q)
            uses_ws = should_attach_workspace(
                clean_q,
                "isolated_side_branch",
                has_project=has_project,
                graph_symbols=graph_symbols,
                branch_uses_workspace=False,
                symbol_matcher=symbol_matcher,
            )
            side_branch = _safe_spawn_branch(
                working_dag,
                label=clean_q[:54] or "Side Question",
                fallback_label="Side Question",
                domain=new_dom,
                parent_topic_id=active.topic_id,
                uses_workspace=uses_ws,
                centroid_terms=_extract_topic_salience_terms(clean_q, max_terms=6),
                source_text=clean_q,
            )
            clean_coref = CoreferenceResolution(
                needs_resolution=False,
                active_topic=side_branch.label,
                resolved_search_query=clean_q,
                referenced_entities=[],
                context_hint="",
            )
            return (
                TopicRoutingDecision(
                    decision="isolated_side_branch",
                    target_topic_id=side_branch.topic_id,
                    target_topic_label=side_branch.label,
                    similarity_active=sim_active,
                    best_dormant_id=best_dormant.topic_id if best_dormant else None,
                    similarity_dormant=best_dormant_sim,
                    attach_workspace=uses_ws,
                    attach_project_skills=uses_ws,
                    coref=clean_coref,
                    isolated_history=[],
                    aligned_search_query=clean_q,
                    reason=f"Isolated new side topic from '{active.label}' (sim={sim_active:.2f}); suppressed stale history & unrelated workspace.",
                ),
                working_dag,
            )

        # 4. Soft boundary (borderline 0.18 <= sim < 0.34): keep concise 1-line anchor only
        uses_ws = should_attach_workspace(
            clean_q,
            "soft_boundary",
            has_project=has_project,
            graph_symbols=graph_symbols,
            branch_uses_workspace=active.uses_workspace,
            symbol_matcher=symbol_matcher,
        )
        anchor = (
            f'<prior_topic_anchor label="{active.label}">'
            f"{active.branch_summary[:180] or 'Earlier thread'}"
            f"</prior_topic_anchor>"
        )
        return (
            TopicRoutingDecision(
                decision="soft_boundary",
                target_topic_id=active.topic_id,
                target_topic_label=active.label,
                similarity_active=sim_active,
                best_dormant_id=best_dormant.topic_id if best_dormant else None,
                similarity_dormant=best_dormant_sim,
                attach_workspace=uses_ws,
                attach_project_skills=uses_ws,
                coref=coref_active,
                isolated_history=[],
                soft_anchor_text=anchor,
                aligned_search_query=clean_q,
                reason=f"Soft boundary around '{active.label}' (sim={sim_active:.2f}); attached 1-line topic anchor only.",
            ),
            working_dag,
        )
