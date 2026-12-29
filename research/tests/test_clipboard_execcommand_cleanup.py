"""Tests verifying removal of deprecated document.execCommand('copy') fallbacks in desktop/ui/app.js."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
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
APP_JS_PATH = get_combined_ui_js_path()

EXEC_COMMAND_RE = re.compile(r"\bexecCommand\s*\(")
FALLBACK_COPY_RE = re.compile(r"\bfallbackCopy\b")
COPY_SAFE_DEF_RE = re.compile(r"\basync\s+function\s+copyTextToClipboardSafe\s*\(")


def scan_deprecated_clipboard_patterns(source: str) -> dict[str, int]:
    """Count deprecated clipboard fallback patterns in a JavaScript source string."""
    return {
        "execCommand": len(EXEC_COMMAND_RE.findall(source)),
        "fallbackCopy": len(FALLBACK_COPY_RE.findall(source)),
        "copyTextToClipboardSafeDefs": len(COPY_SAFE_DEF_RE.findall(source)),
    }


def _run_node_harness(script: str) -> dict:
    node_bin = shutil.which("node")
    if not node_bin:
        raise unittest.SkipTest("node binary is not available on PATH")
    proc = subprocess.run(
        [node_bin, "-e", script, str(APP_JS_PATH)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node harness failed (exit={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip())


_NODE_EXTRACTOR_PRELUDE = r"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const appPath = process.argv[1] || path.join(process.cwd(), "desktop", "ui", "app.js");
const appSrc = fs.readFileSync(appPath, "utf8");

function extractFunction(src, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const openBrace = src.indexOf("{", m.index + m[0].length);
  if (openBrace < 0) throw new Error(`Opening brace not found for ${name}`);
  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let escaped = false;
  for (let i = openBrace; i < src.length; i++) {
    const ch = src[i];
    if (escaped) {
      escaped = false;
      continue;
    }
    if (inSingle) {
      if (ch === "\\") escaped = true;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (ch === "\\") escaped = true;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (ch === "\\") escaped = true;
      else if (ch === "`") inTemplate = false;
      continue;
    }
    if (ch === "'") inSingle = true;
    else if (ch === '"') inDouble = true;
    else if (ch === "`") inTemplate = true;
    else if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`Closing brace not found for ${name}`);
}

function extractHumanizerCopyHandler(src) {
  const marker = 'document.getElementById("btn-humanizer-copy")?.addEventListener("click", ';
  const idx = src.indexOf(marker);
  if (idx < 0) throw new Error("Humanizer copy handler not found");
  const fnStart = idx + marker.length;
  const openBrace = src.indexOf("{", fnStart);
  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let escaped = false;
  for (let i = openBrace; i < src.length; i++) {
    const ch = src[i];
    if (escaped) {
      escaped = false;
      continue;
    }
    if (inSingle) {
      if (ch === "\\") escaped = true;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (ch === "\\") escaped = true;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (ch === "\\") escaped = true;
      else if (ch === "`") inTemplate = false;
      continue;
    }
    if (ch === "'") inSingle = true;
    else if (ch === '"') inDouble = true;
    else if (ch === "`") inTemplate = true;
    else if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) return src.slice(fnStart, i + 1);
    }
  }
  throw new Error("Closing brace not found for humanizer copy handler");
}
"""


