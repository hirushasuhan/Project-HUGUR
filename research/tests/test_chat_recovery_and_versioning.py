"""Regression tests for in-place versioned regeneration & bounded stream recovery.

Verifies desktop/ui/app.js and desktop/ui/style.css contracts:
1. Bounded fallback polling in pollChatJobUntilComplete (no unbounded setInterval,
   HTTP 404 stop, 5-failure retry cap, 180s idle timeout, cleanup on error).
2. In-place versioned regeneration (no chatInput.value / synthetic form submit,
   versions + activeVersionIndex support, < N / M > switcher).
3. Structured error records (status: "error", errorText) with Retry/Dismiss UI
   and exclusion of structured & legacy Error:/Server connection error: records
   from chatHistory and effectiveHistory.
4. Runtime helper verification via Node.js when available.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
APP_JS = get_combined_ui_js_path()
STYLE_CSS = REPO_ROOT / "desktop" / "ui" / "style.css"
STYLES_DIR = REPO_ROOT / "desktop" / "ui" / "styles"


def _extract_js_function(source: str, func_name: str) -> str:
    """Extract a top-level JS function block by brace counting."""
    match = re.search(rf"(?:async\s+)?function\s+{re.escape(func_name)}\s*\(", source)
    if not match:
        raise AssertionError(f"Function {func_name!r} not found in app.js")
    start = match.start()
    # Advance past the parameter list (...) before locating the function body '{'
    paren_depth = 1
    pos = match.end()
    while pos < len(source) and paren_depth > 0:
        ch = source[pos]
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
        pos += 1
    brace_start = source.index("{", pos)
    depth = 0
    in_str = None
    escaped = False
    for i in range(brace_start, len(source)):
        ch = source[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : i + 1]
    raise AssertionError(f"Unbalanced braces in function {func_name!r}")


class TestChatRecoveryAndVersioning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_src = read_desktop_ui_js()
        css_parts = [STYLE_CSS.read_text(encoding="utf-8")]
        if STYLES_DIR.is_dir():
            css_parts.extend(
                p.read_text(encoding="utf-8") for p in sorted(STYLES_DIR.rglob("*.css"))
            )
        cls.css_src = "\n".join(css_parts)

    def test_poll_chat_job_is_bounded_without_set_interval(self):
        fn_src = _extract_js_function(self.app_src, "pollChatJobUntilComplete")
        self.assertNotIn(
            "setInterval(",
            fn_src,
            "pollChatJobUntilComplete must not use unbounded setInterval",
        )
        self.assertIn(
            "res.status === 404", fn_src, "Polling must stop immediately on HTTP 404"
        )
        self.assertIn(
            "180000", fn_src, "Polling must enforce 180s idle timeout default"
        )
        self.assertIn("consecutiveFailures >= maxConsecutiveFailures", fn_src)
        self.assertIn("finalizeFailedChatJob(", fn_src)

    def test_regenerate_prompt_targets_message_in_place(self):
        fn_src = _extract_js_function(self.app_src, "regeneratePrompt")
        self.assertNotIn(
            "chatInput.value",
            fn_src,
            "regeneratePrompt must not overwrite chatInput.value",
        )
        self.assertNotIn(
            'dispatchEvent(new Event("submit"))',
            fn_src,
            "regeneratePrompt must not dispatch synthetic submit",
        )
        self.assertIn("isRegenerate: true", fn_src)
        self.assertIn("buildCleanHistoryFromMessages", fn_src)
        self.assertIn("resetAssistantBubbleToLoading", fn_src)

    def test_error_paths_persist_structured_records_not_plain_error_text(self):
        for fn_name in (
            "applyChatJobLifecycleEvent",
            "dispatchChatRequest",
            "streamChatJobUntilComplete",
            "pollChatJobUntilComplete",
            "finalizeFailedChatJob",
        ):
            fn_src = _extract_js_function(self.app_src, fn_name)
            self.assertNotIn(
                "text: `Error:", fn_src, f"{fn_name} must not persist plain Error: text"
            )
            self.assertNotIn(
                "text: `Server connection error:",
                fn_src,
                f"{fn_name} must not persist plain Server connection error: text",
            )

        err_fn = _extract_js_function(self.app_src, "createErrorAssistantRecord")
        self.assertIn('status: "error"', err_fn)
        self.assertIn("errorText:", err_fn)

    def test_error_card_and_version_switcher_controls_and_styles(self):
        err_ui = _extract_js_function(self.app_src, "updateAssistantError")
        self.assertIn("msg-error-card", err_ui)
        self.assertIn("btn-error-retry", err_ui)
        self.assertIn("btn-error-dismiss", err_ui)
        self.assertIn("escapeHtml(friendly)", err_ui)

        ver_ui = _extract_js_function(self.app_src, "renderVersionSwitcherHtml")
        self.assertIn("msg-version-switcher", ver_ui)
        self.assertIn("btn-version-prev", ver_ui)
        self.assertIn("btn-version-next", ver_ui)
        self.assertIn("version-counter", ver_ui)

        for selector in (
            ".msg-version-switcher",
            ".btn-version-nav",
            ".message.assistant.msg-error-card",
            ".btn-error-retry",
            ".btn-error-dismiss",
        ):
            self.assertIn(
                selector,
                self.css_src,
                f"Missing CSS selector {selector} in desktop/ui/style.css",
            )

    def test_js_helpers_runtime_behavior_with_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node runtime not available in PATH")

        # Syntax check full app.js
        chk = subprocess.run(
            [node_bin, "--check", str(APP_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

        # Run unit assertions on extracted pure helpers
        helper_names = [
            "generateChatMessageId",
            "ensureMessageId",
            "isErrorAssistantRecord",
            "buildAssistantVersionSnapshot",
            "syncRecordTopLevelFromVersion",
            "normalizeAssistantVersions",
            "getActiveAssistantVersion",
            "buildCleanHistoryFromMessages",
            "createErrorAssistantRecord",
        ]
        helpers_code = "\n\n".join(
            _extract_js_function(self.app_src, name) for name in helper_names
        )
        driver = (
            helpers_code
            + """
