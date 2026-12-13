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
import re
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


_ECC_SKILLS_CACHE: Optional[List[Dict[str, Any]]] = None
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
    """Loads curated ECC skills compiled from affaan-m/ECC (cached)."""
    global _ECC_SKILLS_CACHE
    if _ECC_SKILLS_CACHE is not None and not force_reload:
        return _ECC_SKILLS_CACHE
    path = _find_catalog_file("ecc_skills_catalog.json")
    if path is None:
        _ECC_SKILLS_CACHE = []
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        _ECC_SKILLS_CACHE = [
            s for s in (raw.get("skills") or []) if isinstance(s, dict) and s.get("id")
        ]
    except Exception:
        _ECC_SKILLS_CACHE = []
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
        if not self.bundles_dir.is_dir():
            return []
        out: List[Dict[str, Any]] = []
        for sub in sorted(self.bundles_dir.iterdir()):
            item = self._hydrate_bundle_from_dir(
                sub, root_boundary=self.bundles_dir, default_scope="global"
            )
            if item is not None:
                out.append(item)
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
        if not ws_path.is_dir() or ingest._is_symlink_or_reparse(ws_path):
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
            if not skills_root.is_dir() or ingest._is_symlink_or_reparse(skills_root):
                continue
            try:
                if not skills_root.resolve(strict=True).is_relative_to(ws_root):
                    continue
            except Exception:
                continue
            for sub in sorted(skills_root.iterdir()):
                item = self._hydrate_bundle_from_dir(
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
                if src_label != ".hugur/skills":
                    item["external_discovered"] = True
                out.append(item)
        return out

    def load_all_custom_plugins(
        self,
        project_path: str = "",
        include_external: bool = False,
    ) -> List[Dict[str, Any]]:
        """Loads global bundles, legacy ~/.pai/plugins.json, and optional workspace-scoped skills with Trust Scan."""
        merged: Dict[str, Dict[str, Any]] = {}
        for item in self._load_legacy_plugins():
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
            return True, scan

        self.plugins_json_path.parent.mkdir(parents=True, exist_ok=True)
        curr = self._load_legacy_plugins()
        curr = [x for x in curr if x.get("id") != clean_item.get("id")]
        curr.append({k: v for k, v in clean_item.items() if k != "raw_skill_md"})
        self.plugins_json_path.write_text(json.dumps(curr, indent=2), encoding="utf-8")
        return True, scan

    @staticmethod
    def _expand_semantic_tokens(query: str) -> set[str]:
        """Extracts stopword-filtered tokens and cross-lingual (Singlish/English) workflow synonyms."""
        q_low = (query or "").lower()
        raw_tokens = re.findall(r"[a-zA-Z0-9_]{2,}", q_low)
        tokens = {
            tok
            for tok in raw_tokens
            if tok not in _SKILL_QUERY_STOPWORDS
            and (len(tok) >= 3 or tok in _SHORT_TECH_TOKENS)
        }
        synonym_map = {
            "webapp": {
                "web",
                "html",
                "css",
                "javascript",
                "frontend",
                "ui",
                "website",
                "app",
            },
            "website": {"web", "html", "css", "javascript", "frontend", "ui"},
            "html": {"web", "webapp", "css", "javascript", "frontend", "dom"},
            "hadanna": {"build", "create", "develop", "app", "web", "workflow"},
            "hadamu": {"build", "create", "develop", "app", "web", "workflow"},
            "api": {
                "backend",
                "fastapi",
                "rest",
                "endpoint",
                "server",
                "database",
                "sql",
            },
            "game": {"canvas", "threejs", "animation", "loop", "audio", "physics"},
            "security": {
                "audit",
                "auth",
                "secret",
                "xss",
                "sqli",
                "hardening",
                "owasp",
            },
            "bug": {"debug", "fix", "error", "trace", "qa", "test"},
            "error": {"debug", "fix", "bug", "qa"},
            "ui": {"ux", "css", "design", "frontend", "responsive", "accessibility"},
        }
        expanded = set(tokens)
        for tok in list(tokens):
            if tok in synonym_map:
                expanded.update(synonym_map[tok])
        if "web app" in q_low or "webapp" in q_low:
            expanded.update({"web", "html", "css", "javascript", "frontend", "webapp"})
        return expanded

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
        forced_set = {
            str(fid).strip() for fid in (force_skill_ids or []) if str(fid).strip()
        }
        ecc_skills = load_ecc_skills_catalog() if (q_tokens or forced_set) else []

        for p in list(all_custom) + list(ecc_skills):
            pid = str(p.get("id") or "")
            is_forced = pid in forced_set or str(p.get("slug") or "") in forced_set
            if p.get("scan_blocked"):
                continue
            if not is_forced and not p.get("enabled", True):
                continue
            body = str(p.get("skill_prompt") or p.get("description") or "").strip()
            if not body:
                continue
            clean_body = ingest.defang_envelope_markers(body).replace(
                "[[SRC:", "[ [SRC:"
            )
            tags = [str(t).lower() for t in (p.get("tags") or []) if str(t).strip()]
            tag_parts = {
                part
                for t in tags
                for part in re.split(r"[-_\s]+", t)
                if part and part not in _SKILL_QUERY_STOPWORDS
            }
            desc_str = str(p.get("description") or "")
            hay = f"{pid} {p.get('slug', '')} {p.get('name', '')} {p.get('category', '')} {desc_str} {' '.join(tags)} {clean_body}".lower()
            hay_tokens = set(re.findall(r"[a-zA-Z0-9_]{2,}", hay))

            if q_tokens:
                tag_hits = sum(2 for tok in q_tokens if tok in tags or tok in tag_parts)
                text_hits = sum(
                    1
                    for tok in q_tokens
                    if tok in hay_tokens
                    and (len(tok) >= 3 or tok in _SHORT_TECH_TOKENS)
                )
                overlap = tag_hits + text_hits
            else:
                tag_hits = 0
                overlap = 0 if forced_set else 1

            is_learned = bool(p.get("auto_learned")) or pid.startswith("learned_")
            is_workspace = p.get("scope") == "project"
            usage_bonus = min(3, int(p.get("usage_count", 0) or 0) // 2)

            if not is_forced and q_tokens:
                if p.get("pinned") or p.get("category") == "User Workflow Style":
                    # Apply pinned user habits when the prompt actually mentions relevant workflow terms or general build intent
                    if overlap == 0 and not any(
                        tok in q_tokens
                        for tok in (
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
                        )
                    ):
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
                    "description": ingest.defang_envelope_markers(desc_str).strip()[
                        :220
                    ],
                    "auto_learned": is_learned,
                    "usage_count": int(p.get("usage_count", 0) or 0),
                    "body": clean_body[:body_limit],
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
    ) -> str:
        """Selects active skills with 3-stage progressive disclosure (Level 1 index -> Level 2 full body -> Level 3 file index)."""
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
