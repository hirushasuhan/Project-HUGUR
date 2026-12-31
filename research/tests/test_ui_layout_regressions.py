"""Browser layout regression tests for Chat Header and Model Manager UI fixes.

Covers:
1. Chat Options button stays visible and inside .chat-header-bar when Internet chip is enabled.
2. Model Manager Discover cards do not shrink/overlap vertically, and Check for Updates stays inside .hub-facet-bar.
3. Model Manager Local Libraries Indexed GGUF cards keep select/Load Settings/Use in Chat inside card bounds with no overlap and spacing above Installed Ollama & Managed Models.
"""

from __future__ import annotations

import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"

from tools.playwright_test_helper import (  # noqa: E402
    PLAYWRIGHT_UNAVAILABLE_SKIP_REASON,
    require_sync_playwright,
)


class _QuietUIHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_GET(self):
        if self.path.startswith("/api/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"success":true}')
            return
        return super().do_GET()


class TestUILayoutRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sync_playwright = require_sync_playwright(
            skip_reason=PLAYWRIGHT_UNAVAILABLE_SKIP_REASON
        )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietUIHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _open_page(self, width: int, height: int):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        page.goto(
            f"http://127.0.0.1:{self.port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_selector("#btn-chat-options", timeout=10000)
        page.wait_for_function(
            "(w) => window.innerWidth === w", arg=width, timeout=5000
        )
        page.evaluate(
            "() => Promise.allSettled("
            "document.getAnimations().filter((a) => a instanceof CSSTransition).map((a) => a.finished)"
            ").then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"
        )
        return page

    def test_chat_options_stays_visible_with_internet_chip(self) -> None:
        page = self._open_page(1280, 768)
        try:
            page.evaluate(
                """() => {
                    const chips = document.querySelector('#chat-active-mode-chips');
                    if (chips) {
                        const c = document.createElement('span');
                        c.className = 'chat-mode-chip';
                        c.innerHTML = '<span>Internet</span><button type="button" class="chat-mode-chip-remove">×</button>';
                        chips.appendChild(c);
                    }
                }"""
            )
            for vw in (1024, 1280, 1366, 1440):
                page.set_viewport_size({"width": vw, "height": 768})
                page.wait_for_function(
                    "(w) => window.innerWidth === w", arg=vw, timeout=5000
                )
                page.evaluate(
                    "() => Promise.allSettled("
                    "document.getAnimations().filter((a) => a instanceof CSSTransition).map((a) => a.finished)"
                    ").then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"
                )
                metrics = page.evaluate(
                    """() => {
                        const bar = document.querySelector('.chat-header-bar');
                        const opt = document.querySelector('#btn-chat-options');
                        const chip = document.querySelector('.chat-mode-chip');
                        const br = bar.getBoundingClientRect();
                        const or = opt.getBoundingClientRect();
                        const cr = chip.getBoundingClientRect();
                        return {
                            barW: Math.round(br.width),
                            barSW: bar.scrollWidth,
                            optInBar: or.left >= br.left - 1 && or.right <= br.right + 1 && or.width > 0,
                            chipInBar: cr.left >= br.left - 1 && cr.right <= br.right + 1,
                        };
                    }"""
                )
                self.assertTrue(metrics["optInBar"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["chipInBar"], f"vw={vw}: {metrics}")
                self.assertLessEqual(
                    metrics["barSW"], metrics["barW"] + 1, f"vw={vw}: {metrics}"
                )
        finally:
            page.close()

    def test_model_hub_discover_and_local_cards_do_not_overlap_or_clip(self) -> None:
        page = self._open_page(1280, 768)
        try:
            page.evaluate(
                """() => {
                    document.querySelectorAll('.view-section').forEach(v => v.classList.remove('active'));
                    document.querySelector('#view-models')?.classList.add('active');
                    const list = document.querySelector('#hub-model-list');
                    list.innerHTML = '';
                    for (let i = 0; i < 15; i++) {
                        const c = document.createElement('button');
                        c.type = 'button';
                        c.className = 'hub-model-card' + (i === 0 ? ' selected' : '');
                        c.innerHTML = '<span class="hub-model-card-top"><span class="hub-model-card-body"><span class="hub-model-title">model-' + i + ':7b</span><span class="hub-model-meta"><span class="hub-pill">Ollama</span><span class="hub-pill mono">4.0 GB</span><span class="text-muted font-mono">1.2M pulls</span></span></span><span class="hub-fit-badge">FULL GPU</span></span>';
                        list.appendChild(c);
                    }
                    const grid = document.querySelector('#hub-indexed-gguf-list');
                    grid.innerHTML = '';
                    for (let i = 0; i < 3; i++) {
                        const c = document.createElement('div');
                        c.className = 'hub-local-card';
                        c.innerHTML = '<div class="hub-model-card-top"><div style="min-width:0;"><h4 class="hub-model-title">llama-3.2-3b-q4_k_m</h4></div></div><div class="hub-local-card-actions"><select class="hub-select hub-local-runtime-sel"><option>llama.cpp</option><option>Ollama</option></select><button type="button" class="btn btn-secondary btn-xs btn-load-settings-model">Load Settings</button><button type="button" class="btn btn-primary btn-xs btn-use-indexed-model">Use in Chat</button></div>';
                        grid.appendChild(c);
                    }
                }"""
            )
            for vw in (1024, 1180, 1280, 1340, 1380, 1440):
                page.set_viewport_size({"width": vw, "height": 768})
                page.wait_for_function(
                    "(w) => window.innerWidth === w", arg=vw, timeout=5000
                )
                page.evaluate(
                    "() => Promise.allSettled("
                    "document.getAnimations().filter((a) => a instanceof CSSTransition).map((a) => a.finished)"
                    ").then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"
                )
                metrics = page.evaluate(
                    """() => {
                        document.querySelector('#hub-panel-discover')?.classList.add('active');
                        document.querySelector('#hub-panel-local')?.classList.remove('active');
                        const fb = document.querySelector('.hub-facet-bar');
                        const upd = document.querySelector('#btn-hub-check-updates');
                        const fbr = fb.getBoundingClientRect();
                        const ur = upd.getBoundingClientRect();
                        const cards = Array.from(document.querySelectorAll('.hub-model-card')).slice(0, 5).map(c => {
                            const r = c.getBoundingClientRect();
                            return {top: r.top, bottom: r.bottom, h: r.height, sh: c.scrollHeight};
                        });
                        const cardsNoOverlap = cards.every((c, i) => i === 0 || c.top >= cards[i - 1].bottom - 0.5);
                        const cardsNotShrunk = cards.every(c => c.h >= c.sh - 1);

                        document.querySelector('#hub-panel-discover')?.classList.remove('active');
                        document.querySelector('#hub-panel-local')?.classList.add('active');
                        const lc = document.querySelector('.hub-local-card');
                        const lcr = lc.getBoundingClientRect();
                        const acts = Array.from(lc.querySelector('.hub-local-card-actions').children).map(el => {
                            const r = el.getBoundingClientRect();
                            return {l: r.left, r: r.right, t: r.top, b: r.bottom};
                        });
                        const actsInCard = acts.every(a => a.l >= lcr.left - 0.5 && a.r <= lcr.right + 0.5);
                        let actsNoOverlap = true;
                        for (let i = 0; i < acts.length; i++) {
                            for (let j = i + 1; j < acts.length; j++) {
                                const xOv = acts[i].l < acts[j].r - 0.5 && acts[j].l < acts[i].r - 0.5;
                                const yOv = acts[i].t < acts[j].b - 0.5 && acts[j].t < acts[i].b - 0.5;
                                if (xOv && yOv) actsNoOverlap = false;
                            }
                        }
                        const secs = document.querySelectorAll('#hub-panel-local .hub-local-section');
                        const secGap = secs.length >= 2
                            ? secs[1].getBoundingClientRect().top - secs[0].getBoundingClientRect().bottom
                            : 0;
                        return {
                            updInFacet: ur.left >= fbr.left - 0.5 && ur.right <= fbr.right + 0.5,
                            cardsNoOverlap,
                            cardsNotShrunk,
                            actsInCard,
                            actsNoOverlap,
                            secGap,
                        };
                    }"""
                )
                self.assertTrue(metrics["updInFacet"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["cardsNoOverlap"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["cardsNotShrunk"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["actsInCard"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["actsNoOverlap"], f"vw={vw}: {metrics}")
                self.assertGreaterEqual(metrics["secGap"], 16, f"vw={vw}: {metrics}")
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