const assert = require("assert");

// 1. Structured and legacy error detection
assert.strictEqual(isErrorAssistantRecord(createErrorAssistantRecord("boom", "hi")), true);
assert.strictEqual(isErrorAssistantRecord({ role: "assistant", text: "Error: legacy fail" }), true);
assert.strictEqual(isErrorAssistantRecord({ role: "assistant", text: "Server connection error: refused" }), true);
assert.strictEqual(isErrorAssistantRecord({ role: "assistant", text: "Normal answer" }), false);
assert.strictEqual(isErrorAssistantRecord({ role: "user", text: "Error: user asked about an error" }), false);

// 2. Version normalization and active version selection (backward-compatible with flat records)
const flatRec = { role: "assistant", text: "flat v1" };
normalizeAssistantVersions(flatRec);
assert.strictEqual(getActiveAssistantVersion(flatRec).text, "flat v1");

const verRec = {
  role: "assistant",
  text: "stale",
  versions: [
    { text: "v1 text", thinking: "t1", grounding: [{ title: "g1", url: "https://a.test" }] },
    { text: "v2 text", thinking: "t2", grounding: [{ title: "g2", url: "https://b.test" }] },
  ],
  activeVersionIndex: 0,
};
normalizeAssistantVersions(verRec);
assert.strictEqual(verRec.text, "v1 text");
assert.strictEqual(verRec.thinking, "t1");
assert.strictEqual(getActiveAssistantVersion(verRec).text, "v1 text");

// 3. History filtering excludes structured errors, legacy errors, and inactive versions
const msgs = [
  { role: "user", text: "Q1" },
  verRec,
  { role: "user", text: "Q2" },
  createErrorAssistantRecord("timed out", "Q2"),
  { role: "assistant", text: "Error: old error" },
  { role: "assistant", text: "Server connection error: old conn" },
  { role: "user", text: "Q3" },
  { role: "assistant", text: "A3" },
];
const histAll = buildCleanHistoryFromMessages(msgs);
assert.deepStrictEqual(histAll, [
  { role: "user", content: "Q1" },
  { role: "assistant", content: "v1 text" },
  { role: "user", content: "Q2" },
  { role: "user", content: "Q3" },
  { role: "assistant", content: "A3" },
]);

// Strictly before Turn 2 (cutoff = 2)
const histBeforeQ2 = buildCleanHistoryFromMessages(msgs, 2);
assert.deepStrictEqual(histBeforeQ2, [
  { role: "user", content: "Q1" },
  { role: "assistant", content: "v1 text" },
]);

console.log(JSON.stringify({ ok: true }));
"""
        )
        proc = subprocess.run(
            [node_bin, "-e", driver], capture_output=True, text=True, check=False
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node helper test failed:\n{proc.stderr}\n{proc.stdout}",
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data.get("ok"))


if __name__ == "__main__":
    unittest.main()