class TestClipboardExecCommandCleanup(unittest.TestCase):
    """Static and behavioral tests for deprecated execCommand('copy') removal."""

    def test_app_js_has_no_execcommand_or_fallback_copy_and_single_helper(self) -> None:
        source = read_desktop_ui_js()
        counts = scan_deprecated_clipboard_patterns(source)
        self.assertEqual(
            counts["execCommand"],
            0,
            "desktop/ui/app.js must not call deprecated document.execCommand()",
        )
        self.assertEqual(
            counts["fallbackCopy"],
            0,
            "desktop/ui/app.js must not retain removed fallbackCopy helper",
        )
        self.assertEqual(
            counts["copyTextToClipboardSafeDefs"],
            1,
            "desktop/ui/app.js must define copyTextToClipboardSafe exactly once",
        )

    def test_negative_control_scanner_detects_reintroduced_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "reintroduced.js"
            fixture.write_text(
                'function fallbackCopy(x) { document.execCommand("copy"); }\n'
                "async function copyTextToClipboardSafe(t) { return false; }\n"
                "async function copyTextToClipboardSafe(t) { return false; }\n",
                encoding="utf-8",
            )
            counts = scan_deprecated_clipboard_patterns(
                fixture.read_text(encoding="utf-8")
            )
            self.assertEqual(counts["execCommand"], 1)
            self.assertEqual(counts["fallbackCopy"], 1)
            self.assertEqual(counts["copyTextToClipboardSafeDefs"], 2)

    def test_humanizer_copy_handler_honest_feedback(self) -> None:
        script = (
            _NODE_EXTRACTOR_PRELUDE
            + r"""
const handlerSrc = extractHumanizerCopyHandler(appSrc);

async function runCase(mode, outputValue) {
  const toasts = [];
  const written = [];
  let selectCalls = 0;
  const outputEl = {
    value: outputValue,
    select() { selectCalls++; },
  };
  let navigatorObj = {};
  if (mode === "ok") {
    navigatorObj = {
      clipboard: {
        writeText: async (text) => { written.push(text); },
      },
    };
  } else if (mode === "reject") {
    navigatorObj = {
      clipboard: {
        writeText: async () => { throw new Error("permission denied"); },
      },
    };
  } else if (mode === "missing") {
    navigatorObj = {};
  }
  const ctx = vm.createContext({
    outputEl,
    navigator: navigatorObj,
    showToast: (msg, type, title) => toasts.push({ msg, type, title: title || null }),
  });
  const handler = vm.runInContext(`(${handlerSrc})`, ctx);
  await handler();
  return { toasts, written, selectCalls };
}

(async () => {
  const out = {
    empty: await runCase("ok", ""),
    ok: await runCase("ok", "Humanized output"),
    missing: await runCase("missing", "Humanized output"),
    reject: await runCase("reject", "Humanized output"),
  };
  console.log(JSON.stringify(out));
})();
"""
        )
        res = _run_node_harness(script)

        self.assertEqual(res["empty"]["written"], [])
        self.assertEqual(res["empty"]["toasts"], [])

        self.assertEqual(res["ok"]["written"], ["Humanized output"])
        self.assertEqual(len(res["ok"]["toasts"]), 1)
        self.assertEqual(res["ok"]["toasts"][0]["type"], "success")

        for fail_mode in ("missing", "reject"):
            self.assertEqual(res[fail_mode]["selectCalls"], 0)
            self.assertEqual(len(res[fail_mode]["toasts"]), 1)
            self.assertEqual(res[fail_mode]["toasts"][0]["type"], "error")

    def test_copy_text_to_clipboard_safe_and_diagnostics_summary(self) -> None:
        script = (
            _NODE_EXTRACTOR_PRELUDE
            + r"""
const safeFnSrc = extractFunction(appSrc, "copyTextToClipboardSafe");
const diagFnSrc = extractFunction(appSrc, "copyDiagnosticsSummary");

async function runCase(mode) {
  const toasts = [];
  const written = [];
  let createElementCalls = 0;
  let navigatorObj = {};
  if (mode === "ok") {
    navigatorObj = {
      clipboard: {
        writeText: async (text) => { written.push(text); },
      },
    };
  } else if (mode === "reject") {
    navigatorObj = {
      clipboard: {
        writeText: async () => { throw new Error("unfocused webview"); },
      },
    };
  } else if (mode === "missing") {
    navigatorObj = {};
  }
  const btn = { disabled: false };
  const ctx = vm.createContext({
    API_BASE: "http://127.0.0.1:8765",
    navigator: navigatorObj,
    document: {
      getElementById: () => btn,
      createElement: () => { createElementCalls++; return {}; },
    },
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ status: "ok" }),
    }),
    buildDiagnosticsPlainTextSummary: () => "DIAG SUMMARY",
    showToast: (msg, type, title) => toasts.push({ msg, type, title: title || null }),
  });
  vm.runInContext(`${safeFnSrc}\n${diagFnSrc}`, ctx);
  const directResult = await ctx.copyTextToClipboardSafe("direct");
  await ctx.copyDiagnosticsSummary();
  return {
    directResult,
    toasts,
    written,
    createElementCalls,
    btnDisabledAfter: btn.disabled,
  };
}

(async () => {
  const out = {
    ok: await runCase("ok"),
    missing: await runCase("missing"),
    reject: await runCase("reject"),
  };
  console.log(JSON.stringify(out));
})();
"""
        )
        res = _run_node_harness(script)

        self.assertTrue(res["ok"]["directResult"])
        self.assertEqual(res["ok"]["written"], ["direct", "DIAG SUMMARY"])
        self.assertEqual(res["ok"]["createElementCalls"], 0)
        self.assertEqual(len(res["ok"]["toasts"]), 1)
        self.assertEqual(res["ok"]["toasts"][0]["type"], "success")
        self.assertFalse(res["ok"]["btnDisabledAfter"])

        for fail_mode in ("missing", "reject"):
            self.assertFalse(res[fail_mode]["directResult"])
            self.assertEqual(res[fail_mode]["createElementCalls"], 0)
            self.assertEqual(len(res[fail_mode]["toasts"]), 1)
            self.assertEqual(res[fail_mode]["toasts"][0]["type"], "warning")
            self.assertFalse(res[fail_mode]["btnDisabledAfter"])

    def test_copy_to_clipboard_honest_feedback_and_empty_guard(self) -> None:
        script = (
            _NODE_EXTRACTOR_PRELUDE
            + r"""
const copyFnSrc = extractFunction(appSrc, "copyToClipboard");

async function runCase(mode, content) {
  const toasts = [];
  const written = [];
  const successBtns = [];
  let navigatorObj = {};
  if (mode === "ok") {
    navigatorObj = {
      clipboard: {
        writeText: async (text) => { written.push(text); },
      },
    };
  } else if (mode === "reject") {
    navigatorObj = {
      clipboard: {
        writeText: async () => { throw new Error("clipboard blocked"); },
      },
    };
  } else if (mode === "missing") {
    navigatorObj = {};
  }
  const ctx = vm.createContext({
    Promise,
    navigator: navigatorObj,
    onCopySuccess: (btn) => successBtns.push(btn),
    showToast: (msg, type, title) => toasts.push({ msg, type, title: title || null }),
  });
  vm.runInContext(copyFnSrc, ctx);
  ctx.copyToClipboard(content, "btn-1");
  await new Promise((resolve) => setTimeout(resolve, 25));
  return { toasts, written, successBtns };
}

(async () => {
  const out = {
    empty: await runCase("ok", ""),
    ok: await runCase("ok", "hello world"),
    missing: await runCase("missing", "hello world"),
    reject: await runCase("reject", "hello world"),
  };
  console.log(JSON.stringify(out));
})();
"""
        )
        res = _run_node_harness(script)

        self.assertEqual(res["empty"]["written"], [])
        self.assertEqual(res["empty"]["successBtns"], [])
        self.assertEqual(res["empty"]["toasts"], [])

        self.assertEqual(res["ok"]["written"], ["hello world"])
        self.assertEqual(res["ok"]["successBtns"], ["btn-1"])
        self.assertEqual(res["ok"]["toasts"], [])

        for fail_mode in ("missing", "reject"):
            self.assertEqual(res[fail_mode]["successBtns"], [])
            self.assertEqual(
                res[fail_mode]["toasts"],
                [
                    {
                        "msg": "Could not copy to clipboard",
                        "type": "error",
                        "title": None,
                    }
                ],
            )


if __name__ == "__main__":
    unittest.main()
