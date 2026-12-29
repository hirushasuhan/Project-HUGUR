"""Unit tests for local inference telemetry capture, normalization, and session persistence."""

from __future__ import annotations

import io
import json
import math
import sys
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
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
DESKTOP_DIR = REPO_ROOT / "desktop"
for p in (str(RESEARCH_DIR), str(DESKTOP_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bridge_server  # noqa: E402
import local_sidecars  # noqa: E402


class _FakeStreamResp:
    def __init__(
        self, lines: list[bytes], headers: dict[str, str] | None = None
    ) -> None:
        self._buf = io.BytesIO(b"".join(lines))
        self.headers = headers or {"Content-Type": "text/event-stream"}

    def readline(self) -> bytes:
        return self._buf.readline()

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeStreamResp:
        return self

    def __exit__(self, *args) -> None:
        return None


class TestInferenceTelemetry(unittest.TestCase):
    def test_query_llama_cpp_requests_usage_and_captures_timings_and_ttft(self) -> None:
        mgr = local_sidecars.SidecarRuntimeManager(
            llama_endpoint="http://127.0.0.1:11435"
        )
        captured_payloads: list[dict] = []

        sse_lines = [
            b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"world"}}]}\n\n',
            (
                b'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":42,"total_tokens":162},'
                b'"timings":{"predicted_n":42,"predicted_ms":1000.0,"predicted_per_second":42.0,'
                b'"prompt_n":120,"prompt_ms":180.5}}\n\n'
            ),
            b"data: [DONE]\n\n",
        ]

        class _FakeOpener:
            def open(self, req, timeout=None):
                captured_payloads.append(json.loads(req.data.decode("utf-8")))
                return _FakeStreamResp(
                    sse_lines, headers={"Content-Type": "text/event-stream"}
                )

        metrics: dict = {}
        streamed_tokens: list[str] = []
        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_FakeOpener(),
            ),
        ):
            ok, text = mgr.query_llama_cpp(
                prompt="Say hello",
                model_name="ternary-bonsai-2.5-27b-q2_0",
                on_token=streamed_tokens.append,
                metrics_out=metrics,
            )

        self.assertTrue(ok)
        self.assertEqual(text, "Hello world")
        self.assertEqual(streamed_tokens, ["Hello ", "world"])
        self.assertEqual(len(captured_payloads), 1)
        self.assertEqual(
            captured_payloads[0].get("stream_options"), {"include_usage": True}
        )
        self.assertEqual(metrics.get("engine"), "llama.cpp")
        self.assertEqual(metrics.get("usage", {}).get("completion_tokens"), 42)
        self.assertEqual(metrics.get("timings", {}).get("predicted_per_second"), 42.0)
        self.assertGreaterEqual(metrics.get("ttft_ms", -1), 0.0)
        self.assertGreaterEqual(metrics.get("wall_elapsed_ms", -1), 0.0)

        # Negative control: empty-choices usage-only frame + malformed/non-dict SSE chunks
        sse_edge_lines = [
            b"data: not-valid-json\n\n",
            b"data: [1, 2, 3]\n\n",
            b'data: {"choices":null}\n\n',
            b'data: {"choices":[{"delta":{"content":"Edge"}}]}\n\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":15,"completion_tokens":7}}\n\n',
            b"data: [DONE]\n\n",
        ]

        class _EdgeOpener:
            def open(self, req, timeout=None):
                return _FakeStreamResp(
                    sse_edge_lines, headers={"Content-Type": "text/event-stream"}
                )

        edge_metrics: dict = {}
        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_EdgeOpener(),
            ),
        ):
            ok_e, text_e = mgr.query_llama_cpp(
                prompt="Edge test",
                model_name="gguf-edge",
                metrics_out=edge_metrics,
            )
        self.assertTrue(ok_e)
        self.assertEqual(text_e, "Edge")
        self.assertEqual(edge_metrics.get("usage", {}).get("prompt_tokens"), 15)
        self.assertEqual(edge_metrics.get("usage", {}).get("completion_tokens"), 7)
        self.assertNotIn("timings", edge_metrics)

        # Backwards compatibility: omitting metrics_out still returns (bool, str)
        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_FakeOpener(),
            ),
        ):
            res_tuple = mgr.query_llama_cpp(
                prompt="Say hello", model_name="ternary-bonsai-2.5-27b-q2_0"
            )
        self.assertEqual(res_tuple, (True, "Hello world"))

    def test_execute_local_ollama_query_captures_streaming_and_sync_metrics(
        self,
    ) -> None:
        stream_lines = [
            b'{"response":"KV ","done":false}\n',
            b'{"response":"cache","done":false}\n',
            json.dumps(
                {
                    "response": "",
                    "done": True,
                    "eval_count": 184,
                    "eval_duration": 4_319_248_826,
                    "prompt_eval_count": 512,
                    "prompt_eval_duration": 220_000_000,
                    "load_duration": 120_000_000,
                    "total_duration": 4_659_248_826,
                }
            ).encode("utf-8")
            + b"\n",
        ]

        fake_sc = type("_SC", (), {"list_installed_gguf_models": lambda self: []})()
        metrics_stream: dict = {}
        tokens: list[str] = []

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sc
            ),
            patch.object(
                bridge_server.memory_optimizer,
                "prepare_memory_for_engine",
                return_value=None,
            ),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 8192},
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(
                bridge_server.urllib.request,
                "urlopen",
                return_value=_FakeStreamResp(stream_lines),
            ),
        ):
            ok, out = bridge_server._execute_local_ollama_query(
                "qwen3.5:4b",
                "Explain KV cache",
                on_token=tokens.append,
                metrics_out=metrics_stream,
            )

        self.assertTrue(ok)
        self.assertEqual(out, "KV cache")
        self.assertEqual(tokens, ["KV ", "cache"])
        self.assertEqual(metrics_stream["engine"], "ollama")
        self.assertEqual(metrics_stream["eval_count"], 184)
        self.assertEqual(metrics_stream["prompt_eval_count"], 512)
        self.assertEqual(metrics_stream["load_duration"], 120_000_000)
        self.assertIn("ttft_ms", metrics_stream)

        norm = bridge_server._normalize_inference_telemetry(
            metrics_stream, model="qwen3.5:4b"
        )
        self.assertIsNotNone(norm)
        self.assertAlmostEqual(norm["tokens_per_sec"], 42.6, places=1)
        self.assertEqual(norm["completion_tokens"], 184)
        self.assertEqual(norm["prompt_tokens"], 512)
        self.assertEqual(norm["load_duration_ms"], 120.0)
        self.assertAlmostEqual(norm["total_duration_ms"], 4659.2, places=1)
        self.assertEqual(norm["engine"], "ollama")

        # Non-streaming mode also captures metrics and preserves (bool, str)
        sync_body = json.dumps(
            {
                "response": "Sync answer",
                "done": True,
                "eval_count": 50,
                "eval_duration": 1_000_000_000,
                "prompt_eval_count": 100,
                "prompt_eval_duration": 150_000_000,
                "load_duration": 50_000_000,
                "total_duration": 1_200_000_000,
            }
        ).encode("utf-8")
        metrics_sync: dict = {}
        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sc
            ),
            patch.object(
                bridge_server.memory_optimizer,
                "prepare_memory_for_engine",
                return_value=None,
            ),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 8192},
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(
                bridge_server.urllib.request,
                "urlopen",
                return_value=_FakeStreamResp([sync_body]),
            ),
        ):
            ok_s, out_s = bridge_server._execute_local_ollama_query(
                "qwen3.5:4b",
                "Explain KV cache",
                metrics_out=metrics_sync,
            )

        self.assertTrue(ok_s)
        self.assertEqual(out_s, "Sync answer")
        norm_sync = bridge_server._normalize_inference_telemetry(
            metrics_sync, model="qwen3.5:4b"
        )
        self.assertEqual(norm_sync["tokens_per_sec"], 50.0)
        self.assertEqual(norm_sync["ttft_ms"], 200.0)

    def test_failover_forwards_and_resets_metrics_out(self) -> None:
        calls: list[str] = []

        def _fake_query(model_name, prompt, **kwargs):
            calls.append(model_name)
            m_out = kwargs.get("metrics_out")
            if model_name == "heavy:32b":
                if isinstance(m_out, dict):
                    m_out["engine"] = "llama.cpp"
                    m_out["model"] = "heavy:32b"
                    m_out["eval_count"] = 999
                    m_out["prompt_eval_count"] = 777
                    m_out["load_duration"] = 999_000_000
                return False, "Admission blocked: insufficient memory"
            if isinstance(m_out, dict):
                m_out["engine"] = "ollama"
                m_out["model"] = "llama3.2:3b"
                m_out["eval_count"] = 60
                m_out["eval_duration"] = 1_500_000_000
                m_out["wall_elapsed_ms"] = 1600.0
            return True, "Fallback reply"

        metrics: dict = {}
        with patch.object(
            bridge_server, "_execute_local_ollama_query", side_effect=_fake_query
        ):
            ok, text, used = bridge_server._execute_local_with_failover(
                "heavy:32b",
                ["heavy:32b", "llama3.2:3b"],
                "hi",
                metrics_out=metrics,
            )

        self.assertTrue(ok)
        self.assertEqual(text, "Fallback reply")
        self.assertIn("llama3.2:3b", used)
        self.assertEqual(calls, ["heavy:32b", "llama3.2:3b"])
        self.assertEqual(metrics.get("eval_count"), 60)
        self.assertEqual(metrics.get("engine"), "ollama")
        self.assertEqual(metrics.get("model"), "llama3.2:3b")
        # Stale failed-attempt keys must be cleared before fallback attribution
        self.assertNotIn("prompt_eval_count", metrics)
        self.assertNotIn("load_duration", metrics)
        norm_fb = bridge_server._normalize_inference_telemetry(metrics, model=used)
        self.assertIsNotNone(norm_fb)
        self.assertEqual(norm_fb["engine"], "ollama")
        self.assertEqual(norm_fb["model"], "llama3.2:3b")
        self.assertNotIn("heavy:32b", norm_fb["model"])
        self.assertIsNone(norm_fb["load_duration_ms"])
        self.assertEqual(norm_fb["completion_tokens"], 60)

    def test_normalize_graceful_fallback_without_nan_or_zero_tps(self) -> None:
        # Missing backend timing fields -> falls back to wall-clock elapsed ms
        norm = bridge_server._normalize_inference_telemetry(
            {
                "engine": "ollama",
                "eval_count": 0,
                "eval_duration": 0,
                "wall_elapsed_ms": 845.2,
            },
            model="test-model",
        )
        self.assertIsNotNone(norm)
        self.assertIsNone(norm["tokens_per_sec"])
        self.assertIsNone(norm["completion_tokens"])
        self.assertEqual(norm["total_duration_ms"], 845.2)

        # NaN / +inf / -inf / negative / invalid string inputs are safely ignored
        norm_bad = bridge_server._normalize_inference_telemetry(
            {
                "engine": "llama.cpp",
                "ttft_ms": float("inf"),
                "wall_elapsed_ms": float("-inf"),
                "timings": {
                    "predicted_per_second": float("nan"),
                    "predicted_ms": -50.0,
                    "prompt_ms": "inf",
                    "predicted_n": -3,
                },
                "usage": {"completion_tokens": "bad", "prompt_tokens": -1},
            },
            fallback_elapsed_ms=512.4,
            model="gguf-model",
        )
        self.assertIsNotNone(norm_bad)
        self.assertIsNone(norm_bad["tokens_per_sec"])
        self.assertIsNone(norm_bad["ttft_ms"])
        self.assertIsNone(norm_bad["completion_tokens"])
        self.assertIsNone(norm_bad["prompt_tokens"])
        self.assertEqual(norm_bad["total_duration_ms"], 512.4)
        self.assertFalse(math.isnan(norm_bad["total_duration_ms"]))
        self.assertTrue(math.isfinite(norm_bad["total_duration_ms"]))

        # All non-finite and missing metrics with no valid fallback returns None
        self.assertIsNone(
            bridge_server._normalize_inference_telemetry(
                {
                    "engine": "ollama",
                    "eval_count": 0,
                    "eval_duration": float("nan"),
                    "total_duration": float("inf"),
                    "wall_elapsed_ms": -10.0,
                },
                fallback_elapsed_ms=float("nan"),
                model="bad-model",
            )
        )

    def test_sync_flat_session_from_dag_preserves_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with patch.object(Path, "home", return_value=Path(td)):
                mgr = bridge_server.ChatJobManager()
            try:
                mgr.sessions_dir = Path(td)
                user_rec = {
                    "role": "user",
                    "text": "Explain KV cache",
                    "timestamp": "09:00 PM",
                }
                inf_tel = {
                    "tokens_per_sec": 42.6,
                    "ttft_ms": 340.0,
                    "prompt_tokens": 512,
                    "completion_tokens": 184,
                    "total_duration_ms": 4659.2,
                    "engine": "ollama",
                    "model": "qwen3.5:4b",
                }
                ctx_tel = {
                    "num_ctx": 8192,
                    "tier": "BALANCED",
                    "total_tokens_est": 2410,
                    "utilization_pct": 29.4,
                    "compacted_turns": 1,
                    "sections": {"system_prompt": 640, "conversation_history": 1770},
                    "context_mode": "chat",
                }
                asst_rec = {
                    "role": "assistant",
                    "text": "KV cache quantization reduces VRAM bandwidth.",
                    "model": "qwen3.5:4b",
                    "inference_telemetry": inf_tel,
                    "context_telemetry": ctx_tel,
                    "timestamp": "09:00 PM",
                }

                mgr.save_turn_to_session_disk("sess_telemetry_test", user_rec, asst_rec)
                saved = json.loads(
                    (Path(td) / "sess_telemetry_test.json").read_text(encoding="utf-8")
                )
                asst_msgs = [
                    m for m in saved.get("messages", []) if m.get("role") == "assistant"
                ]
                self.assertEqual(len(asst_msgs), 1)
                self.assertEqual(asst_msgs[0].get("inference_telemetry"), inf_tel)
                self.assertEqual(asst_msgs[0].get("context_telemetry"), ctx_tel)
            finally:
                mgr.executor.shutdown(wait=False)

    def test_session_persistence_negative_controls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with patch.object(Path, "home", return_value=Path(td)):
                mgr = bridge_server.ChatJobManager()
            try:
                mgr.sessions_dir = Path(td)
                # 1. Missing/None telemetry persists cleanly without fabricating metrics
                user_rec = {"role": "user", "text": "Hello", "timestamp": "09:05 PM"}
                asst_rec = {
                    "role": "assistant",
                    "text": "Hi there",
                    "model": "qwen3.5:4b",
                    "inference_telemetry": None,
                    "context_telemetry": None,
                    "timestamp": "09:05 PM",
                }
                mgr.save_turn_to_session_disk("sess_no_telemetry", user_rec, asst_rec)
                saved = json.loads(
                    (Path(td) / "sess_no_telemetry.json").read_text(encoding="utf-8")
                )
                asst_msgs = [
                    m for m in saved.get("messages", []) if m.get("role") == "assistant"
                ]
                self.assertEqual(len(asst_msgs), 1)
                self.assertIsNone(asst_msgs[0].get("inference_telemetry"))
                self.assertIsNone(asst_msgs[0].get("context_telemetry"))

                # 2. Corrupt existing flat session JSON does not crash sync_flat_session_from_dag
                corrupt_path = Path(td) / "sess_corrupt.json"
                corrupt_path.write_text("{not valid json", encoding="utf-8")
                mgr.save_turn_to_session_disk("sess_corrupt", user_rec, asst_rec)
                recovered = json.loads(corrupt_path.read_text(encoding="utf-8"))
                self.assertEqual(recovered.get("id"), "sess_corrupt")
                self.assertEqual(len(recovered.get("messages", [])), 2)
            finally:
                mgr.executor.shutdown(wait=False)

    def test_ui_telemetry_and_context_bar_escape_model_and_section_text(self) -> None:
        import shutil
        import subprocess

        app_js = read_desktop_ui_js()

        # Static checks (always run regardless of Node availability)
        self.assertIn(
            'title="${escapeHtml(telemetryView.tooltip)}">${escapeHtml(telemetryView.text)}',
            app_js,
        )
        self.assertIn("nameEl.textContent = formatContextSectionLabel(key);", app_js)
        self.assertIn("summaryEl.textContent = summaryParts.join(", app_js)
        self.assertIn("metaEl.textContent = metaBits.join(", app_js)

        node_bin = shutil.which("node")
        if not node_bin:
            return

        js_probe = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const markdownCoreSrc = fs.readFileSync(path.join(path.dirname(process.argv[1]), "markdown_core.js"), "utf8");

