# ruff: noqa: E402
"""Static asset route handlers for HUGUR Studio UI (HTML, CSS, ES modules, assets)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..router import RouteContext, RouteRegistry
from ..state import runtime_state
from ..updater import _resolve_ui_dir

_TOP_LEVEL_JS_ROUTES = (
    "/a11y_live.js",
    "/app.js",
    "/csp_sanitizer.js",
    "/keyboard_menu_helper.js",
    "/mcp_app_host.js",
    "/openui_host.js",
    "/markdown_core.js",
    "/markdown_worker.js",
    "/poller.js",
    "/rich_render.js",
    "/splash.js",
    "/sse_stream.js",
    "/theme_init.js",
)


def _desktop_dir() -> Path:
    override = runtime_state.bridge_server_file
    if override:
        return Path(override).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def _handle_html(self: Any, ctx: RouteContext) -> None:
    ui_dir = _resolve_ui_dir(_desktop_dir())
    html_name = "index.html" if ctx.path in ("/", "/index.html") else "splash.html"
    index_file = ui_dir / html_name
    if index_file.is_file() and self._serve_static_file(
        index_file,
        "text/html; charset=utf-8",
        ctx.query_params,
        include_csp=True,
        allow_immutable=False,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_root_css(self: Any, ctx: RouteContext) -> None:
    ui_dir = _resolve_ui_dir(_desktop_dir())
    css_file = ui_dir / ctx.path.lstrip("/")
    if css_file.is_file() and self._serve_static_file(
        css_file,
        "text/css; charset=utf-8",
        ctx.query_params,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_styles(self: Any, ctx: RouteContext) -> None:
    ui_dir = _resolve_ui_dir(_desktop_dir())
    rel_style = ctx.path[len("/styles/") :].strip("/")
    rel_parts = [p for p in rel_style.split("/") if p]
    if not rel_parts or any(p in (".", "..") or "\\" in p for p in rel_parts):
        self._send_error_response(403, "Forbidden style path")
        return
    styles_root = (ui_dir / "styles").resolve()
    try:
        cand = (ui_dir / "styles").joinpath(*rel_parts).resolve()
    except Exception:
        self._send_error_response(403, "Forbidden style path")
        return
    if not cand.is_relative_to(styles_root) or cand.suffix.lower() != ".css":
        self._send_error_response(403, "Forbidden style path")
        return
    if cand.is_file() and self._serve_static_file(
        cand,
        "text/css; charset=utf-8",
        ctx.query_params,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_modules(self: Any, ctx: RouteContext) -> None:
    """Serve browser-native ES modules from desktop/ui/modules/ with traversal containment."""
    ui_dir = _resolve_ui_dir(_desktop_dir())
    rel_mod = ctx.path[len("/modules/") :].strip("/")
    rel_parts = [p for p in rel_mod.split("/") if p]
    if not rel_parts or any(p in (".", "..") or "\\" in p for p in rel_parts):
        self._send_error_response(403, "Forbidden module path")
        return
    modules_root = (ui_dir / "modules").resolve()
    try:
        cand = (ui_dir / "modules").joinpath(*rel_parts).resolve()
    except Exception:
        self._send_error_response(403, "Forbidden module path")
        return
    if not cand.is_relative_to(modules_root) or cand.suffix.lower() not in (
        ".js",
        ".mjs",
    ):
        self._send_error_response(403, "Forbidden module path")
        return
    if cand.is_file() and self._serve_static_file(
        cand,
        "application/javascript; charset=utf-8",
        ctx.query_params,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_top_level_js(self: Any, ctx: RouteContext) -> None:
    ui_dir = _resolve_ui_dir(_desktop_dir())
    js_file = ui_dir / ctx.path.lstrip("/")
    if js_file.is_file() and self._serve_static_file(
        js_file,
        "application/javascript; charset=utf-8",
        ctx.query_params,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_manifest(self: Any, ctx: RouteContext) -> None:
    ui_dir = _resolve_ui_dir(_desktop_dir())
    manifest_file = ui_dir / "manifest.json"
    if manifest_file.is_file() and self._serve_static_file(
        manifest_file,
        "application/manifest+json; charset=utf-8",
        ctx.query_params,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_favicon(self: Any, ctx: RouteContext) -> None:
    desktop_dir = _desktop_dir()
    ui_dir = _resolve_ui_dir(desktop_dir)
    ico_file = None
    for cand in (
        ui_dir / "assets" / "hugur.ico",
        desktop_dir / "assets" / "hugur.ico",
        ui_dir / "assets" / "pai.ico",
        desktop_dir / "assets" / "pai.ico",
    ):
        if cand.is_file():
            ico_file = cand
            break
    if ico_file is not None and self._serve_static_file(
        ico_file,
        "image/x-icon",
        ctx.query_params,
    ):
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_assets(self: Any, ctx: RouteContext) -> None:
    desktop_dir = _desktop_dir()
    ui_dir = _resolve_ui_dir(desktop_dir)
    rel_asset = ctx.path[len("/assets/") :].strip("/")
    rel_parts = [p for p in rel_asset.split("/") if p]
    if not rel_parts or any(p in (".", "..") or "\\" in p for p in rel_parts):
        self._send_error_response(403, "Forbidden asset path")
        return
    asset_file = None
    for base_assets in (ui_dir / "assets", desktop_dir / "assets"):
        try:
            base_resolved = base_assets.resolve()
            cand = (base_assets.joinpath(*rel_parts)).resolve()
            if cand.is_relative_to(base_resolved) and cand.is_file():
                asset_file = cand
                break
        except Exception:
            continue
    if asset_file is not None:
        low_name = asset_file.name.lower()
        if low_name.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif low_name.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif low_name.endswith(".png"):
            ctype = "image/png"
        elif low_name.endswith(".svg"):
            ctype = "image/svg+xml"
        elif low_name.endswith(".ico"):
            ctype = "image/x-icon"
        elif low_name.endswith(".woff2"):
            ctype = "font/woff2"
        elif low_name.endswith(".woff"):
            ctype = "font/woff"
        elif low_name.endswith(".ttf"):
            ctype = "font/ttf"
        else:
            ctype = "application/octet-stream"
        if self._serve_static_file(asset_file, ctype, ctx.query_params):
            return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def _handle_generated_images(self: Any, ctx: RouteContext) -> None:
    fname = ctx.path.split("/")[-1]
    if ".." in fname or "/" in fname or "\\" in fname:
        self._send_error_response(403, "Forbidden")
        return
    img_path = Path.home() / ".pai" / "generated_images" / fname
    if img_path.is_file():
        ctype = (
            "image/png"
            if fname.endswith(".png")
            else "image/jpeg"
            if fname.endswith((".jpg", ".jpeg"))
            else "image/webp"
        )
        self._send_bytes(200, img_path.read_bytes(), ctype)
        return
    self._send_error_response(404, f"Not Found: {ctx.path}")


def register_routes(registry: RouteRegistry) -> None:
    """Register all static UI and generated-image routes."""
    registry.register_paths(
        "GET",
        ("/", "/index.html", "/splash.html"),
        _handle_html,
        namespace="static",
        require_token=False,
        enforce_workspace=False,
    )
    registry.register_paths(
        "GET",
        ("/style.css", "/openui_theme.css"),
        _handle_root_css,
        namespace="static",
        require_token=False,
        enforce_workspace=False,
    )
    registry.register(
        "GET",
        "/styles/*",
        _handle_styles,
        namespace="static",
        matcher=lambda p: p.startswith("/styles/"),
        require_token=False,
        enforce_workspace=False,
    )
    registry.register(
        "GET",
        "/modules/*",
        _handle_modules,
        namespace="static",
        matcher=lambda p: p.startswith("/modules/"),
        require_token=False,
        enforce_workspace=False,
    )
    registry.register_paths(
        "GET",
        _TOP_LEVEL_JS_ROUTES,
        _handle_top_level_js,
        namespace="static",
        require_token=False,
        enforce_workspace=False,
    )
    registry.register(
        "GET",
        "/manifest.json",
        _handle_manifest,
        namespace="static",
        require_token=False,
        enforce_workspace=False,
    )
    registry.register(
        "GET",
        "/favicon.ico",
        _handle_favicon,
        namespace="static",
        require_token=False,
        enforce_workspace=False,
    )
    registry.register(
        "GET",
        "/assets/*",
        _handle_assets,
        namespace="static",
        matcher=lambda p: p.startswith("/assets/"),
        require_token=False,
        enforce_workspace=False,
    )
    registry.register(
        "GET",
        "/generated_images/*",
        _handle_generated_images,
        namespace="static",
        matcher=lambda p: p.startswith("/generated_images/"),
        require_token=True,
        enforce_workspace=False,
    )
