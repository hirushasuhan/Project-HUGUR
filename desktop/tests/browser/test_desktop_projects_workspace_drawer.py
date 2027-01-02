"""
Automated browser E2E and negative-control tests for the Code Studio
collapsible Project Workspaces drawer and Files toggle (T185).

Verifies:
1. At 1024x768 with the main app sidebar expanded and an active workspace,
   #projects-workspaces-drawer starts closed (collapsed, aria-hidden="true",
   inert), .code-editor-pane measures at least 520px wide, and the empty
   editor placeholder renders without right-edge clipping.
2. At 1280x800, Code Studio spans full content width and keeps the editor
   above the fold without horizontal overflow.
3. Clicking #btn-toggle-projects-workspaces-drawer opens the slide-over drawer
   with New Project Workspace and Saved Workspaces; pressing Escape closes it
   and returns focus to the toggle button. Backdrop click and close button
   click also close the drawer.
4. Selecting a saved workspace or submitting #create-project-form updates the
   active workspace/file tree and closes the drawer.
5. Navigating to Projects with zero saved workspaces auto-opens the Workspaces
   drawer so setup controls are immediately visible.
6. Clicking #btn-toggle-file-tree collapses and restores #file-tree-container,
   expanding .code-editor-pane to full card width when collapsed.
7. Below 768px (640px and 320px), .editor-split-body stacks vertically and
   both dark and light themes maintain zero horizontal page scroll from 320px
   to 1440px.
8. Negative controls: closed drawer descendants are inert and cannot receive
   focus; switching away from the Projects tab closes an open drawer.
"""

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _ProjectsDrawerMockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.projects = [
                {"name": "Project-HUGUR", "path": "/workspaces/Project-HUGUR"},
                {"name": "local-agent-cli", "path": "/workspaces/local-agent-cli"},
            ]
            self.active_project = "/workspaces/Project-HUGUR"
            self.files_by_project = {
                "/workspaces/Project-HUGUR": {
                    "desktop/ui/app.js": "console.log('Project-HUGUR');\n",
                    "README.md": "# Project HUGUR\n",
                },
                "/workspaces/local-agent-cli": {
                    "cli.py": "print('local-agent-cli')\n",
                },
            }
            self.files_error_response = None


class _MockProjectsDrawerHandler(SimpleHTTPRequestHandler):
    state: _ProjectsDrawerMockState = None  # type: ignore[assignment]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        st = self.state

        if path.startswith("/api/"):
            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/status":
                return self._send_json(
                    {
                        "success": True,
                        "internet_enabled": False,
                        "factcheck_enabled": False,
                        "active_model": "llama3.2:3b",
                    }
                )
            if path == "/api/system/preflight":
                return self._send_json(
                    {
                        "ready": True,
                        "ollama": {"installed": True, "running": True},
                        "models": {"installed": ["llama3.2:3b"], "count": 1},
                        "cloud": {
                            "internet_enabled": False,
                            "configured_models": [],
                            "has_cloud_chat": False,
                        },
                    }
                )
            if path == "/api/projects":
                with st.lock:
                    return self._send_json(
                        {
                            "success": True,
                            "active_project": st.active_project,
                            "projects": list(st.projects),
                        }
                    )
            if path == "/api/projects/files":
                proj = (qs.get("path") or [""])[0]
                with st.lock:
                    if st.files_error_response is not None:
                        return self._send_json(dict(st.files_error_response))
                    fmap = st.files_by_project.get(proj, {})
                    files = [{"relative_path": k, "name": k} for k in fmap.keys()]
                return self._send_json({"success": True, "files": files})
            if path == "/api/projects/file/content":
                proj = (qs.get("path") or [""])[0]
                rel = (qs.get("file") or [""])[0]
                with st.lock:
                    fmap = st.files_by_project.get(proj, {})
                    if rel not in fmap:
                        return self._send_json(
                            {"success": False, "error": f"File not found: {rel}"},
                            status=404,
                        )
                    content = fmap[rel]
                return self._send_json(
                    {"success": True, "file": rel, "content": content}
                )
            if path == "/api/models":
                return self._send_json({"models": [], "active": "llama3.2:3b"})
            if path == "/api/models/recommended":
                return self._send_json({"models": []})
            if path == "/api/hardware":
                return self._send_json({"tier": "BALANCED", "ram_gb": 16})
            if path == "/api/skills":
                return self._send_json({"skills": []})
            if path == "/api/team/roster":
                return self._send_json({"roster": []})
            if path == "/api/security/status":
                return self._send_json(
                    {"pending": [], "resolved": [], "mcp_servers": []}
                )
            return self._send_json({"success": True})

        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read_json_body()
        st = self.state

        if path == "/api/projects/save":
            name = str(body.get("name") or "").strip()
            folder = str(body.get("path") or "").strip()
            with st.lock:
                if not any(p["path"] == folder for p in st.projects):
                    st.projects.append({"name": name, "path": folder})
                st.files_by_project.setdefault(folder, {"main.py": f"# {name}\n"})
            return self._send_json(
                {"success": True, "project": {"name": name, "path": folder}}
            )

        if path == "/api/projects/set_active":
            folder = str(body.get("path") or "")
            with st.lock:
                st.active_project = folder
            return self._send_json({"success": True, "active_project": folder})

        if path == "/api/projects/delete":
            folder = str(body.get("path") or "")
            with st.lock:
                st.projects = [p for p in st.projects if p["path"] != folder]
                if st.active_project == folder:
                    st.active_project = ""
            return self._send_json({"success": True})

        if path == "/api/utils/select_folder":
            return self._send_json(
                {
                    "success": False,
                    "error_code": "dialog_unavailable",
                    "error": "Native folder picker is unavailable on this host.",
                }
            )

        return self._send_json({"success": True})


