"""Canonical asset allowlists and exclusion sets for HUGUR Studio packaging and updates.

Pure stdlib-only constants module shared across:
- ``tools/package_release.py``
- ``tools/update_installed_desktop_pai.py``
"""

from __future__ import annotations

# Canonical top-level UI files in desktop/ui/
UI_FILES: tuple[str, ...] = (
    "index.html",
    "splash.html",
    "splash.js",
    "theme_init.js",
    "style.css",
    "a11y_live.js",
    "poller.js",
    "sse_stream.js",
    "app.js",
    "csp_sanitizer.js",
    "keyboard_menu_helper.js",
    "manifest.json",
    "markdown_core.js",
    "markdown_worker.js",
    "mcp_app_host.js",
    "openui_host.js",
    "openui_theme.css",
    "rich_render.js",
    "VERSION",
)

# UI files that must never overwrite root install files (ADR-005 launcher manifest.json protection)
UI_ROOT_PROTECTED_FILES: frozenset[str] = frozenset(
    {
        "manifest.json",
    }
)

# Explicit allowlist of runtime JSON data files shipped from research/
# (excludes non-runtime artifacts such as research/sandbox_results.json)
RESEARCH_DATA_FILES: tuple[str, ...] = (
    "trust.json",
    "model_profiles.json",
    "catalog.json",
    "openui_spec.json",
    "agency_agents_catalog.json",
    "ecc_skills_catalog.json",
    "ecc_commands_catalog.json",
    "conformance/tier_policy_vectors.json",
    "conformance/url_policy_vectors.json",
    "conformance/ingest_vectors.json",
    "conformance/verify_loop_vectors.json",
    "conformance/ed25519_vectors.json",
)

# Forwarding shims in research/ that must never overwrite canonical root desktop modules
RESEARCH_FLAT_ROOT_EXCLUDED_SHIMS: frozenset[str] = frozenset(
    {
        "desktop_launcher.py",
        "apply_pending_update.py",
    }
)

# Canonical subdirectories inside desktop/ui/
UI_SUBDIRS: tuple[str, ...] = (
    "assets",
    "styles",
    "modules",
)

# Canonical root desktop backend files shipped from desktop/
DESKTOP_BACKEND_FILES: tuple[str, ...] = (
    "asset_manifest.py",
    "attachment_vault.py",
    "bridge_server.py",
    "desktop_launcher.py",
    "apply_pending_update.py",
    "workspace_guard.py",
    "launch_desktop.bat",
)

# Canonical desktop backend Python packages shipped from desktop/
DESKTOP_BACKEND_PACKAGES: tuple[str, ...] = ("bridge",)
