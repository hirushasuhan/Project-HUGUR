"""Prune out-of-scope / non-software agents from `research/agency_agents_catalog.json`.

Keeps HUGUR Studio's @mention roster strictly focused on Software Engineering,
AI/RAG, Security, Testing/QA, UI/UX Design, DevOps/GitHub/Terminal, Product,
and Technical Research roles.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Set

CATALOG_PATH = (
    Path(__file__).resolve().parent.parent / "research" / "agency_agents_catalog.json"
)

DROP_DIVISIONS: Set[str] = {
    "academic",
    "finance",
    "game-development",
    "gis",
    "healthcare",
    "paid-media",
    "sales",
}

KEEP_MARKETING_IDS: Set[str] = {
    "marketing-seo-specialist",
}

KEEP_SPATIAL_MOVE_TO_ENG: Set[str] = {
    "terminal-integration-specialist",
}

KEEP_SUPPORT_IDS: Set[str] = {
    "support-analytics-reporter",
    "support-executive-summary-generator",
    "support-infrastructure-maintainer",
}

DROP_SPECIFIC_IDS: Set[str] = {
    # Design niche / gimmick
    "design-whimsy-injector",
    "design-visual-storyteller",
    # Engineering regional/niche CMS/vendor bloat
    "engineering-ats-validator-architect",
    "engineering-china-network-engineer",
    "engineering-drupal-performance",
    "engineering-drupal-shopping-cart",
    "engineering-electrical-engineer",
    "engineering-feishu-integration-developer",
    "engineering-filament-optimization-specialist",
    "engineering-gaussdb-expert",
    "engineering-servicenow-developer-mentor",
    "engineering-uswds-developer",
    "engineering-wechat-mini-program-developer",
    "engineering-wordpress-performance",
    "engineering-wordpress-shopping-cart",
    "ecc-bengali-reviewer",
    "ecc-fsharp-reviewer",
    "ecc-gdscript-reviewer",
    "ecc-harmonyos-app-resolver",
    "ecc-healthcare-reviewer",
    "ecc-opensource-forker",
    "ecc-opensource-packager",
    # Non-software specialized business/vertical roles
    "accounts-payable-agent",
    "business-strategist",
    "change-management-consultant",
    "chief-financial-officer",
    "corporate-training-designer",
    "customer-service",
    "customer-success-manager",
    "esg-sustainability-officer",
    "government-digital-presales-consultant",
    "grant-writer",
    "healthcare-aging-parent-care-companion",
    "healthcare-customer-service",
    "healthcare-marketing-compliance",
    "hospitality-guest-services",
    "hr-onboarding",
    "identity-graph-operator",
    "legal-billing-time-tracking",
    "legal-client-intake",
    "legal-document-review",
    "loan-officer-assistant",
    "ma-integration-manager",
    "medical-billing-coding-specialist",
    "operations-manager",
    "organizational-psychologist",
    "personal-growth-mentor",
    "real-estate-buyer-seller",
    "recruitment-specialist",
    "resume-tailor",
    "retail-customer-returns",
    "sales-data-extraction-agent",
    "sales-outreach",
    "specialized-civil-engineer",
    "specialized-cultural-intelligence-strategist",
    "specialized-fedramp-rmf-compliance",
    "specialized-focus-music-architect",
    "specialized-french-consulting-market",
    "specialized-korean-business-navigator",
    "specialized-pricing-analyst",
    "specialized-salesforce-architect",
    "specialized-strategy-duel-agent",
    "study-abroad-advisor",
    "supply-chain-strategist",
    "zk-steward",
}


def is_in_scope(agent: Dict[str, Any]) -> bool:
    aid = str(agent.get("id") or "").strip().lower()
    div = str(agent.get("division") or "").strip().lower()
    if not aid:
        return False
    if aid in DROP_SPECIFIC_IDS:
        return False
    if div in DROP_DIVISIONS:
        return False
    if div == "marketing" and aid not in KEEP_MARKETING_IDS:
        return False
    if div == "spatial-computing" and aid not in KEEP_SPATIAL_MOVE_TO_ENG:
        return False
    if div == "support" and aid not in KEEP_SUPPORT_IDS:
        return False
    return True


def prune_catalog(catalog_path: Path = CATALOG_PATH) -> Dict[str, Any]:
    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    orig_agents = [a for a in (raw.get("agents") or []) if isinstance(a, dict)]
    kept: List[Dict[str, Any]] = []
    removed_ids: List[str] = []

    for ag in orig_agents:
        if not is_in_scope(ag):
            removed_ids.append(str(ag.get("id")))
            continue
        item = dict(ag)
        if str(item.get("id")).lower() in KEEP_SPATIAL_MOVE_TO_ENG:
            item["division"] = "engineering"
            item["category"] = "Engineering / Terminal & Shell"
            item.setdefault("short_alias", "terminal-integration-specialist")
        if str(item.get("id")).lower() == "marketing-seo-specialist":
            item["division"] = "product"
            item["category"] = "Product / Web SEO & GEO"
        kept.append(item)

    raw["count"] = len(kept)
    raw["scope_pruned"] = True
    raw["agents"] = kept
    catalog_path.write_text(
        json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    divs: Dict[str, int] = {}
    for a in kept:
        d = str(a.get("division") or "specialized")
        divs[d] = divs.get(d, 0) + 1
    return {
        "before": len(orig_agents),
        "after": len(kept),
        "removed": len(removed_ids),
        "divisions": divs,
    }


if __name__ == "__main__":
    stats = prune_catalog()
    print(json.dumps(stats, indent=2))