@unittest.skipIf(
    not HAS_PLAYWRIGHT and not REQUIRE_BROWSER_TESTS,
    "Playwright not installed (set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail closed)",
)
class TestDesktopProjectsWorkspaceDrawer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 but Playwright is unavailable"
            )
        cls.mock_state = _ProjectsDrawerMockState()
        _MockProjectsDrawerHandler.state = cls.mock_state
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockProjectsDrawerHandler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        chrome_path = "/usr/bin/google-chrome"
        launch_kwargs = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        if Path(chrome_path).exists():
            launch_kwargs["executable_path"] = chrome_path
        cls.browser = cls.pw.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        except Exception:
            pass
        try:
            cls.pw.stop()
        except Exception:
            pass
        try:
            cls.server.shutdown()
            cls.server.server_close()
        except Exception:
            pass
        try:
            cls.server_thread.join(timeout=3.0)
        except Exception:
            pass

    def setUp(self):
        self.mock_state.reset()
        self.context = self.browser.new_context(
            viewport={"width": 1024, "height": 768},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.add_init_script(
            f"""
            window.__PAI_BRIDGE_BASE__ = 'http://127.0.0.1:{self.port}';
            try {{
                localStorage.setItem('hugur_theme', 'dark');
                localStorage.setItem('pai_theme', 'dark');
                localStorage.setItem('pai_sidebar_collapsed', '0');
            }} catch (_) {{}}
            """
        )

    def tearDown(self):
        try:
            self.context.close()
        except Exception:
            pass

    def _open_projects_view(self, expect_file: str | None = "desktop/ui/app.js"):
        self.page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        self.page.wait_for_selector(".nav-item[data-tab='projects']")
        self.page.click(".nav-item[data-tab='projects']")
        self.page.wait_for_selector("#view-projects.active")
        if expect_file:
            self.page.wait_for_selector(
                f"#file-tree-container .file-item[data-rel-path='{expect_file}']"
            )

    def test_01_1024x768_editor_width_no_placeholder_clipping_and_drawer_closed(self):
        self._open_projects_view()

        metrics = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('projects-workspaces-drawer');
                const toggle = document.getElementById('btn-toggle-projects-workspaces-drawer');
                const pane = document.querySelector('#view-projects .code-editor-pane');
                const tree = document.getElementById('file-tree-container');
                const ta = document.getElementById('code-editor-textarea');
                const cs = window.getComputedStyle(ta);
                const canvas = document.createElement('canvas');
                const ctx = canvas.getContext('2d');
                ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
                const placeholderWidth = ctx.measureText(ta.placeholder || '').width;
                const padLeft = parseFloat(cs.paddingLeft) || 0;
                const padRight = parseFloat(cs.paddingRight) || 0;
                const innerTextWidth = ta.clientWidth - padLeft - padRight;
                return {
                    drawerCollapsed: drawer.classList.contains('collapsed'),
                    drawerAriaHidden: drawer.getAttribute('aria-hidden'),
                    drawerInert: drawer.hasAttribute('inert'),
                    toggleAriaExpanded: toggle.getAttribute('aria-expanded'),
                    toggleAriaControls: toggle.getAttribute('aria-controls'),
                    toggleText: toggle.textContent.trim(),
                    editorWidth: pane.getBoundingClientRect().width,
                    treeWidth: tree.getBoundingClientRect().width,
                    placeholderWidth,
                    innerTextWidth,
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                };
            }"""
        )

        self.assertTrue(metrics["drawerCollapsed"])
        self.assertEqual(metrics["drawerAriaHidden"], "true")
        self.assertTrue(metrics["drawerInert"])
        self.assertEqual(metrics["toggleAriaExpanded"], "false")
        self.assertEqual(metrics["toggleAriaControls"], "projects-workspaces-drawer")
        self.assertIn("Project-HUGUR", metrics["toggleText"])
        self.assertGreaterEqual(
            metrics["editorWidth"],
            520,
            f"Expected .code-editor-pane >= 520px at 1024x768, got {metrics['editorWidth']:.1f}px",
        )
        self.assertGreaterEqual(metrics["treeWidth"], 180)
        self.assertLessEqual(metrics["treeWidth"], 235)
        self.assertGreater(
            metrics["innerTextWidth"],
            metrics["placeholderWidth"],
            f"Placeholder clipped: text={metrics['placeholderWidth']:.1f}px > inner={metrics['innerTextWidth']:.1f}px",
        )
        self.assertLessEqual(metrics["scrollWidth"], metrics["innerWidth"])

        if os.environ.get("HUGUR_CAPTURE_PROJECTS_DRAWER_SCREENSHOTS") == "1":
            self.page.screenshot(path="/tmp/code_studio_1024x768_dark.png")

    def test_02_drawer_open_escape_focus_backdrop_close_and_workspace_switch_create(
        self,
    ):
        self._open_projects_view()

        # Negative control: closed drawer is inert and cannot receive focus
        focused_while_closed = self.page.evaluate(
            """() => {
                const inp = document.getElementById('proj-name-input');
                inp.focus();
                return document.activeElement === inp;
            }"""
        )
        self.assertFalse(focused_while_closed)

        # Open drawer via Workspaces button
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")

        open_state = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('projects-workspaces-drawer');
                const backdrop = document.getElementById('projects-workspaces-drawer-backdrop');
                const toggle = document.getElementById('btn-toggle-projects-workspaces-drawer');
                return {
                    ariaHidden: drawer.getAttribute('aria-hidden'),
                    inert: drawer.hasAttribute('inert'),
                    backdropHidden: backdrop.classList.contains('hidden'),
                    toggleExpanded: toggle.getAttribute('aria-expanded'),
                    hasForm: Boolean(drawer.querySelector('#create-project-form')),
                    hasList: Boolean(drawer.querySelector('#projects-list-container')),
                };
            }"""
        )
        self.assertEqual(open_state["ariaHidden"], "false")
        self.assertFalse(open_state["inert"])
        self.assertFalse(open_state["backdropHidden"])
        self.assertEqual(open_state["toggleExpanded"], "true")
        self.assertTrue(open_state["hasForm"])
        self.assertTrue(open_state["hasList"])

        if os.environ.get("HUGUR_CAPTURE_PROJECTS_DRAWER_SCREENSHOTS") == "1":
            self.page.screenshot(path="/tmp/code_studio_1024x768_drawer_open.png")

        # Press Escape -> closes drawer and returns focus to toggle button
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )
        after_esc = self.page.evaluate(
            """() => ({
                activeId: document.activeElement ? document.activeElement.id : '',
                ariaHidden: document.getElementById('projects-workspaces-drawer').getAttribute('aria-hidden'),
                inert: document.getElementById('projects-workspaces-drawer').hasAttribute('inert'),
                backdropHidden: document.getElementById('projects-workspaces-drawer-backdrop').classList.contains('hidden'),
                toggleExpanded: document.getElementById('btn-toggle-projects-workspaces-drawer').getAttribute('aria-expanded'),
            })"""
        )
        self.assertEqual(after_esc["activeId"], "btn-toggle-projects-workspaces-drawer")
        self.assertEqual(after_esc["ariaHidden"], "true")
        self.assertTrue(after_esc["inert"])
        self.assertTrue(after_esc["backdropHidden"])
        self.assertEqual(after_esc["toggleExpanded"], "false")

        # Re-open and close via close button
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")
        self.page.click("#btn-close-projects-workspaces-drawer")
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )

        # Re-open and close via backdrop click
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")
        self.page.click(
            "#projects-workspaces-drawer-backdrop", position={"x": 40, "y": 200}
        )
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )

        # Re-open and switch to local-agent-cli -> updates file tree and closes drawer
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")
        self.page.click(
            "#projects-list-container .btn-activate-proj[data-path='/workspaces/local-agent-cli']"
        )
        self.page.wait_for_selector(
            "#file-tree-container .file-item[data-rel-path='cli.py']"
        )
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )
        self.assertIn(
            "local-agent-cli",
            self.page.locator("#btn-toggle-projects-workspaces-drawer").text_content(),
        )

        # Re-open and create a new workspace -> activates, updates file tree, closes drawer
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")
        self.page.fill("#proj-name-input", "new-demo-app")
        self.page.fill("#proj-path-input", "/workspaces/new-demo-app")
        self.page.click("#create-project-form button[type='submit']")
        self.page.wait_for_selector(
            "#file-tree-container .file-item[data-rel-path='main.py']"
        )
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )

        # Negative control: switching away from Projects closes an open drawer
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")
        self.page.evaluate(
            "() => document.querySelector(\".nav-item[data-tab='chat']\").click()"
        )
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )

    def test_03_auto_opens_drawer_when_no_saved_workspace_exists(self):
        with self.mock_state.lock:
            self.mock_state.projects = []
            self.mock_state.active_project = ""

        self._open_projects_view(expect_file=None)
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")
        self.assertEqual(
            self.page.get_attribute("#projects-workspaces-drawer", "aria-hidden"),
            "false",
        )
        self.assertIn(
            "Workspaces (0)",
            self.page.locator("#btn-toggle-projects-workspaces-drawer").text_content(),
        )
        # Passive empty-workspace auto-open must not inert #view-projects > .projects-layout
        # so background keyboard/file-tree controls remain reachable until explicitly opened as modal.
        auto_open_layout_inert = self.page.evaluate(
            """() => {
                const layout = document.querySelector('#view-projects > .projects-layout');
                return Boolean(layout && (layout.hasAttribute('inert') || layout.inert));
            }"""
        )
        self.assertFalse(auto_open_layout_inert)

    def test_04_files_toggle_collapses_and_restores_file_tree(self):
        self._open_projects_view()

        before = self.page.evaluate(
            """() => ({
                editorWidth: document.querySelector('#view-projects .code-editor-pane').getBoundingClientRect().width,
                cardWidth: document.querySelector('#view-projects .editor-card').getBoundingClientRect().width,
                ariaExpanded: document.getElementById('btn-toggle-file-tree').getAttribute('aria-expanded'),
            })"""
        )
        self.assertEqual(before["ariaExpanded"], "true")

        # Collapse Files pane
        self.page.click("#btn-toggle-file-tree")
        after_collapse = self.page.evaluate(
            """() => ({
                editorWidth: document.querySelector('#view-projects .code-editor-pane').getBoundingClientRect().width,
                cardWidth: document.querySelector('#view-projects .editor-card').getBoundingClientRect().width,
                ariaExpanded: document.getElementById('btn-toggle-file-tree').getAttribute('aria-expanded'),
                treeHidden: document.getElementById('file-tree-container').getAttribute('aria-hidden'),
                treeInert: document.getElementById('file-tree-container').hasAttribute('inert'),
            })"""
        )
        self.assertEqual(after_collapse["ariaExpanded"], "false")
        self.assertEqual(after_collapse["treeHidden"], "true")
        self.assertTrue(after_collapse["treeInert"])
        self.assertGreater(after_collapse["editorWidth"], before["editorWidth"] + 170)
        self.assertAlmostEqual(
            after_collapse["editorWidth"], after_collapse["cardWidth"], delta=6
        )

        if os.environ.get("HUGUR_CAPTURE_PROJECTS_DRAWER_SCREENSHOTS") == "1":
            self.page.screenshot(path="/tmp/code_studio_1024x768_files_collapsed.png")

        # Restore Files pane
        self.page.click("#btn-toggle-file-tree")
        after_restore = self.page.evaluate(
            """() => ({
                editorWidth: document.querySelector('#view-projects .code-editor-pane').getBoundingClientRect().width,
                ariaExpanded: document.getElementById('btn-toggle-file-tree').getAttribute('aria-expanded'),
                treeHidden: document.getElementById('file-tree-container').getAttribute('aria-hidden'),
                treeInert: document.getElementById('file-tree-container').hasAttribute('inert'),
            })"""
        )
        self.assertEqual(after_restore["ariaExpanded"], "true")
        self.assertEqual(after_restore["treeHidden"], "false")
        self.assertFalse(after_restore["treeInert"])
        self.assertAlmostEqual(
            after_restore["editorWidth"], before["editorWidth"], delta=4
        )

    def _settle_viewport(self, width: int, height: int) -> None:
        self.page.set_viewport_size({"width": width, "height": height})
        self.page.wait_for_function(
            "(w) => window.innerWidth === w", arg=width, timeout=5000
        )
        self.page.evaluate(
            """() => {
                void document.body.offsetWidth;
                return Promise.all(
                    document.getAnimations()
                        .filter((a) => a instanceof CSSTransition)
                        .map((a) => a.finished.catch(() => {}))
                ).then(
                    () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))
                );
            }"""
        )
        self.page.wait_for_function(
            """() => {
                const sb = document.querySelector('.sidebar');
                if (!sb || typeof sb.getAnimations !== 'function') return true;
                return sb.getAnimations().every((a) => a.playState !== 'running');
            }""",
            timeout=5000,
        )

    def test_05_responsive_stacking_below_768px_and_zero_horizontal_overflow_both_themes(
        self,
    ):
        self._open_projects_view()

        for theme in ("dark", "light"):
            self.page.evaluate(
                f"document.documentElement.setAttribute('data-theme', '{theme}')"
            )
            for width, height in (
                (1440, 900),
                (1280, 800),
                (1024, 768),
                (640, 800),
                (320, 700),
            ):
                self._settle_viewport(width, height)
                metrics = self.page.evaluate(
                    """() => {
                        const treeRect = document.getElementById('file-tree-container').getBoundingClientRect();
                        const editorRect = document.querySelector('#view-projects .code-editor-pane').getBoundingClientRect();
                        return {
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                            treeBottom: treeRect.bottom,
                            editorTop: editorRect.top,
                            editorBottom: editorRect.bottom,
                            editorWidth: editorRect.width,
                        };
                    }"""
                )
                self.assertLessEqual(
                    metrics["scrollWidth"],
                    metrics["innerWidth"],
                    f"Horizontal overflow at {width}x{height} ({theme}): scrollWidth={metrics['scrollWidth']} > innerWidth={metrics['innerWidth']}",
                )
                if width < 768:
                    self.assertGreaterEqual(
                        metrics["editorTop"],
                        metrics["treeBottom"] - 1,
                        f"Expected vertical stacking at {width}x{height} ({theme}): editorTop={metrics['editorTop']} < treeBottom={metrics['treeBottom']}",
                    )
                if width == 1280 and height == 800:
                    # Allow Linux DejaVu font line-height variance (measured 340px on Ubuntu CI vs <320px on Windows)
                    self.assertLess(metrics["editorTop"], 360)
                    # Ubuntu CI measures ~658px with the expanded sidebar/controls (>50% of 1280px viewport)
                    self.assertGreaterEqual(metrics["editorWidth"], 640)
                    if (
                        theme == "light"
                        and os.environ.get("HUGUR_CAPTURE_PROJECTS_DRAWER_SCREENSHOTS")
                        == "1"
                    ):
                        self.page.screenshot(path="/tmp/code_studio_1280x800_light.png")

    def test_06_drawer_backdrop_leaves_sidebar_clickable_coordinates_right_drawers_and_dialog_fallback(
        self,
    ):
        # Start with zero saved workspaces so the Workspaces drawer auto-opens.
        with self.mock_state.lock:
            self.mock_state.projects = []
            self.mock_state.active_project = ""

        self._open_projects_view(expect_file=None)
        self.page.wait_for_function(
            "() => !document.getElementById('projects-workspaces-drawer').classList.contains('collapsed')"
        )

        # 1. Backdrop must stay scoped to #view-projects and never intercept sidebar clicks (#engine-ready-btn).
        self.page.click("#engine-ready-btn")
        self.assertFalse(
            self.page.locator("#engine-health-popover").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.page.click("#engine-ready-btn")
        self.assertTrue(
            self.page.locator("#engine-health-popover").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # 2. RightDrawerCoordinator mutual exclusion with the Security Drawer.
        self.page.evaluate(
            "() => { if (typeof TrustStateStore !== 'undefined') TrustStateStore.setDrawerOpen(true, { restoreFocus: false }); }"
        )
        self.page.wait_for_function(
            "() => document.getElementById('projects-workspaces-drawer').classList.contains('collapsed')"
        )
        self.assertFalse(
            self.page.locator("#security-verification-drawer").evaluate(
                "el => el.classList.contains('collapsed')"
            )
        )

        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_function(
            "() => !document.getElementById('projects-workspaces-drawer').classList.contains('collapsed')"
        )
        self.assertTrue(
            self.page.locator("#security-verification-drawer").evaluate(
                "el => el.classList.contains('collapsed')"
            )
        )

        # 3. Native folder dialog unavailable fallback opens Workspaces drawer and focuses #proj-path-input.
        self.page.click("#btn-close-projects-workspaces-drawer")
        self.page.wait_for_function(
            "() => document.getElementById('projects-workspaces-drawer').classList.contains('collapsed')"
        )
        self.page.click("#btn-empty-browse-folder")
        self.page.wait_for_function(
            "() => !document.getElementById('projects-workspaces-drawer').classList.contains('collapsed')"
        )
        self.page.wait_for_function(
            "() => document.activeElement && document.activeElement.id === 'proj-path-input'"
        )

    def test_07_viewport_flex_lock_and_pinned_drawer_header_at_1280x800_and_1024x768(
        self,
    ):
        self._open_projects_view()

        for width, height in ((1280, 800), (1024, 768)):
            self._settle_viewport(width, height)

            # 1. #view-projects has zero outer vertical overflow
            view_metrics = self.page.evaluate(
                """() => {
                    const view = document.getElementById('view-projects');
                    const cs = window.getComputedStyle(view);
                    return {
                        scrollHeight: view.scrollHeight,
                        clientHeight: view.clientHeight,
                        overflowY: cs.overflowY,
                        display: cs.display,
                        flexDirection: cs.flexDirection,
                    };
                }"""
            )
            self.assertEqual(view_metrics["display"], "flex")
            self.assertEqual(view_metrics["flexDirection"], "column")
            self.assertEqual(view_metrics["overflowY"], "hidden")
            self.assertLessEqual(
                view_metrics["scrollHeight"],
                view_metrics["clientHeight"],
                f"#view-projects overflowed at {width}x{height}: scrollHeight={view_metrics['scrollHeight']} > clientHeight={view_metrics['clientHeight']}",
            )

            # 2. Open drawer and verify header pinned below telemetry bar, Saved Workspaces on top,
            #    initial focus on close button, and zero drawer-body scroll jump.
            self.page.click("#btn-toggle-projects-workspaces-drawer")
            self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")

            drawer_metrics = self.page.evaluate(
                """() => {
                    const viewRect = document.getElementById('view-projects').getBoundingClientRect();
                    const telemetry = document.getElementById('runtime-telemetry-bar');
                    const telemetryBottom = telemetry ? telemetry.getBoundingClientRect().bottom : 0;
                    const drawer = document.getElementById('projects-workspaces-drawer');
                    const drawerRect = drawer.getBoundingClientRect();
                    const headerRect = drawer.querySelector('.projects-workspaces-drawer-header').getBoundingClientRect();
                    const closeRect = document.getElementById('btn-close-projects-workspaces-drawer').getBoundingClientRect();
                    const body = drawer.querySelector('.projects-workspaces-drawer-body');
                    const bodyRect = body.getBoundingClientRect();
                    const savedCardRect = document.getElementById('projects-saved-workspaces-card').getBoundingClientRect();
                    const newCardRect = document.getElementById('projects-new-workspace-card').getBoundingClientRect();
                    const firstCard = drawer.querySelector('#projects-list-container .project-card');
                    const firstCardRect = firstCard ? firstCard.getBoundingClientRect() : null;
                    return {
                        telemetryBottom,
                        viewTop: viewRect.top,
                        viewBottom: viewRect.bottom,
                        drawerTop: drawerRect.top,
                        drawerBottom: drawerRect.bottom,
                        headerTop: headerRect.top,
                        headerBottom: headerRect.bottom,
                        closeTop: closeRect.top,
                        closeBottom: closeRect.bottom,
                        bodyScrollTop: body.scrollTop,
                        bodyBottom: bodyRect.bottom,
                        savedBottom: savedCardRect.bottom,
                        newTop: newCardRect.top,
                        firstCardBottom: firstCardRect ? firstCardRect.bottom : 0,
                        activeElementId: document.activeElement ? document.activeElement.id : '',
                        innerHeight: window.innerHeight,
                    };
                }"""
            )
            self.assertGreaterEqual(
                drawer_metrics["headerTop"],
                drawer_metrics["telemetryBottom"] - 1,
                f"Drawer header clipped behind telemetry bar at {width}x{height}",
            )
            self.assertGreaterEqual(
                drawer_metrics["closeTop"],
                drawer_metrics["telemetryBottom"] - 1,
            )
            self.assertLessEqual(
                drawer_metrics["closeBottom"], drawer_metrics["innerHeight"]
            )
            self.assertAlmostEqual(
                drawer_metrics["drawerBottom"],
                drawer_metrics["viewBottom"],
                delta=2,
                msg=f"Uncovered bottom strip below drawer at {width}x{height}",
            )
            self.assertLessEqual(
                drawer_metrics["savedBottom"],
                drawer_metrics["newTop"] + 1,
                "Saved Workspaces card must render above New Project Workspace card",
            )
            self.assertLessEqual(
                drawer_metrics["firstCardBottom"],
                drawer_metrics["bodyBottom"],
                "First saved workspace card must be visible without scrolling",
            )
            self.assertEqual(
                drawer_metrics["activeElementId"],
                "btn-close-projects-workspaces-drawer",
            )
            self.assertEqual(drawer_metrics["bodyScrollTop"], 0)

            if os.environ.get("HUGUR_CAPTURE_PROJECTS_DRAWER_SCREENSHOTS") == "1":
                self.page.screenshot(
                    path=f"/tmp/code_studio_{width}x{height}_drawer_open.png"
                )

            self.page.click("#btn-close-projects-workspaces-drawer")
            self.page.wait_for_selector(
                "#projects-workspaces-drawer.collapsed", state="attached"
            )

    def test_08_long_file_paths_truncate_with_ellipsis_and_dirty_dot_preserved(self):
        long_path = "desktop/ui/modules/security/very_deeply_nested_component_trust_drawer_handler.js"
        with self.mock_state.lock:
            self.mock_state.files_by_project["/workspaces/Project-HUGUR"][long_path] = (
                "export const ok = true;\n"
            )

        self.page.set_viewport_size({"width": 1280, "height": 800})
        self._open_projects_view(expect_file=long_path)

        # Open the long-path file and mark it dirty so the dirty indicator dot renders.
        self.page.click(f"#file-tree-container .file-item[data-rel-path='{long_path}']")
        self.page.wait_for_function(
            "() => !document.getElementById('code-editor-textarea').readOnly"
        )
        self.page.fill("#code-editor-textarea", "export const ok = false;\n")
        self.page.wait_for_selector(
            f"#file-tree-container .file-item[data-rel-path='{long_path}'].is-dirty .file-item-dirty-dot"
        )

        trunc = self.page.evaluate(
            """(relPath) => {
                const item = document.querySelector(`#file-tree-container .file-item[data-rel-path='${relPath}']`);
                const label = item.querySelector('.font-mono-target');
                const icon = item.querySelector('svg');
                const dot = item.querySelector('.file-item-dirty-dot');
                const labelCs = window.getComputedStyle(label);
                const itemRect = item.getBoundingClientRect();
                const iconRect = icon.getBoundingClientRect();
                const dotRect = dot.getBoundingClientRect();
                return {
                    title: item.title,
                    textOverflow: labelCs.textOverflow,
                    overflowX: labelCs.overflowX,
                    whiteSpace: labelCs.whiteSpace,
                    minWidth: labelCs.minWidth,
                    labelScrollWidth: label.scrollWidth,
                    labelClientWidth: label.clientWidth,
                    itemLeft: itemRect.left,
                    itemRight: itemRect.right,
                    iconLeft: iconRect.left,
                    iconWidth: iconRect.width,
                    dotRight: dotRect.right,
                    dotWidth: dotRect.width,
                };
            }""",
            long_path,
        )
        self.assertEqual(trunc["title"], long_path)
        self.assertEqual(trunc["textOverflow"], "ellipsis")
        self.assertEqual(trunc["overflowX"], "hidden")
        self.assertEqual(trunc["whiteSpace"], "nowrap")
        self.assertEqual(trunc["minWidth"], "0px")
        self.assertGreater(
            trunc["labelScrollWidth"],
            trunc["labelClientWidth"],
            "Expected long path label to overflow and trigger ellipsis truncation",
        )
        self.assertGreaterEqual(trunc["iconWidth"], 12)
        self.assertGreaterEqual(trunc["iconLeft"], trunc["itemLeft"] - 1)
        self.assertGreaterEqual(trunc["dotWidth"], 5)
        self.assertLessEqual(
            trunc["dotRight"],
            trunc["itemRight"] + 1,
            "Dirty indicator dot was clipped outside .file-item",
        )

    def test_09_file_tree_error_fallback_retry_and_xss_negative_control(self):
        # 1. Missing error string -> fallback plain-language message + working Retry button
        with self.mock_state.lock:
            self.mock_state.files_error_response = {"success": False}

        # Wait for both the deferred startup loadProjects() -> loadProjectFiles()
        # and the tab-switch loadProjects() -> loadProjectFiles() responses to
        # settle before asserting on the rendered error state and Retry button.
        with self.page.expect_response(lambda r: "/api/projects/files" in r.url):
            self.page.goto(
                f"http://127.0.0.1:{self.port}/index.html", wait_until="load"
            )
        self.page.wait_for_selector(".nav-item[data-tab='projects']")
        with self.page.expect_response(lambda r: "/api/projects/files" in r.url):
            self.page.click(".nav-item[data-tab='projects']")
        self.page.wait_for_selector("#view-projects.active")
        self.page.wait_for_selector(
            "#file-tree-container .file-tree-error[role='alert']"
        )

        error_text = (
            self.page.locator("#file-tree-container .file-tree-error .error-text")
            .text_content()
            .strip()
        )
        self.assertTrue(len(error_text) > 10)
        self.assertIn("Could not load project files", error_text)
        retry_btn = self.page.locator(
            "#file-tree-container [data-action='retry-load-files']"
        )
        retry_btn.wait_for(state="visible")
        self.assertTrue(retry_btn.is_visible())

        if os.environ.get("HUGUR_CAPTURE_PROJECTS_DRAWER_SCREENSHOTS") == "1":
            self.page.screenshot(path="/tmp/code_studio_1024x768_file_tree_error.png")

        # 2. Clicking Retry after backend recovers loads the project file tree
        with self.mock_state.lock:
            self.mock_state.files_error_response = None
        retry_btn.click()
        self.page.wait_for_selector(
            "#file-tree-container .file-item[data-rel-path='desktop/ui/app.js']"
        )

        # 3. Negative control: XSS payload in error string is HTML-escaped, never executed
        xss_payload = "<img src=x onerror=window.__xssProbe=1>"
        with self.mock_state.lock:
            self.mock_state.files_error_response = {
                "success": False,
                "error": xss_payload,
            }
        self.page.click("#btn-refresh-files")
        self.page.wait_for_selector(
            "#file-tree-container .file-tree-error[role='alert']"
        )
        xss_check = self.page.evaluate(
            """() => ({
                probe: window.__xssProbe || false,
                imgCount: document.querySelectorAll('#file-tree-container img').length,
                text: document.querySelector('#file-tree-container .file-tree-error .error-text').textContent.trim(),
            })"""
        )
        self.assertFalse(xss_check["probe"])
        self.assertEqual(xss_check["imgCount"], 0)
        self.assertEqual(xss_check["text"], xss_payload)

    def test_10_modal_dialog_semantics_focus_trap_inert_background_and_modal_yield(
        self,
    ):
        self._open_projects_view()

        # 1. Verify dialog semantics and heading association on #projects-workspaces-drawer.
        semantics = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('projects-workspaces-drawer');
                const heading = document.getElementById('projects-workspaces-drawer-title');
                const header = document.querySelector('#view-projects > .panel-header');
                const layout = document.querySelector('#view-projects > .projects-layout');
                return {
                    role: drawer.getAttribute('role'),
                    ariaModal: drawer.getAttribute('aria-modal'),
                    ariaLabelledby: drawer.getAttribute('aria-labelledby'),
                    ariaLabel: drawer.getAttribute('aria-label'),
                    tabindex: drawer.getAttribute('tabindex'),
                    headingText: heading ? heading.textContent.trim() : '',
                    headerInertBefore: header.hasAttribute('inert'),
                    headerAriaHiddenBefore: header.getAttribute('aria-hidden'),
                    layoutInertBefore: layout.hasAttribute('inert'),
                    layoutAriaHiddenBefore: layout.getAttribute('aria-hidden'),
                };
            }"""
        )
        self.assertEqual(semantics["role"], "dialog")
        self.assertEqual(semantics["ariaModal"], "true")
        self.assertEqual(
            semantics["ariaLabelledby"], "projects-workspaces-drawer-title"
        )
        self.assertIsNone(semantics["ariaLabel"])
        self.assertEqual(semantics["tabindex"], "-1")
        self.assertEqual(semantics["headingText"], "Project Workspaces")
        self.assertFalse(semantics["headerInertBefore"])
        self.assertIsNone(semantics["headerAriaHiddenBefore"])
        self.assertFalse(semantics["layoutInertBefore"])
        self.assertIsNone(semantics["layoutAriaHiddenBefore"])

        # Collapse file tree first so we can verify its independent inert state survives drawer open/close.
        self.page.click("#btn-toggle-file-tree")
        self.assertTrue(
            self.page.evaluate(
                "() => document.getElementById('file-tree-container').hasAttribute('inert')"
            )
        )

        # 2. Open drawer -> obscured #view-projects siblings become inert + aria-hidden, sidebar stays interactive.
        self.page.click("#btn-toggle-projects-workspaces-drawer")
        self.page.wait_for_selector("#projects-workspaces-drawer:not(.collapsed)")

        open_inert_state = self.page.evaluate(
            """() => {
                const header = document.querySelector('#view-projects > .panel-header');
                const layout = document.querySelector('#view-projects > .projects-layout');
                const engineBtn = document.getElementById('engine-ready-btn');
                return {
                    headerInert: header.hasAttribute('inert') && Boolean(header.inert),
                    headerAriaHidden: header.getAttribute('aria-hidden'),
                    layoutInert: layout.hasAttribute('inert') && Boolean(layout.inert),
                    layoutAriaHidden: layout.getAttribute('aria-hidden'),
                    sidebarInert: Boolean(engineBtn && engineBtn.closest('[inert]')),
                };
            }"""
        )
        self.assertTrue(open_inert_state["headerInert"])
        self.assertEqual(open_inert_state["headerAriaHidden"], "true")
        self.assertTrue(open_inert_state["layoutInert"])
        self.assertEqual(open_inert_state["layoutAriaHidden"], "true")
        self.assertFalse(open_inert_state["sidebarInert"])

        # Sidebar remains clickable while drawer is open.
        self.page.click("#engine-ready-btn")
        self.assertFalse(
            self.page.locator("#engine-health-popover").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.page.click("#engine-ready-btn")
        self.assertTrue(
            self.page.locator("#engine-health-popover").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # 3. Shift+Tab from first focusable wraps to last focusable inside drawer (never escapes to #code-editor-textarea).
        self.page.focus("#btn-close-projects-workspaces-drawer")
        self.page.keyboard.press("Shift+Tab")
        after_shift_tab = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('projects-workspaces-drawer');
                const active = document.activeElement;
                const focusables = Array.from(drawer.querySelectorAll(
                    'a[href], area[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
                )).filter(el => !el.closest('.hidden, [hidden], [inert]') && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                return {
                    inDrawer: drawer.contains(active),
                    activeId: active ? active.id : '',
                    isLast: focusables.length > 0 && active === focusables[focusables.length - 1],
                };
            }"""
        )
        self.assertTrue(after_shift_tab["inDrawer"])
        self.assertNotEqual(after_shift_tab["activeId"], "code-editor-textarea")
        self.assertTrue(after_shift_tab["isLast"])

        # 4. Tab from last focusable wraps back to #btn-close-projects-workspaces-drawer.
        self.page.keyboard.press("Tab")
        after_wrap_tab = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('projects-workspaces-drawer');
                const active = document.activeElement;
                return {
                    inDrawer: drawer.contains(active),
                    activeId: active ? active.id : '',
                };
            }"""
        )
        self.assertTrue(after_wrap_tab["inDrawer"])
        self.assertEqual(
            after_wrap_tab["activeId"], "btn-close-projects-workspaces-drawer"
        )

        # 5. Live focusable query adapts when saved workspaces are removed.
        self.page.evaluate(
            """() => {
                const list = document.getElementById('projects-list-container');
                if (list) list.innerHTML = '';
                const submitBtn = document.querySelector('#create-project-form button[type="submit"]');
                if (submitBtn) submitBtn.focus();
            }"""
        )
        self.page.keyboard.press("Tab")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "btn-close-projects-workspaces-drawer",
        )

        # 6. Yield Tab and Escape to a higher-priority app-wide modal (#command-palette-modal).
        self.page.evaluate(
            """() => {
                const modal = document.getElementById('command-palette-modal');
                if (modal) modal.classList.remove('hidden');
            }"""
        )
        self.page.wait_for_selector("#command-palette-modal:not(.hidden)")
        self.page.keyboard.press("Tab")
        in_palette_after_tab = self.page.evaluate(
            """() => {
                const modal = document.getElementById('command-palette-modal');
                return Boolean(modal && modal.contains(document.activeElement));
            }"""
        )
        self.assertTrue(in_palette_after_tab)

        # Pressing Escape closes #command-palette-modal first, keeping #projects-workspaces-drawer open.
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector("#command-palette-modal.hidden", state="attached")
        self.assertFalse(
            self.page.locator("#projects-workspaces-drawer").evaluate(
                "el => el.classList.contains('collapsed')"
            )
        )

        # 7. Closing the drawer restores .panel-header and .projects-layout without clearing #file-tree-container's inert state.
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector(
            "#projects-workspaces-drawer.collapsed", state="attached"
        )
        after_close_inert = self.page.evaluate(
            """() => {
                const header = document.querySelector('#view-projects > .panel-header');
                const layout = document.querySelector('#view-projects > .projects-layout');
                const tree = document.getElementById('file-tree-container');
                return {
                    headerInert: header.hasAttribute('inert') || Boolean(header.inert),
                    headerAriaHidden: header.getAttribute('aria-hidden'),
                    layoutInert: layout.hasAttribute('inert') || Boolean(layout.inert),
                    layoutAriaHidden: layout.getAttribute('aria-hidden'),
                    treeStillInert: tree.hasAttribute('inert') && Boolean(tree.inert),
                };
            }"""
        )
        self.assertFalse(after_close_inert["headerInert"])
        self.assertIsNone(after_close_inert["headerAriaHidden"])
        self.assertFalse(after_close_inert["layoutInert"])
        self.assertIsNone(after_close_inert["layoutAriaHidden"])
        self.assertTrue(after_close_inert["treeStillInert"])


if __name__ == "__main__":
    unittest.main()