function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`Missing function ${name}`);
  let depth = 0, i = src.indexOf("{", start);
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`Unclosed function ${name}`);
}

const escapeHtmlSrc = extractFn("escapeHtml");
const fmtTelSrc = extractFn("formatInferenceTelemetry");
const fmtSecSrc = extractFn("formatContextSectionLabel");
const setPopSrc = extractFn("setComposerContextPopoverOpen");
const initEvSrc = extractFn("initComposerContextBarEvents");
const updBarSrc = extractFn("updateComposerContextBar");

function makeEl(id) {
  const attrs = {};
  const classes = new Set();
  return {
    id,
    attrs,
    children: [],
    style: {},
    _text: "",
    _innerHTML: "",
    set textContent(v) { this._text = String(v); },
    get textContent() { return this._text; },
    set innerHTML(v) { this._innerHTML = String(v); this.children = []; },
    get innerHTML() { return this._innerHTML; },
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
      contains: (c) => classes.has(c),
    },
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => attrs[k],
    appendChild: function (child) { this.children.push(child); return child; },
    addEventListener: () => {},
    contains: () => false,
  };
}

const els = {
  "composer-context-bar": makeEl("composer-context-bar"),
  "composer-context-popover": makeEl("composer-context-popover"),
  "btn-composer-context-summary": makeEl("btn-composer-context-summary"),
  "btn-composer-context-breakdown": makeEl("btn-composer-context-breakdown"),
  "composer-context-summary": makeEl("composer-context-summary"),
  "composer-context-fill": makeEl("composer-context-fill"),
  "composer-context-track": makeEl("composer-context-track"),
  "composer-context-popover-meta": makeEl("composer-context-popover-meta"),
  "composer-context-sections": makeEl("composer-context-sections"),
  "composer-context-footer": makeEl("composer-context-footer"),
};

