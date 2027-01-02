"""Shared lexical hints for project skill discovery."""

from __future__ import annotations

import re

_SKILL_QUERY_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "about",
        "what",
        "who",
        "whom",
        "whose",
        "when",
        "where",
        "which",
        "why",
        "how",
        "are",
        "was",
        "were",
        "been",
        "being",
        "aye",
        "you",
        "your",
        "yours",
        "can",
        "could",
        "would",
        "should",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "does",
        "did",
        "done",
        "has",
        "have",
        "had",
        "not",
        "but",
        "yet",
        "also",
        "very",
        "just",
        "only",
        "more",
        "most",
        "some",
        "any",
        "all",
        "one",
        "two",
        "its",
        "it's",
        "hey",
        "hello",
        "hi",
        "thanks",
        "thank",
        "please",
        "tell",
        "give",
        "show",
        "explain",
        "mean",
        # Singlish grammatical / conversational stopwords
        "meka",
        "meya",
        "eeka",
        "eka",
        "ekak",
        "oyaa",
        "oyage",
        "oya",
        "mage",
        "api",
        "apita",
        "mokakda",
        "mokadda",
        "kawda",
        "kauda",
        "kohomada",
        "koheda",
        "kiyanna",
        "denna",
        "balanna",
        "thiyena",
        "thiyenawa",
        "inna",
        "wela",
        "wage",
        "nisa",
        "nathuwa",
        "hari",
        "poddak",
        "tikak",
        "hodai",
        "hoda",
        "karanna",
        "pulwanda",
        "puluwan",
        "wenna",
        "oni",
    }
)


_SHORT_TECH_TOKENS = frozenset(
    {"ui", "ux", "js", "ts", "py", "rs", "go", "ci", "cd", "pr", "qa", "db", "ai", "ml"}
)


_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")


_SEMANTIC_SYNONYM_MAP: dict[str, frozenset[str]] = {
    "webapp": frozenset(
        {"web", "html", "css", "javascript", "frontend", "ui", "website", "app"}
    ),
    "website": frozenset({"web", "html", "css", "javascript", "frontend", "ui"}),
    "html": frozenset({"web", "webapp", "css", "javascript", "frontend", "dom"}),
    "hadanna": frozenset({"build", "create", "develop", "app", "web", "workflow"}),
    "hadamu": frozenset({"build", "create", "develop", "app", "web", "workflow"}),
    "api": frozenset(
        {"backend", "fastapi", "rest", "endpoint", "server", "database", "sql"}
    ),
    "game": frozenset({"canvas", "threejs", "animation", "loop", "audio", "physics"}),
    "security": frozenset(
        {"audit", "auth", "secret", "xss", "sqli", "hardening", "owasp"}
    ),
    "bug": frozenset({"debug", "fix", "error", "trace", "qa", "test"}),
    "error": frozenset({"debug", "fix", "bug", "qa"}),
    "ui": frozenset({"ux", "css", "design", "frontend", "responsive", "accessibility"}),
}
