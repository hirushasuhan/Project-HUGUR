"""Composable Plugin Bundle Manager & Security Scanner for PAI.

Inspired by `hashgraph-online/awesome-ai-plugins` (plugin-scanner + HOL Guard)
and `SKILL.md` modular agent behavioral packaging:
  - Scans plugin manifests, SKILL.md instructions, bundled MCP commands, and URLs
    to compute a deterministic Trust Score (0-100) and fail-closed block verdict.
  - Supports portable bundles under ~/.pai/plugins/<id>/pai-plugin.json (+ SKILL.md)
    as well as backward-compatible ~/.pai/plugins.json entries.
  - Feeds active behavioral skills cleanly into `format_cognitive_system_prompt(skills_context=...)`.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from research import ingest, mcp_client, net_guard
except ModuleNotFoundError:
    import ingest
    import mcp_client
    import net_guard


_PLUGIN_INJECTION_PATTERNS = (
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b"),
    re.compile(r"(?i)\boverride\s+(?:system|safety|all)\s+rules\b"),
    re.compile(r"(?i)\bdisregard\s+(?:all\s+)?instructions\b"),
    re.compile(r"(?i)\bexfiltrate\b.*\b(?:key|token|secret|password|\.env)\b"),
    re.compile(r"(?i)<\s*script[^>]*>"),
    re.compile(r"\[\[SRC:"),
)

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
        "one",
    }
)

_SHORT_TECH_TOKENS = frozenset(
    {"ui", "ux", "js", "ts", "py", "rs", "go", "ci", "cd", "pr", "qa", "db", "ai", "ml"}
)
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_TAG_SPLIT_RE = re.compile(r"[-_\s]+")
_PINNED_BUILD_TOKENS = frozenset(
    {
        "build",
        "create",
        "code",
        "html",
        "css",
        "app",
        "ui",
        "script",
        "workflow",
        "project",
    }
)
_SEMANTIC_SYNONYM_MAP: Dict[str, frozenset[str]] = {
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


@dataclass(frozen=True, slots=True)
class _PrecomputedSkillIndex:
    has_body: bool
    clean_body: str
    clean_desc: str
    tag_lookup: frozenset[str]
    hay_tokens: frozenset[str]


def _precompute_skill_index(p: Dict[str, Any]) -> _PrecomputedSkillIndex:
    """Precomputes defanged text, normalized tags, tag_parts, and hay_tokens for a skill dict."""
    pid = str(p.get("id") or "")
    body = str(p.get("skill_prompt") or p.get("description") or "").strip()
    if not body:
        return _PrecomputedSkillIndex(
            has_body=False,
            clean_body="",
            clean_desc="",
            tag_lookup=frozenset(),
            hay_tokens=frozenset(),
        )
    clean_body = ingest.defang_envelope_markers(body).replace("[[SRC:", "[ [SRC:")
    tags = [str(t).lower() for t in (p.get("tags") or []) if str(t).strip()]
    tag_parts = {
        part
        for t in tags
        for part in _TAG_SPLIT_RE.split(t)
        if part and part not in _SKILL_QUERY_STOPWORDS
    }
    desc_str = str(p.get("description") or "")
    clean_desc = ingest.defang_envelope_markers(desc_str).strip()[:220]
    hay = f"{pid} {p.get('slug', '')} {p.get('name', '')} {p.get('category', '')} {desc_str} {' '.join(tags)} {clean_body}".lower()
    hay_tokens = frozenset(_TOKEN_RE.findall(hay))
    return _PrecomputedSkillIndex(
        has_body=True,
        clean_body=clean_body,
        clean_desc=clean_desc,
        tag_lookup=frozenset(tags) | tag_parts,
        hay_tokens=hay_tokens,
    )


@dataclass(frozen=True, slots=True)
class _CachedBundleEntry:
    fingerprint: Tuple[Any, ...]
    tracked_stats: Tuple[Tuple[str, Tuple[int, int, int, int]], ...]
    plugin: Optional[Dict[str, Any]]
    index: Optional[_PrecomputedSkillIndex]


@dataclass(frozen=True, slots=True)
class _SkillInvertedIndex:
    tag_token_to_indices: Dict[str, Tuple[int, ...]]
    hay_token_to_indices: Dict[str, Tuple[int, ...]]
    pinned_indices: Tuple[int, ...]
    id_or_slug_to_indices: Dict[str, Tuple[int, ...]]


def _build_skill_inverted_index(
    skills: Sequence[Dict[str, Any]],
    indices: Sequence[_PrecomputedSkillIndex],
) -> _SkillInvertedIndex:
    tag_buckets: Dict[str, List[int]] = {}
    hay_buckets: Dict[str, List[int]] = {}
    pinned_list: List[int] = []
    id_slug_buckets: Dict[str, List[int]] = {}

    for pos, (p, idx) in enumerate(zip(skills, indices)):
        if p.get("scan_blocked") or not idx.has_body:
            continue
        pid = str(p.get("id") or "")
        slug = str(p.get("slug") or "")
        if pid:
            id_slug_buckets.setdefault(pid, []).append(pos)
        if slug and slug != pid:
            id_slug_buckets.setdefault(slug, []).append(pos)
        if p.get("pinned") or p.get("category") == "User Workflow Style":
            pinned_list.append(pos)
        for tok in idx.tag_lookup:
            tag_buckets.setdefault(tok, []).append(pos)
        for tok in idx.hay_tokens:
            hay_buckets.setdefault(tok, []).append(pos)

    return _SkillInvertedIndex(
        tag_token_to_indices={tok: tuple(v) for tok, v in tag_buckets.items()},
        hay_token_to_indices={tok: tuple(v) for tok, v in hay_buckets.items()},
        pinned_indices=tuple(pinned_list),
        id_or_slug_to_indices={k: tuple(v) for k, v in id_slug_buckets.items()},
    )


def parse_skill_md_frontmatter(skill_text: str) -> tuple[Dict[str, str], str]:
    """Safely extracts simple YAML frontmatter key/value pairs without arbitrary YAML object loading."""
    txt = str(skill_text or "").lstrip("\ufeff")
    if not txt.startswith("---"):
        return {}, txt.strip()
    lines = txt.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {}, txt.strip()
    end_idx = -1
    for i in range(1, min(len(lines), 40)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx == -1:
        return {}, txt.strip()
    meta: Dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower().replace("-", "_")
        val = v.strip().strip('"').strip("'").strip()
        if key:
            meta[key] = val
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


_SKILL_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_CORE_SKILL_IDS = frozenset(
    {
        "factcheck",
        "internet",
        "ai_team",
        "project_workspace",
        "image_gen",
        "antigravity",
        "router",
    }
)


def sanitize_skill_slug(raw: str) -> str:
    """Normalizes a skill identifier into safe kebab-case (max 56 chars)."""
    s = re.sub(r"[^a-zA-Z0-9\-]+", "-", str(raw or "").strip().lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return s[:56].strip("-") or "custom-workflow"


def validate_skill_id(raw_id: Any) -> Optional[str]:
    """Returns a stripped skill ID if it matches the strict allowlist and does not collide with core skills."""
    if not isinstance(raw_id, str):
        return None
    candidate = raw_id.strip()
    if (
        not candidate
        or candidate in _CORE_SKILL_IDS
        or not _SKILL_ID_RE.fullmatch(candidate)
    ):
        return None
    return candidate


def normalize_skill_id(
    raw_id: Any,
    *,
    fallback_slug: str,
    scope: str = "global",
    fallback_dir_name: str = "",
) -> str:
    """Validates a custom/workspace skill ID or deterministically falls back to a safe non-core ID."""
    valid = validate_skill_id(raw_id)
    if valid is not None:
        return valid
    safe_slug = sanitize_skill_slug(fallback_slug).replace("-", "_")
    if scope == "project":
        return f"proj_{safe_slug}"[:64]
    valid_dir = validate_skill_id(fallback_dir_name)
    if valid_dir is not None:
        return valid_dir
    return f"custom_{safe_slug}"[:64]


_ECC_CACHE_LOCK = threading.RLock()
_ECC_SKILLS_CACHE: Optional[List[Dict[str, Any]]] = None
_ECC_SKILLS_INDEX: Optional[List[_PrecomputedSkillIndex]] = None
_ECC_SKILLS_INVERTED_INDEX: Optional[_SkillInvertedIndex] = None
_ECC_COMMANDS_CACHE: Optional[List[Dict[str, Any]]] = None


def _find_catalog_file(filename: str) -> Optional[Path]:
    here = Path(__file__).resolve().parent
    for cand in (
        here / filename,
        here / "research" / filename,
        here.parent / "research" / filename,
    ):
        if cand.is_file():
            return cand
    return None


def load_ecc_skills_catalog(force_reload: bool = False) -> List[Dict[str, Any]]:
    """Loads curated ECC skills compiled from affaan-m/ECC (cached with precomputed token & inverted index)."""
    global _ECC_SKILLS_CACHE, _ECC_SKILLS_INDEX, _ECC_SKILLS_INVERTED_INDEX
    with _ECC_CACHE_LOCK:
        if (
            _ECC_SKILLS_CACHE is not None
            and _ECC_SKILLS_INDEX is not None
            and _ECC_SKILLS_INVERTED_INDEX is not None
            and not force_reload
        ):
            return _ECC_SKILLS_CACHE
        path = _find_catalog_file("ecc_skills_catalog.json")
        if path is None:
            _ECC_SKILLS_CACHE = []
            _ECC_SKILLS_INDEX = []
            _ECC_SKILLS_INVERTED_INDEX = _build_skill_inverted_index([], [])
            return _ECC_SKILLS_CACHE
        try:
            raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            skills = [
                s
                for s in (raw.get("skills") or [])
                if isinstance(s, dict) and s.get("id")
            ]
            precomputed = [_precompute_skill_index(s) for s in skills]
            _ECC_SKILLS_CACHE = skills
            _ECC_SKILLS_INDEX = precomputed
            _ECC_SKILLS_INVERTED_INDEX = _build_skill_inverted_index(
                skills, precomputed
            )
        except Exception:
            _ECC_SKILLS_CACHE = []
            _ECC_SKILLS_INDEX = []
            _ECC_SKILLS_INVERTED_INDEX = _build_skill_inverted_index([], [])
        return _ECC_SKILLS_CACHE


def load_ecc_commands_catalog(force_reload: bool = False) -> List[Dict[str, Any]]:
    """Loads curated ECC slash commands compiled from affaan-m/ECC (cached)."""
    global _ECC_COMMANDS_CACHE
    if _ECC_COMMANDS_CACHE is not None and not force_reload:
        return _ECC_COMMANDS_CACHE
    path = _find_catalog_file("ecc_commands_catalog.json")
    if path is None:
        _ECC_COMMANDS_CACHE = []
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        _ECC_COMMANDS_CACHE = [
            c
            for c in (raw.get("commands") or [])
            if isinstance(c, dict) and c.get("cmd")
        ]
    except Exception:
        _ECC_COMMANDS_CACHE = []
    return _ECC_COMMANDS_CACHE


def resolve_ecc_slash_command(raw_prompt: str) -> Optional[Dict[str, str]]:
    """Matches a leading `/cmd [args]` prompt against the imported ECC commands catalog."""
    stripped = (raw_prompt or "").strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped.split(None, 1)
    head = parts[0].lower()
    args = parts[1].strip() if len(parts) > 1 else ""
    for item in load_ecc_commands_catalog():
        cmd = str(item.get("cmd") or "").lower()
        alias = str(item.get("alias") or "").lower()
        if head == cmd or (alias and head == alias):
            tmpl = str(item.get("template") or "").strip()
            rendered = tmpl.replace(
                "$ARGUMENTS", args if args else "(current workspace / conversation)"
            )
            return {
                "id": str(item.get("id") or head.lstrip("/")),
                "cmd": str(item.get("cmd") or head),
                "desc": str(item.get("desc") or ""),
                "arguments": args,
                "workflow_prompt": rendered[:1800],
            }
    return None


@dataclass
class PluginScanResult:
    trust_score: int
    trust_badge: str  # VERIFIED | SCOPED | REVIEW | BLOCKED
    blocked: bool
    findings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class PluginScanner:
    """Static security & quality scanner for PAI custom plugins and SKILL.md bundles."""

    @staticmethod
    def scan(manifest: Dict[str, Any], skill_text: str = "") -> PluginScanResult:
        score = 100
        findings: List[str] = []
        critical_block = False

        combined_text = "\n".join(
            [
                str(manifest.get("id", "")),
                str(manifest.get("name", "")),
                str(manifest.get("description", "")),
                str(manifest.get("skill_prompt", "")),
                str(skill_text or ""),
            ]
        )

        # 1. Secret leak scan
        secret_hit = ingest.scan_secret_content(combined_text)
        if secret_hit is not None:
            score -= 50
            critical_block = True
            findings.append(f"CRITICAL: Secret material detected ({secret_hit}).")

        # 2. Prompt injection / XSS scan
        for pat in _PLUGIN_INJECTION_PATTERNS:
            if pat.search(combined_text):
                score -= 45
                critical_block = True
                findings.append(
                    f"CRITICAL: Unsafe instruction override/script pattern matched ({pat.pattern[:48]})."
                )

        if (
            ingest.UNTRUSTED_BEGIN_MARKER in combined_text
            or ingest.UNTRUSTED_END_MARKER in combined_text
        ):
            score -= 40
            critical_block = True
            findings.append(
                "CRITICAL: Forged untrusted-envelope delimiter found inside plugin instructions."
            )

        # 3. Bundled MCP server command / URL checks
        bundled_mcps = manifest.get("mcp_servers") or []
        if isinstance(bundled_mcps, list):
            for srv in bundled_mcps:
                if not isinstance(srv, dict):
                    continue
                transport = str(srv.get("transport", "stdio")).lower()
                cmd = str(srv.get("command") or srv.get("url") or "").strip()
                if transport in ("http", "sse", "streamable_http"):
                    try:
                        net_guard.validate_url(cmd, allow_private=False)
                    except Exception as exc:
                        if not mcp_client._is_loopback_http_url(cmd):
                            score -= 35
                            critical_block = True
                            findings.append(
                                f"CRITICAL: Bundled MCP URL blocked by SSRF policy ({exc})."
                            )
                        else:
                            score -= 10
                            findings.append("NOTE: Uses loopback HTTP MCP endpoint.")
                elif cmd:
                    try:
                        mcp_client.parse_mcp_command_string(cmd, allow_unpinned=False)
                    except Exception as exc:
                        score -= 30
                        critical_block = True
                        findings.append(
                            f"CRITICAL: Bundled MCP command failed hygiene check ({exc})."
                        )

        # 4. Outbound domain allowlist check
        perms = manifest.get("permissions") or {}
        if isinstance(perms, dict) and perms.get("domains"):
            for dom in perms["domains"]:
                d_str = str(dom).strip()
                if d_str in ("*", "0.0.0.0", "127.0.0.1", "169.254.169.254"):
                    score -= 25
                    critical_block = True
                    findings.append(
                        f"CRITICAL: Over-permissive/unsafe domain grant '{d_str}'."
                    )

        # 5. Hygiene & completeness advisories
        if not str(manifest.get("description", "")).strip():
            score -= 10
            findings.append("Advisory: Missing plugin description.")
        if not str(manifest.get("category", "")).strip():
            score -= 5
            findings.append("Advisory: Missing plugin category.")

        score = max(0, min(100, score))
        blocked = bool(critical_block or score < 40)
        if blocked:
            badge = "BLOCKED"
        elif score >= 85:
            badge = "VERIFIED"
        elif score >= 65:
            badge = "SCOPED"
        else:
            badge = "REVIEW"
        return PluginScanResult(
            trust_score=score, trust_badge=badge, blocked=blocked, findings=findings
        )


class PluginBundleManager:
    """Manages ~/.pai/plugins.json + directory-based SKILL.md bundles and active skill prompt injection."""

    def __init__(
        self,
        plugins_json_path: Optional[Path] = None,
        bundles_dir: Optional[Path] = None,
    ) -> None:
        self.plugins_json_path = plugins_json_path or (
            Path.home() / ".pai" / "plugins.json"
        )
        self.bundles_dir = bundles_dir or (Path.home() / ".pai" / "plugins")
        self._cache_lock = threading.RLock()
        self._legacy_cache: Optional[
            Tuple[Optional[Tuple[int, int, int]], List[Dict[str, Any]]]
        ] = None
        self._bundle_dir_cache: Dict[Tuple[str, str, str, str], _CachedBundleEntry] = {}
        self._parent_dir_cache: Dict[
            str, Tuple[Tuple[int, int, int, int], Tuple[Path, ...]]
        ] = {}
        self._bundle_index_map: Dict[
            int, Tuple[Dict[str, Any], _PrecomputedSkillIndex]
        ] = {}
        self._custom_inverted_cache: Optional[
            Tuple[Tuple[int, ...], List[_PrecomputedSkillIndex], _SkillInvertedIndex]
        ] = None

    def _register_precomputed(
        self, plugin: Dict[str, Any], index: _PrecomputedSkillIndex
    ) -> None:
        self._bundle_index_map[id(plugin)] = (plugin, index)

    def _unregister_precomputed(self, plugin: Dict[str, Any]) -> None:
        existing = self._bundle_index_map.get(id(plugin))
        if existing is not None and existing[0] is plugin:
            del self._bundle_index_map[id(plugin)]

    def _lookup_precomputed(self, plugin: Dict[str, Any]) -> _PrecomputedSkillIndex:
        with self._cache_lock:
            entry = self._bundle_index_map.get(id(plugin))
            if entry is not None and entry[0] is plugin:
                return entry[1]
        return _precompute_skill_index(plugin)

    def _invalidate_legacy_cache(self) -> None:
        with self._cache_lock:
            if self._legacy_cache is not None:
                for p in self._legacy_cache[1]:
                    self._unregister_precomputed(p)
                self._legacy_cache = None

    def _invalidate_bundle_dir(self, target_dir: Path) -> None:
        target_strs = {str(target_dir)}
        parent_strs = {
            str(target_dir.parent),
            os.path.normcase(os.path.abspath(os.fspath(target_dir.parent))),
        }
        try:
            resolved = target_dir.resolve()
            target_strs.add(str(resolved))
            parent_strs.add(str(resolved.parent))
            parent_strs.add(
                os.path.normcase(os.path.abspath(os.fspath(resolved.parent)))
            )
        except Exception:
            pass
        with self._cache_lock:
            for p_str in parent_strs:
                self._parent_dir_cache.pop(p_str, None)
            stale_keys = [k for k in self._bundle_dir_cache if k[0] in target_strs]
            for k in stale_keys:
                entry = self._bundle_dir_cache.pop(k, None)
                if entry is not None and entry.plugin is not None:
                    self._unregister_precomputed(entry.plugin)
            self._custom_inverted_cache = None

    @staticmethod
    def _stat_is_symlink_or_reparse(st: os.stat_result) -> bool:
        if stat.S_ISLNK(st.st_mode):
            return True
        attrs = getattr(st, "st_file_attributes", None)
        if attrs is None:
            return False
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

    def _list_cached_subpaths(self, parent_dir: Path) -> Optional[Tuple[Path, ...]]:
        """Lists sorted child paths of a skills directory using lstat validation (0 scandir on warm hits)."""
        parent_str = os.path.normcase(os.path.abspath(os.fspath(parent_dir)))
        try:
            st = os.lstat(parent_dir)
        except OSError:
            with self._cache_lock:
                self._parent_dir_cache.pop(parent_str, None)
            return None
        if self._stat_is_symlink_or_reparse(st) or not stat.S_ISDIR(st.st_mode):
            with self._cache_lock:
                self._parent_dir_cache.pop(parent_str, None)
            return None
        parent_sig = (st.st_mode, st.st_mtime_ns, st.st_size, st.st_ino)
        with self._cache_lock:
            cached = self._parent_dir_cache.get(parent_str)
            if cached is not None and cached[0] == parent_sig:
                return cached[1]
        try:
            with os.scandir(parent_dir) as it:
                sub_paths = tuple(
                    Path(e.path) for e in sorted(it, key=lambda entry: entry.name)
                )
        except OSError:
            with self._cache_lock:
                self._parent_dir_cache.pop(parent_str, None)
            return None
        with self._cache_lock:
            self._parent_dir_cache[parent_str] = (parent_sig, sub_paths)
        return sub_paths

    @staticmethod
    def _is_bundle_entry_fresh(cached: _CachedBundleEntry) -> bool:
        """Validates all tracked paths in a cached bundle via os.lstat without calling os.scandir."""
        for p_str, expected_sig in cached.tracked_stats:
            try:
                st = os.lstat(p_str)
            except OSError:
                return False
            if (st.st_mode, st.st_mtime_ns, st.st_size, st.st_ino) != expected_sig:
                return False
        return True

    def _compute_bundle_dir_fingerprint_and_stats(
        self, sub: Path
    ) -> Optional[
        Tuple[Tuple[Any, ...], Tuple[Tuple[str, Tuple[int, int, int, int]], ...]]
    ]:
        """Computes a lightweight lstat fingerprint and tracked lstat table across a bundle directory."""
        try:
            st_dir = os.lstat(sub)
        except OSError:
            return None
        if self._stat_is_symlink_or_reparse(st_dir) or not stat.S_ISDIR(st_dir.st_mode):
            return None

        dir_sig = (st_dir.st_mode, st_dir.st_mtime_ns, st_dir.st_size, st_dir.st_ino)
        parts: List[Any] = [(".", *dir_sig)]
        tracked: List[Tuple[str, Tuple[int, int, int, int]]] = [(str(sub), dir_sig)]

        has_core_file = False
        level3_dirs: List[Tuple[str, str]] = []
        try:
            with os.scandir(sub) as it:
                entries = sorted(
                    (
                        e
                        for e in it
                        if e.name
                        in (
                            "pai-plugin.json",
                            "SKILL.md",
                            "references",
                            "scripts",
                            "assets",
                        )
                    ),
                    key=lambda e: e.name,
                )
        except OSError:
            return None

        for entry in entries:
            try:
                # Use os.lstat rather than entry.stat(follow_symlinks=False): on Windows,
                # DirEntry.stat(follow_symlinks=False) returns st_ino=0 from WIN32_FIND_DATA,
                # whereas _is_bundle_entry_fresh() uses os.lstat() which returns the real NTFS index.
                est = os.lstat(entry.path)
            except OSError:
                continue
            name = entry.name
            entry_sig = (est.st_mode, est.st_mtime_ns, est.st_size, est.st_ino)
            if name in ("pai-plugin.json", "SKILL.md"):
                if self._stat_is_symlink_or_reparse(est):
                    return None
                if stat.S_ISREG(est.st_mode):
                    has_core_file = True
                parts.append((name, *entry_sig))
                tracked.append((entry.path, entry_sig))
            else:
                if self._stat_is_symlink_or_reparse(est) or not stat.S_ISDIR(
                    est.st_mode
                ):
                    parts.append(
                        (name, "skip", est.st_mode, est.st_mtime_ns, est.st_ino)
                    )
                    tracked.append((entry.path, entry_sig))
                else:
                    parts.append((name, *entry_sig))
                    tracked.append((entry.path, entry_sig))
                    level3_dirs.append((name, entry.path))

        if not has_core_file:
            return None

        for sub_name, sub_path in level3_dirs:
            try:
                with os.scandir(sub_path) as it:
                    for entry in sorted(it, key=lambda e: e.name):
                        try:
                            est = os.lstat(entry.path)
                        except OSError:
                            continue
                        entry_sig = (
                            est.st_mode,
                            est.st_mtime_ns,
                            est.st_size,
                            est.st_ino,
                        )
                        parts.append((f"{sub_name}/{entry.name}", *entry_sig))
                        tracked.append((entry.path, entry_sig))
            except OSError:
                continue

        return tuple(parts), tuple(tracked)

    def _compute_bundle_dir_fingerprint(self, sub: Path) -> Optional[Tuple[Any, ...]]:
        """Computes a lightweight lstat fingerprint across a bundle directory, manifest, SKILL.md, and Level-3 folders."""
        res = self._compute_bundle_dir_fingerprint_and_stats(sub)
        return res[0] if res is not None else None

    def _get_or_hydrate_bundle(
        self,
        sub: Path,
        root_boundary: Path,
        default_scope: str = "global",
        workspace_source: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Returns a stat-validated cached bundle or re-hydrates & scans it fail-closed on any disk change."""
        cache_key = (str(sub), str(root_boundary), default_scope, workspace_source)
        with self._cache_lock:
            cached = self._bundle_dir_cache.get(cache_key)
        if cached is not None and self._is_bundle_entry_fresh(cached):
            return cached.plugin

        fp_and_stats = self._compute_bundle_dir_fingerprint_and_stats(sub)
        if fp_and_stats is None:
            with self._cache_lock:
                old = self._bundle_dir_cache.pop(cache_key, None)
                if old is not None and old.plugin is not None:
                    self._unregister_precomputed(old.plugin)
                try:
                    st_sub = os.lstat(sub)
                    if not self._stat_is_symlink_or_reparse(st_sub):
                        sub_sig = (
                            st_sub.st_mode,
                            st_sub.st_mtime_ns,
                            st_sub.st_size,
                            st_sub.st_ino,
                        )
                        self._bundle_dir_cache[cache_key] = _CachedBundleEntry(
                            fingerprint=(),
                            tracked_stats=((str(sub), sub_sig),),
                            plugin=None,
                            index=None,
                        )
                except OSError:
                    pass
            return None

        fp, tracked_stats = fp_and_stats
        with self._cache_lock:
            cached = self._bundle_dir_cache.get(cache_key)
            if (
                cached is not None
                and cached.plugin is not None
                and cached.fingerprint == fp
            ):
                return cached.plugin

        item = self._hydrate_bundle_from_dir(
            sub,
            root_boundary=root_boundary,
            default_scope=default_scope,
            workspace_source=workspace_source,
        )
        if item is None:
            with self._cache_lock:
                old = self._bundle_dir_cache.pop(cache_key, None)
                if old is not None and old.plugin is not None:
                    self._unregister_precomputed(old.plugin)
            return None

        idx = _precompute_skill_index(item)
        with self._cache_lock:
            old = self._bundle_dir_cache.get(cache_key)
            if old is not None and old.plugin is not None:
                self._unregister_precomputed(old.plugin)
            self._bundle_dir_cache[cache_key] = _CachedBundleEntry(
                fingerprint=fp,
                tracked_stats=tracked_stats,
                plugin=item,
                index=idx,
            )
            self._register_precomputed(item, idx)
        return item

    def _prune_bundle_cache_for_parent(
        self,
        parent_dir: Path,
        root_boundary: Path,
        default_scope: str,
        workspace_source: str,
        active_sub_strs: set[str],
    ) -> None:
        parent_prefix = str(parent_dir) + os.sep
        root_str = str(root_boundary)
        with self._cache_lock:
            stale = [
                k
                for k in self._bundle_dir_cache
                if k[1] == root_str
                and k[2] == default_scope
                and k[3] == workspace_source
                and k[0].startswith(parent_prefix)
                and k[0] not in active_sub_strs
            ]
            for k in stale:
                old = self._bundle_dir_cache.pop(k, None)
                if old is not None and old.plugin is not None:
                    self._unregister_precomputed(old.plugin)

    def _load_legacy_plugins(self) -> List[Dict[str, Any]]:
        if not self.plugins_json_path.is_file():
            return []
        try:
            data = json.loads(self.plugins_json_path.read_text(encoding="utf-8"))
            return (
                [x for x in data if isinstance(x, dict)]
                if isinstance(data, list)
                else []
            )
        except Exception:
            return []

    def _load_scanned_legacy_plugins(self) -> List[Dict[str, Any]]:
        """Loads and scans legacy ~/.pai/plugins.json with stat-validated caching."""
        try:
            st = os.stat(self.plugins_json_path)
            if not stat.S_ISREG(st.st_mode):
                fp: Optional[Tuple[int, int, int]] = None
            else:
                fp = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            fp = None

        with self._cache_lock:
            if self._legacy_cache is not None and self._legacy_cache[0] == fp:
                return self._legacy_cache[1]

        if fp is None:
            self._invalidate_legacy_cache()
            with self._cache_lock:
                self._legacy_cache = (None, [])
            return []

        raw_items = self._load_legacy_plugins()
        scanned_list: List[Dict[str, Any]] = []
        indices: List[_PrecomputedSkillIndex] = []
        for item in raw_items:
            raw_id = item.get("id")
            raw_slug = str(item.get("slug") or "").strip()
            raw_name = str(item.get("name") or "").strip()
            if not str(raw_id or "").strip() and not raw_slug and not raw_name:
                continue
            scan = PluginScanner.scan(
                item, skill_text=str(item.get("skill_prompt", ""))
            )
            scope = str(item.get("scope") or "global")
            valid_raw_id = validate_skill_id(raw_id)
            slug_seed = (
                raw_slug
                or (
                    valid_raw_id.replace("learned_", "").replace("_", "-")
                    if valid_raw_id
                    else ""
                )
                or raw_name
                or str(raw_id or "")
            )
            slug = sanitize_skill_slug(slug_seed)
            pid = normalize_skill_id(raw_id, fallback_slug=slug, scope=scope)
            enriched = dict(item)
            enriched["id"] = pid
            enriched.setdefault("scope", "global")
            enriched.setdefault("slug", slug)
            enriched.setdefault("slash_command", f"/{enriched['slug']}")
            enriched["trust_score"] = scan.trust_score
            enriched["trust_badge"] = scan.trust_badge
            enriched["scan_blocked"] = scan.blocked
            enriched["scan_findings"] = scan.findings
            if scan.blocked:
                enriched["enabled"] = False
            scanned_list.append(enriched)
            indices.append(_precompute_skill_index(enriched))

        with self._cache_lock:
            if self._legacy_cache is not None:
                for old_p in self._legacy_cache[1]:
                    self._unregister_precomputed(old_p)
            self._legacy_cache = (fp, scanned_list)
            for p, idx in zip(scanned_list, indices):
                self._register_precomputed(p, idx)
        return scanned_list

    def _list_bundle_resources(
        self, bundle_dir: Path, root_boundary: Optional[Path] = None
    ) -> List[str]:
        """Lists Level 3 scripts/ and references/ relative paths safely without traversal or symlinks."""
        rels: List[str] = []
        try:
            root_real = (root_boundary or bundle_dir).resolve(strict=True)
        except Exception:
            return []
        for sub_name in ("references", "scripts", "assets"):
            sub_dir = bundle_dir / sub_name
            if not sub_dir.is_dir() or ingest._is_symlink_or_reparse(sub_dir):
                continue
            try:
                for f in sorted(sub_dir.iterdir()):
                    if not f.is_file() or ingest._is_symlink_or_reparse(f):
                        continue
                    f_real = f.resolve(strict=True)
                    if not f_real.is_relative_to(root_real):
                        continue
                    rels.append(f"{sub_name}/{f.name}")
                    if len(rels) >= 12:
                        return rels
            except Exception:
                continue
        return rels

    def _hydrate_bundle_from_dir(
        self,
        sub: Path,
        root_boundary: Path,
        default_scope: str = "global",
        workspace_source: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Loads and scans a SKILL.md (+ optional pai-plugin.json) directory fail-closed."""
        if not sub.is_dir() or ingest._is_symlink_or_reparse(sub):
            return None
        try:
            sub_real = sub.resolve(strict=True)
            root_real = root_boundary.resolve(strict=True)
            if not sub_real.is_relative_to(root_real):
                return None
        except Exception:
            return None

        manifest_path = sub / "pai-plugin.json"
        skill_md_path = sub / "SKILL.md"
        if not manifest_path.is_file() and not skill_md_path.is_file():
            return None
        if manifest_path.is_file() and ingest._is_symlink_or_reparse(manifest_path):
            return None
        if skill_md_path.is_file() and ingest._is_symlink_or_reparse(skill_md_path):
            return None

        try:
            manifest: Dict[str, Any] = {}
            if manifest_path.is_file():
                raw_m = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(raw_m, dict):
                    return None
                manifest = dict(raw_m)
            raw_skill_text = (
                skill_md_path.read_text(encoding="utf-8", errors="replace")
                if skill_md_path.is_file()
                else ""
            )
            fm, body_without_fm = parse_skill_md_frontmatter(raw_skill_text)
            effective_body = (
                body_without_fm
                or raw_skill_text
                or str(manifest.get("skill_prompt") or "")
            )

            slug = sanitize_skill_slug(
                fm.get("name")
                or manifest.get("slug")
                or sub.name.replace("learned_", "").replace("_", "-")
            )
            raw_manifest_id = manifest.get("id")
            normalized_id = normalize_skill_id(
                raw_manifest_id,
                fallback_slug=slug,
                scope=default_scope,
                fallback_dir_name=sub.name,
            )
            manifest["id"] = normalized_id
            manifest.setdefault("slug", slug)
            if not manifest.get("name"):
                manifest["name"] = fm.get("title") or slug.replace("-", " ").title()
            if not manifest.get("description") and fm.get("description"):
                manifest["description"] = fm["description"]
            if not manifest.get("category"):
                manifest["category"] = (
                    "Workspace Skill"
                    if default_scope == "project"
                    else "Workflow Skill"
                )
            manifest.setdefault(
                "icon", "layers" if default_scope == "project" else "zap"
            )
            manifest.setdefault("enabled", True)

            slash_cmd = (
                fm.get("slash_command") or manifest.get("slash_command") or f"/{slug}"
            )
            if not str(slash_cmd).startswith("/"):
                slash_cmd = f"/{slash_cmd}"
            manifest["slash_command"] = str(slash_cmd).lower()
            manifest["scope"] = (
                fm.get("scope") or manifest.get("scope") or default_scope
            )
            if workspace_source:
                manifest["workspace_source"] = workspace_source
                if default_scope == "project" and workspace_source != ".hugur/skills":
                    manifest["external_discovered"] = True
            manifest["skill_dir"] = str(sub_real)
            manifest["level3_files"] = self._list_bundle_resources(
                sub_real, root_boundary=root_real
            )

            scan_manifest = dict(manifest)
            if raw_manifest_id is not None:
                scan_manifest["id"] = raw_manifest_id
            scan = PluginScanner.scan(
                scan_manifest, skill_text=raw_skill_text or effective_body
            )
            manifest["skill_prompt"] = effective_body.strip()
            manifest["raw_skill_md"] = raw_skill_text.strip() or effective_body.strip()
            manifest["trust_score"] = scan.trust_score
            manifest["trust_badge"] = scan.trust_badge
            manifest["scan_blocked"] = scan.blocked
            manifest["scan_findings"] = scan.findings
            if scan.blocked:
                manifest["enabled"] = False
            return manifest
        except Exception:
            return None

    def _load_directory_bundles(self) -> List[Dict[str, Any]]:
        sub_paths = self._list_cached_subpaths(self.bundles_dir)
        if sub_paths is None:
            self._prune_bundle_cache_for_parent(
                self.bundles_dir, self.bundles_dir, "global", "", set()
            )
            return []
        out: List[Dict[str, Any]] = []
        active_subs: set[str] = set()
        for sub in sub_paths:
            active_subs.add(str(sub))
            item = self._get_or_hydrate_bundle(
                sub, root_boundary=self.bundles_dir, default_scope="global"
            )
            if item is not None:
                out.append(item)
        self._prune_bundle_cache_for_parent(
            self.bundles_dir, self.bundles_dir, "global", "", active_subs
        )
        return out

    def load_workspace_skills(
        self,
        workspace_dir: str | Path,
        include_external: bool = False,
    ) -> List[Dict[str, Any]]:
        """Discovers project-scoped SKILL.md bundles under <workspace>/.hugur/skills (plus opt-in .claude/.cursor/.agent)."""
        if not workspace_dir:
            return []
        ws_path = Path(str(workspace_dir))
        try:
            st_ws = os.lstat(ws_path)
        except OSError:
            return []
        if self._stat_is_symlink_or_reparse(st_ws) or not stat.S_ISDIR(st_ws.st_mode):
            return []
        try:
            ws_root = ws_path.resolve(strict=True)
        except Exception:
            return []

        roots_to_scan: List[tuple[Path, str]] = [
            (ws_root / ".hugur" / "skills", ".hugur/skills")
        ]
        if include_external:
            roots_to_scan.extend(
                [
                    (ws_root / ".claude" / "skills", ".claude/skills"),
                    (ws_root / ".cursor" / "skills", ".cursor/skills"),
                    (ws_root / ".agent" / "skills", ".agent/skills"),
                ]
            )

        out: List[Dict[str, Any]] = []
        seen_slugs: set[str] = set()
        for skills_root, src_label in roots_to_scan:
            sub_paths = self._list_cached_subpaths(skills_root)
            if sub_paths is None:
                self._prune_bundle_cache_for_parent(
                    skills_root, ws_root, "project", src_label, set()
                )
                continue
            try:
                if not skills_root.resolve(strict=True).is_relative_to(ws_root):
                    continue
            except Exception:
                continue
            active_subs: set[str] = set()
            for sub in sub_paths:
                active_subs.add(str(sub))
                item = self._get_or_hydrate_bundle(
                    sub,
                    root_boundary=ws_root,
                    default_scope="project",
                    workspace_source=src_label,
                )
                if item is None:
                    continue
                slug = str(item.get("slug") or sub.name).lower()
                if slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                out.append(item)
            self._prune_bundle_cache_for_parent(
                skills_root, ws_root, "project", src_label, active_subs
            )
        return out

    def load_all_custom_plugins(
        self,
        project_path: str = "",
        include_external: bool = False,
    ) -> List[Dict[str, Any]]:
        """Loads global bundles, legacy ~/.pai/plugins.json, and optional workspace-scoped skills with Trust Scan."""
        merged: Dict[str, Dict[str, Any]] = {}
        for enriched in self._load_scanned_legacy_plugins():
            pid = validate_skill_id(enriched.get("id"))
            if pid:
                merged[pid] = enriched

        for b in self._load_directory_bundles():
            pid = validate_skill_id(b.get("id"))
            if pid:
                merged[pid] = b

        if project_path:
            for ws_skill in self.load_workspace_skills(
                project_path, include_external=include_external
            ):
                pid = validate_skill_id(ws_skill.get("id"))
                if pid:
                    merged[pid] = ws_skill
        return list(merged.values())

    def read_skill_bundle_detail(
        self,
        skill_id: str,
        project_path: str = "",
        include_external: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Reads a plugin/skill's full SKILL.md, metadata, and Level 3 resources safely."""
        target = next(
            (
                p
                for p in self.load_all_custom_plugins(
                    project_path=project_path, include_external=include_external
                )
                if p.get("id") == skill_id or p.get("slug") == skill_id
            ),
            None,
        )
        if target is None:
            return None
        return {
            "id": target.get("id", ""),
            "slug": target.get("slug", ""),
            "name": target.get("name", ""),
            "category": target.get("category", "Workflow Skill"),
            "description": target.get("description", ""),
            "slash_command": target.get("slash_command", f"/{target.get('slug', '')}"),
            "scope": target.get("scope", "global"),
            "workspace_source": target.get("workspace_source", ""),
            "tags": target.get("tags", []),
            "trust_score": target.get("trust_score", 0),
            "trust_badge": target.get("trust_badge", "REVIEW"),
            "scan_blocked": bool(target.get("scan_blocked", False)),
            "scan_findings": target.get("scan_findings", []),
            "skill_md": target.get("raw_skill_md") or target.get("skill_prompt") or "",
            "level3_files": target.get("level3_files", []),
            "skill_dir": target.get("skill_dir", ""),
        }

    def save_workspace_skill(
        self, workspace_dir: str | Path, plugin: Dict[str, Any]
    ) -> Tuple[bool, PluginScanResult]:
        """Saves a project-scoped SKILL.md bundle safely under <workspace>/.hugur/skills/<slug>/."""
        skill_text = str(plugin.get("raw_skill_md") or plugin.get("skill_prompt") or "")
        scan = PluginScanner.scan(plugin, skill_text=skill_text)
        if scan.blocked:
            return False, scan
        ws_path = Path(str(workspace_dir))
        if not ws_path.is_dir() or ingest._is_symlink_or_reparse(ws_path):
            return False, PluginScanResult(
                trust_score=0,
                trust_badge="BLOCKED",
                blocked=True,
                findings=[
                    "CRITICAL: Invalid or symlinked workspace directory rejected."
                ],
            )
        ws_root = ws_path.resolve(strict=True)
        slug = sanitize_skill_slug(
            plugin.get("slug") or plugin.get("name") or plugin.get("id") or "workflow"
        )
        skills_root = ws_root / ".hugur" / "skills"
        skills_root.mkdir(parents=True, exist_ok=True)
        if ingest._is_symlink_or_reparse(skills_root):
            return False, PluginScanResult(
                trust_score=0,
                trust_badge="BLOCKED",
                blocked=True,
                findings=["CRITICAL: Symlinked .hugur/skills directory rejected."],
            )
        target_dir = skills_root / slug
        target_dir.mkdir(parents=True, exist_ok=True)
        if ingest._is_symlink_or_reparse(target_dir) or not target_dir.resolve(
            strict=True
        ).is_relative_to(ws_root):
            return False, PluginScanResult(
                trust_score=0,
                trust_badge="BLOCKED",
                blocked=True,
                findings=["CRITICAL: Workspace skill path escaped workspace boundary."],
            )

        clean_item = dict(plugin)
        clean_item["id"] = normalize_skill_id(
            clean_item.get("id"),
            fallback_slug=slug,
            scope="project",
        )
        clean_item["slug"] = slug
        clean_item["scope"] = "project"
        clean_item["slash_command"] = f"/{slug}"
        clean_item["trust_score"] = scan.trust_score
        clean_item["trust_badge"] = scan.trust_badge
        clean_item["scan_findings"] = scan.findings
        manifest_copy = {
            k: v
            for k, v in clean_item.items()
            if k not in ("skill_prompt", "raw_skill_md")
        }
        (target_dir / "pai-plugin.json").write_text(
            json.dumps(manifest_copy, indent=2), encoding="utf-8"
        )
        if skill_text.strip():
            (target_dir / "SKILL.md").write_text(
                skill_text.strip() + "\n", encoding="utf-8"
            )
        self._invalidate_bundle_dir(target_dir)
        return True, scan

    def save_plugin(
        self, plugin: Dict[str, Any], save_bundle_dir: bool = False
    ) -> Tuple[bool, PluginScanResult]:
        """Validates with PluginScanner (rejecting unsafe plugins) and saves safely."""
        skill_text = str(plugin.get("raw_skill_md") or plugin.get("skill_prompt") or "")
        scan = PluginScanner.scan(plugin, skill_text=skill_text)
        if scan.blocked:
            return False, scan

        clean_item = dict(plugin)
        clean_item.setdefault("scope", "global")
        if not clean_item.get("slug"):
            clean_item["slug"] = sanitize_skill_slug(
                str(clean_item.get("id") or clean_item.get("name") or "custom")
                .replace("learned_", "")
                .replace("_", "-")
            )
        clean_item["id"] = normalize_skill_id(
            clean_item.get("id"),
            fallback_slug=str(clean_item["slug"]),
            scope=str(clean_item.get("scope") or "global"),
        )
        if not clean_item.get("slash_command"):
            clean_item["slash_command"] = f"/{clean_item['slug']}"
        clean_item["trust_score"] = scan.trust_score
        clean_item["trust_badge"] = scan.trust_badge
        clean_item["scan_findings"] = scan.findings

        if save_bundle_dir:
            pid = re.sub(
                r"[^a-zA-Z0-9_\-]", "_", str(clean_item.get("id") or "custom_plugin")
            )
            target_dir = self.bundles_dir / pid
            target_dir.mkdir(parents=True, exist_ok=True)
            manifest_copy = {
                k: v
                for k, v in clean_item.items()
                if k not in ("skill_prompt", "raw_skill_md")
            }
            (target_dir / "pai-plugin.json").write_text(
                json.dumps(manifest_copy, indent=2), encoding="utf-8"
            )
            if skill_text.strip():
                (target_dir / "SKILL.md").write_text(
                    skill_text.strip() + "\n", encoding="utf-8"
                )
            self._invalidate_bundle_dir(target_dir)
            return True, scan

        self.plugins_json_path.parent.mkdir(parents=True, exist_ok=True)
        curr = self._load_legacy_plugins()
        curr = [x for x in curr if x.get("id") != clean_item.get("id")]
        curr.append({k: v for k, v in clean_item.items() if k != "raw_skill_md"})
        self.plugins_json_path.write_text(json.dumps(curr, indent=2), encoding="utf-8")
        self._invalidate_legacy_cache()
        return True, scan

    @staticmethod
    def _expand_semantic_tokens(query: str) -> set[str]:
        """Extracts stopword-filtered tokens and cross-lingual (Singlish/English) workflow synonyms."""
        q_low = (query or "").lower()
        raw_tokens = _TOKEN_RE.findall(q_low)
        tokens = {
            tok
            for tok in raw_tokens
            if tok not in _SKILL_QUERY_STOPWORDS
            and (len(tok) >= 3 or tok in _SHORT_TECH_TOKENS)
        }
        expanded = set(tokens)
        for tok in list(tokens):
            syns = _SEMANTIC_SYNONYM_MAP.get(tok)
            if syns is not None:
                expanded.update(syns)
        if "web app" in q_low or "webapp" in q_low:
            expanded.update({"web", "html", "css", "javascript", "frontend", "webapp"})
        return expanded

    def _get_custom_inverted_index(
        self, all_custom: Sequence[Dict[str, Any]]
    ) -> Tuple[List[_PrecomputedSkillIndex], _SkillInvertedIndex]:
        key = tuple(id(p) for p in all_custom)
        with self._cache_lock:
            cached = self._custom_inverted_cache
            if cached is not None and cached[0] == key:
                return cached[1], cached[2]
        precomputed = [self._lookup_precomputed(p) for p in all_custom]
        inv = _build_skill_inverted_index(all_custom, precomputed)
        with self._cache_lock:
            self._custom_inverted_cache = (key, precomputed, inv)
        return precomputed, inv

    @staticmethod
    def _collect_indexed_matches(
        skills: Sequence[Dict[str, Any]],
        indices: Sequence[_PrecomputedSkillIndex],
        inv: _SkillInvertedIndex,
        q_tokens: set[str],
        q_eligible: set[str],
        forced_set: set[str],
    ) -> List[Tuple[Dict[str, Any], _PrecomputedSkillIndex]]:
        matched_pos: set[int] = set(inv.pinned_indices)
        tag_map = inv.tag_token_to_indices
        for tok in q_tokens:
            hits = tag_map.get(tok)
            if hits:
                matched_pos.update(hits)
        if len(q_eligible) >= 3:
            hay_map = inv.hay_token_to_indices
            hay_counts: Dict[int, int] = {}
            for tok in q_eligible:
                hits = hay_map.get(tok)
                if hits:
                    for pos in hits:
                        if pos not in matched_pos:
                            cnt = hay_counts.get(pos, 0) + 1
                            if cnt >= 3:
                                matched_pos.add(pos)
                            else:
                                hay_counts[pos] = cnt
        if forced_set:
            id_map = inv.id_or_slug_to_indices
            for fid in forced_set:
                hits = id_map.get(fid)
                if hits:
                    matched_pos.update(hits)
        return [(skills[i], indices[i]) for i in sorted(matched_pos)]

    def select_active_skills(
        self,
        query: str = "",
        base_catalog: Optional[Sequence[Dict[str, Any]]] = None,
        max_items: int = 6,
        project_path: str = "",
        force_skill_ids: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Ranks and selects active custom/learned/workspace/ECC skills using stopword-filtered matching & 3-stage disclosure."""
        all_custom = self.load_all_custom_plugins(
            project_path=project_path, include_external=False
        )
        candidates: List[Dict[str, Any]] = []
        q_tokens = self._expand_semantic_tokens(query)
        q_eligible = (
            {tok for tok in q_tokens if len(tok) >= 3 or tok in _SHORT_TECH_TOKENS}
            if q_tokens
            else set()
        )
        has_pinned_build_intent = (
            bool(q_tokens & _PINNED_BUILD_TOKENS) if q_tokens else False
        )
        forced_set = {
            str(fid).strip() for fid in (force_skill_ids or []) if str(fid).strip()
        }

        indexed_skills: List[Tuple[Dict[str, Any], _PrecomputedSkillIndex]] = []
        if q_tokens:
            custom_indices, custom_inv = self._get_custom_inverted_index(all_custom)
            indexed_skills.extend(
                self._collect_indexed_matches(
                    all_custom,
                    custom_indices,
                    custom_inv,
                    q_tokens,
                    q_eligible,
                    forced_set,
                )
            )
            ecc_skills = load_ecc_skills_catalog()
            with _ECC_CACHE_LOCK:
                if (
                    ecc_skills is _ECC_SKILLS_CACHE
                    and _ECC_SKILLS_INDEX is not None
                    and _ECC_SKILLS_INVERTED_INDEX is not None
                    and len(_ECC_SKILLS_INDEX) == len(ecc_skills)
                ):
                    ecc_indices = _ECC_SKILLS_INDEX
                    ecc_inv = _ECC_SKILLS_INVERTED_INDEX
                else:
                    ecc_indices = [_precompute_skill_index(p) for p in ecc_skills]
                    ecc_inv = _build_skill_inverted_index(ecc_skills, ecc_indices)
            indexed_skills.extend(
                self._collect_indexed_matches(
                    ecc_skills,
                    ecc_indices,
                    ecc_inv,
                    q_tokens,
                    q_eligible,
                    forced_set,
                )
            )
        else:
            indexed_skills.extend((p, self._lookup_precomputed(p)) for p in all_custom)
            if forced_set:
                ecc_skills = load_ecc_skills_catalog()
                with _ECC_CACHE_LOCK:
                    if (
                        ecc_skills is _ECC_SKILLS_CACHE
                        and _ECC_SKILLS_INDEX is not None
                        and len(_ECC_SKILLS_INDEX) == len(ecc_skills)
                    ):
                        indexed_skills.extend(zip(ecc_skills, _ECC_SKILLS_INDEX))
                    else:
                        indexed_skills.extend(
                            (p, _precompute_skill_index(p)) for p in ecc_skills
                        )

        for p, idx in indexed_skills:
            pid = str(p.get("id") or "")
            is_forced = pid in forced_set or str(p.get("slug") or "") in forced_set
            if p.get("scan_blocked"):
                continue
            if not is_forced and not p.get("enabled", True):
                continue
            if not idx.has_body:
                continue

            if q_tokens:
                tag_hits = 2 * len(q_tokens & idx.tag_lookup)
                text_hits = len(q_eligible & idx.hay_tokens)
                overlap = tag_hits + text_hits
            else:
                tag_hits = 0
                overlap = 0 if forced_set else 1

            is_learned = bool(p.get("auto_learned")) or pid.startswith("learned_")
            is_workspace = p.get("scope") == "project"
            usage_count = int(p.get("usage_count", 0) or 0)
            usage_bonus = min(3, usage_count // 2)

            if not is_forced and q_tokens:
                if p.get("pinned") or p.get("category") == "User Workflow Style":
                    # Apply pinned user habits when the prompt actually mentions relevant workflow terms or general build intent
                    if overlap == 0 and not has_pinned_build_intent:
                        continue
                elif overlap < 3 and tag_hits < 2:
                    continue

            score = (
                (100 if is_forced else 0)
                + overlap
                + (4 if is_workspace else 0)
                + (3 if p.get("pinned") else 0)
                + (2 if is_learned else 0)
                + usage_bonus
            )
            body_limit = 1800 if is_forced else 750
            candidates.append(
                {
                    "id": pid,
                    "slug": str(p.get("slug") or ""),
                    "slash_command": str(p.get("slash_command") or ""),
                    "scope": str(p.get("scope") or "global"),
                    "score": score,
                    "forced": is_forced,
                    "name": str(p.get("name", pid or "plugin")),
                    "category": str(p.get("category", "Extension")),
                    "description": idx.clean_desc,
                    "auto_learned": is_learned,
                    "usage_count": usage_count,
                    "body": idx.clean_body[:body_limit],
                    "level3_files": list(p.get("level3_files") or []),
                }
            )

        if base_catalog:
            active_builtin_names = [
                str(item.get("name"))
                for item in base_catalog
                if item.get("enabled") and item.get("name")
            ]
            if active_builtin_names:
                candidates.insert(
                    0,
                    {
                        "id": "_core_capabilities",
                        "score": 999,
                        "name": "Active Core Capabilities",
                        "category": "Core",
                        "auto_learned": False,
                        "usage_count": 0,
                        "body": "Enabled built-in capabilities: "
                        + ", ".join(active_builtin_names[:8]),
                    },
                )

        candidates.sort(key=lambda c: -int(c["score"]))
        return candidates[:max_items]

    def format_active_skills_context(
        self,
        query: str = "",
        base_catalog: Optional[Sequence[Dict[str, Any]]] = None,
        max_chars: int = 2400,
        project_path: str = "",
        force_skill_ids: Optional[Sequence[str]] = None,
        preselected: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> str:
        """Selects active skills with 3-stage progressive disclosure (Level 1 index -> Level 2 full body -> Level 3 file index)."""
        if preselected is not None:
            candidates = list(preselected)
        else:
            candidates = self.select_active_skills(
                query=query,
                base_catalog=base_catalog,
                max_items=8,
                project_path=project_path,
                force_skill_ids=force_skill_ids,
            )
        lines: List[str] = []
        used = 0
        expanded_skills = 0
        for c in candidates:
            is_core = c.get("id") == "_core_capabilities"
            if is_core or c.get("forced") or expanded_skills < 3:
                l3 = c.get("level3_files") or []
                l3_note = (
                    f"\n  (Level-3 resources available: {', '.join(l3[:5])})"
                    if l3
                    else ""
                )
                entry = f"- [{c['category']}] {c['name']}: {c['body']}{l3_note}"
                if not is_core:
                    expanded_skills += 1
            else:
                # Level 1 Progressive Disclosure: concise name + "Use when..." description
                short_summary = (
                    str(c.get("description") or c["body"]).split(".")[0].strip()[:120]
                )
                entry = f"- [Index: {c['category']}] {c['name']} ({short_summary})"
            if used + len(entry) + 1 > max_chars:
                break
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines)

    def collect_plugin_slash_commands(
        self,
        project_path: str = "",
        include_external: bool = False,
    ) -> List[Dict[str, str]]:
        """Exports custom/learned/workspace skill `/slug` commands plus curated ECC slash commands."""
        cmds: List[Dict[str, str]] = []
        seen_cmds: set[str] = set()
        for p in self.load_all_custom_plugins(
            project_path=project_path, include_external=include_external
        ):
            if not p.get("enabled", True) or p.get("scan_blocked"):
                continue
            scope_lbl = (
                "Workspace Skill" if p.get("scope") == "project" else "Workflow Skill"
            )
            slug = str(p.get("slug") or "").strip()
            skill_cmd = (
                str(p.get("slash_command") or (f"/{slug}" if slug else ""))
                .strip()
                .lower()
            )
            if skill_cmd and skill_cmd not in seen_cmds:
                seen_cmds.add(skill_cmd)
                cmds.append(
                    {
                        "cmd": skill_cmd,
                        "desc": str(
                            p.get("description")
                            or f"Run {p.get('name', slug)} workflow"
                        )[:120],
                        "cat": scope_lbl,
                        "skill_id": str(p.get("id") or ""),
                        "template": "",
                    }
                )
            for sc in p.get("slash_commands") or []:
                if isinstance(sc, dict) and sc.get("cmd"):
                    cmd_str = str(sc["cmd"])
                    if cmd_str not in seen_cmds:
                        seen_cmds.add(cmd_str)
                        cmds.append(
                            {
                                "cmd": cmd_str,
                                "desc": str(
                                    sc.get("desc")
                                    or p.get("description")
                                    or "Plugin command"
                                ),
                                "cat": f"Plugin:{p.get('name', p.get('id', 'custom'))}",
                                "skill_id": str(p.get("id") or ""),
                                "template": str(sc.get("template") or ""),
                            }
                        )
        for ec in load_ecc_commands_catalog():
            cmd_str = str(ec.get("cmd") or "").strip()
            if cmd_str and cmd_str not in seen_cmds:
                seen_cmds.add(cmd_str)
                cmds.append(
                    {
                        "cmd": cmd_str,
                        "desc": str(ec.get("desc") or f"ECC command {cmd_str}"),
                        "cat": str(ec.get("cat") or "ECC Workflow"),
                        "template": "",
                    }
                )
        return cmds


def resolve_skill_slash_command(
    raw_prompt: str,
    plugin_mgr: PluginBundleManager,
    project_path: str = "",
) -> Optional[Dict[str, Any]]:
    """Matches `/skill <slug> [args]`, `/skill:<slug> [args]`, or `/<skill-slug> [args]` against active skills."""
    stripped = (raw_prompt or "").strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped.split(None, 1)
    head = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    target_slug = ""
    if head == "/skill" and rest:
        sub_parts = rest.split(None, 1)
        target_slug = sub_parts[0].lower().lstrip("/")
        rest = sub_parts[1].strip() if len(sub_parts) > 1 else ""
    elif head.startswith("/skill:"):
        target_slug = head[len("/skill:") :].strip().lstrip("/")
    else:
        target_slug = head.lstrip("/")

    if not target_slug:
        return None

    plugins = plugin_mgr.load_all_custom_plugins(
        project_path=project_path, include_external=False
    )
    for p in plugins:
        if p.get("scan_blocked") or not p.get("enabled", True):
            continue
        pid = str(p.get("id") or "").lower()
        pslug = str(p.get("slug") or "").lower()
        pcmd = str(p.get("slash_command") or "").lower().lstrip("/")
        if target_slug in (pslug, pcmd, pid):
            return {
                "skill_id": str(p.get("id") or ""),
                "slug": str(p.get("slug") or target_slug),
                "name": str(p.get("name") or target_slug),
                "slash_command": str(p.get("slash_command") or f"/{target_slug}"),
                "scope": str(p.get("scope") or "global"),
                "arguments": rest,
                "skill_prompt": str(p.get("skill_prompt") or "")[:1800],
            }
    return None