const ctx = vm.createContext({
  window: {},
  composerContextBarEventsBound: false,
  document: {
    getElementById: (id) => els[id] || null,
    createElement: (tag) => makeEl(tag),
    addEventListener: () => {},
  },
});

vm.runInContext(markdownCoreSrc, ctx);
vm.runInContext(
  [escapeHtmlSrc, fmtTelSrc, fmtSecSrc, setPopSrc, initEvSrc, updBarSrc].join("\n"),
  ctx
);

const xssModel = '"><img src=x onerror=alert(1)>';
const xssEngine = "<script>alert(2)</script>";
const telView = ctx.formatInferenceTelemetry({
  tokens_per_sec: 42.5,
  ttft_ms: 250,
  completion_tokens: 100,
  model: xssModel,
  engine: xssEngine,
});
const escapedTooltip = ctx.escapeHtml(telView.tooltip);
if (escapedTooltip.includes("<script>") || escapedTooltip.includes("<img") || escapedTooltip.includes('">')) {
  throw new Error("Unescaped HTML in telemetry tooltip: " + escapedTooltip);
}

// Non-finite telemetry returns null instead of NaN / 0 tok/s
const badView = ctx.formatInferenceTelemetry({
  tokens_per_sec: NaN,
  ttft_ms: Infinity,
  completion_tokens: 0,
  total_duration_ms: -5,
});
if (badView !== null) {
  throw new Error("Expected null for non-finite telemetry, got: " + JSON.stringify(badView));
}

// Context bar sections use textContent, never innerHTML
const xssSection = '<img src=x onerror=alert(3)>';
ctx.updateComposerContextBar({
  num_ctx: 8192,
  total_tokens_est: 6554,
  utilization_pct: 80.0,
  tier: "<b>BALANCED</b>",
  context_mode: "<script>chat</script>",
  compacted_turns: 2,
  sections: { [xssSection]: 1200 },
});
const sectionsEl = els["composer-context-sections"];
if (sectionsEl.children.length !== 1) {
  throw new Error("Expected 1 section row");
}
const row = sectionsEl.children[0];
const nameEl = row.children[0];
if (nameEl._innerHTML !== "") {
  throw new Error("Section name unexpectedly used innerHTML");
}
if (!nameEl.textContent.includes("<img")) {
  throw new Error("Section name textContent did not preserve literal text");
}
console.log("OK");
"""
        proc = subprocess.run(
            [node_bin, "-e", js_probe, str(get_combined_ui_js_path())],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node behavioral telemetry escaping probe failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )
        self.assertEqual(proc.stdout.strip(), "OK")


if __name__ == "__main__":
    unittest.main()
