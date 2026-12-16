"""SEP-1865 MCP Apps Host, CSP Guard & Built-in Interactive Workstation Panes (Phase 4 / Plan 02 & 04).

Implements:
  - Strict SEP-1865 `ui://` resource contract (`text/html;profile=mcp-app`, 10 MiB hard cap).
  - Fail-closed `_meta.ui.csp` builder rejecting unapproved `frameDomains` and external `connectDomains` (`T50`).
  - App-only (`visibility: ["app"]`) tool dispatch with HITL confirmation enforcement on mutating actions.
  - Three built-in Studio `aux_pane` resources:
      1. `ui://hugur/thinking-graph-explorer` (Graphify + ThoughtGraph dual explorer)
      2. `ui://hugur/desktop-autonomy-live` (Closed-loop PC control & Zoom/Delta telemetry)
      3. `ui://hugur/skill-eval-viewer` (Blind A/B expectation grader review pane)
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

if __package__ == "research":
    from research import ingest
else:
    import ingest


MCP_APP_MIME = "text/html;profile=mcp-app"
MAX_RESOURCE_BYTES = 10 * 1024 * 1024
_UI_URI_RE = re.compile(
    r"^ui://[a-z0-9][a-z0-9\-_]*/[a-z0-9][a-z0-9\-_/.]*$", re.IGNORECASE
)
_ALLOWED_CSP_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_FORBIDDEN_CSP_DOMAIN_CHARS = frozenset({";", ",", "'", '"', "\\", "*", "@", "?", "#"})
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
DEFAULT_CSP_HEADER = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'none'; "
    "frame-src 'none';"
)


@dataclass
class McpAppCspConfig:
    connect_domains: List[str] = field(default_factory=list)
    resource_domains: List[str] = field(default_factory=list)
    frame_domains: List[str] = field(default_factory=list)

    def to_meta(self) -> Dict[str, List[str]]:
        return {
            "connectDomains": list(self.connect_domains),
            "resourceDomains": list(self.resource_domains),
            "frameDomains": list(self.frame_domains),
        }


@dataclass
class McpUiResource:
    uri: str
    title: str
    entrypoint: str  # "aux_pane" | "inline"
    html_content: str
    mime_type: str = MCP_APP_MIME
    csp: McpAppCspConfig = field(default_factory=McpAppCspConfig)

    def to_descriptor(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "title": self.title,
            "entrypoint": self.entrypoint,
            "mimeType": self.mime_type,
            "bytes": len(self.html_content.encode("utf-8")),
            "_meta": {"ui": {"csp": self.csp.to_meta()}},
        }


_FORBIDDEN_CSP_ORIGIN_CHARS = frozenset({";", ",", '"', "'", "*"})
_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _has_ascii_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _normalize_loopback_origin(dom: Any) -> str:
    """Validates and canonicalizes a single MCP App CSP loopback origin (`T50`)."""
    if not isinstance(dom, str) or not dom:
        raise ValueError(f"Blocked empty or invalid CSP domain {dom!r} (T50).")
    if _has_ascii_control_chars(dom) or any(ch.isspace() for ch in dom):
        raise ValueError(
            f"Blocked CSP domain {dom!r} containing whitespace or control characters (T50)."
        )
    if any(ch in _FORBIDDEN_CSP_ORIGIN_CHARS for ch in dom):
        raise ValueError(
            f"Blocked CSP domain {dom!r} containing forbidden CSP delimiter or wildcard (T50)."
        )

    candidate = dom if "://" in dom else f"https://{dom}"
    parsed = urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Blocked non-HTTP(S) CSP domain {dom!r} (T50).")

    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"Blocked external CSP domain '{dom}' outside local loopback allowlist (T50)."
        )

    if parsed.path or parsed.params or parsed.query or parsed.fragment:
        raise ValueError(
            f"Blocked CSP domain {dom!r} containing path, params, query, or fragment (T50)."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Blocked CSP domain {dom!r} containing userinfo (T50).")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(
            f"Blocked CSP domain {dom!r} with invalid port (T50)."
        ) from exc

    if port is not None and not (1 <= port <= 65535):
        raise ValueError(
            f"Blocked CSP domain {dom!r} with out-of-range port {port} (T50)."
        )

    expected_netloc = f"{host}:{port}" if port is not None else host
    if parsed.netloc.lower() != expected_netloc:
        raise ValueError(f"Blocked malformed CSP domain netloc {dom!r} (T50).")

    canonical = f"{scheme}://{expected_netloc}"
    if candidate.lower() != canonical:
        raise ValueError(f"Blocked non-canonical CSP domain {dom!r} (T50).")
    return canonical


def normalize_loopback_csp_origin(domain: Any) -> str:
    """Validates and normalizes a CSP domain entry to a canonical loopback origin (T50).

    Accepts only http/https/ws/wss schemes (or bare host[:port], normalized to https)
    for 127.0.0.1 or localhost with optional numeric ports 1..65535 (no leading zeroes).
    Rejects whitespace, control characters, directive/token delimiters, userinfo, paths,
    query strings, or fragments.
    """
    if not isinstance(domain, str) or not domain:
        raise ValueError(f"Invalid empty or non-string CSP domain '{domain!r}'.")
    if any(ch.isspace() for ch in domain) or _CONTROL_CHAR_RE.search(domain):
        raise ValueError(
            f"Blocked CSP domain '{domain!r}': whitespace and control characters are not allowed (T50)."
        )
    if any(ch in _FORBIDDEN_CSP_DOMAIN_CHARS for ch in domain):
        raise ValueError(
            f"Blocked CSP domain '{domain!r}': forbidden delimiter or wildcard character (T50)."
        )

    candidate = domain if "://" in domain else f"https://{domain}"
    parsed = urlparse(candidate)

    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_CSP_SCHEMES:
        raise ValueError(
            f"Blocked CSP domain '{domain}': unsupported scheme '{parsed.scheme}' (T50)."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            f"Blocked CSP domain '{domain}': userinfo credentials are not allowed (T50)."
        )
    if (
        parsed.path != ""
        or parsed.params != ""
        or parsed.query != ""
        or parsed.fragment != ""
    ):
        raise ValueError(
            f"Blocked CSP domain '{domain}': paths, query strings, and fragments are not allowed (T50)."
        )

    netloc = parsed.netloc
    if not netloc or "/" in netloc:
        raise ValueError(
            f"Blocked CSP domain '{domain}': invalid host/port authority (T50)."
        )

    if ":" in netloc:
        parts = netloc.split(":")
        if len(parts) != 2:
            raise ValueError(
                f"Blocked CSP domain '{domain}': malformed host:port (T50)."
            )
        raw_host, port_str = parts
        if (
            not port_str
            or not port_str.isascii()
            or not port_str.isdigit()
            or port_str.startswith("0")
        ):
            raise ValueError(
                f"Blocked CSP domain '{domain}': invalid port '{port_str}' (T50)."
            )
        port_num = int(port_str)
        if port_num < 1 or port_num > 65535:
            raise ValueError(
                f"Blocked CSP domain '{domain}': port {port_num} out of range 1..65535 (T50)."
            )
    else:
        raw_host = netloc
        port_num = None

    host = raw_host.lower()
    if host not in _ALLOWED_LOOPBACK_HOSTS or (parsed.hostname or "").lower() != host:
        raise ValueError(
            f"Blocked external CSP domain '{domain}' outside local loopback allowlist (T50)."
        )

    if port_num is not None:
        return f"{scheme}://{host}:{port_num}"
    return f"{scheme}://{host}"


def validate_ui_resource(res: McpUiResource) -> Tuple[bool, str]:
    """Validates URI, MIME, 10 MiB size cap, and strict CSP invariants (`T50`)."""
    if not _UI_URI_RE.match(res.uri or ""):
        return (
            False,
            f"Invalid MCP App URI '{res.uri}' (must match ui://<namespace>/<path>).",
        )
    if res.mime_type != MCP_APP_MIME:
        return (
            False,
            f"Invalid MCP App mimeType '{res.mime_type}' (expected '{MCP_APP_MIME}').",
        )
    raw_bytes = len((res.html_content or "").encode("utf-8"))
    if raw_bytes == 0 or raw_bytes > MAX_RESOURCE_BYTES:
        return (
            False,
            f"MCP App HTML size ({raw_bytes} bytes) violates (0, {MAX_RESOURCE_BYTES}] cap.",
        )
    if res.csp.frame_domains:
        return (
            False,
            "Blocked CSP configuration: external frameDomains are not allowed in sandboxed MCP Apps.",
        )
    for dom in list(res.csp.connect_domains) + list(res.csp.resource_domains):
        try:
            normalize_loopback_csp_origin(dom)
        except ValueError as exc:
            return False, str(exc)
    return True, ""


def build_csp_header(csp: McpAppCspConfig) -> str:
    if csp.frame_domains:
        raise ValueError(
            "Blocked CSP configuration: external frameDomains are not allowed in sandboxed MCP Apps."
        )
    norm_connect = [normalize_loopback_csp_origin(dom) for dom in csp.connect_domains]
    norm_resource = [normalize_loopback_csp_origin(dom) for dom in csp.resource_domains]
    conn = " ".join(["'none'"] if not norm_connect else norm_connect)
    res_d = " ".join(["'self' data:"] + norm_resource)
    return (
        "default-src 'none'; "
        "script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; "
        f"img-src {res_d}; "
        f"connect-src {conn}; "
        "frame-src 'none';"
    )


def _is_csp_http_equiv(attrs: Sequence[Tuple[str, Optional[str]]]) -> bool:
    for attr_name, attr_val in attrs:
        if (attr_name or "").strip().lower() != "http-equiv":
            continue
        decoded = html.unescape(attr_val or "").strip().lower()
        if (
            decoded
            in ("content-security-policy", "content-security-policy-report-only")
            or "content-security-policy" in decoded
        ):
            return True
    return False


class _CspHtmlScanner(HTMLParser):
    """Stdlib HTMLParser pass locating real document insertion anchors and CSP meta spans.

    Treats script, style, title, textarea, and legacy raw-text elements as CDATA so fake
    <head>/<html>/<meta> tags inside comments, raw-text blocks, or attribute values are ignored.
    """

    CDATA_CONTENT_ELEMENTS = (
        "script",
        "style",
        "title",
        "textarea",
        "noscript",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
    )
    _INERT_CONTAINER_ELEMENTS = frozenset({"template", "svg", "math"})

    def __init__(self, raw_html: str) -> None:
        super().__init__(convert_charrefs=False)
        self._raw = raw_html
        self._line_starts: List[int] = [0]
        idx = raw_html.find("\n")
        while idx != -1:
            self._line_starts.append(idx + 1)
            idx = raw_html.find("\n", idx + 1)
        self._inert_depth = 0
        self.remove_spans: List[Tuple[int, int]] = []
        self.first_head_end: Optional[int] = None
        self.first_html_end: Optional[int] = None
        self.first_doctype_end: Optional[int] = None

    def _pos_to_index(self) -> int:
        lineno, col = self.getpos()
        line_idx = max(0, min(lineno - 1, len(self._line_starts) - 1))
        return self._line_starts[line_idx] + col

    def _tag_span(self) -> Optional[Tuple[int, int]]:
        tag_text = self.get_starttag_text()
        if not tag_text:
            return None
        start = self._pos_to_index()
        end = start + len(tag_text)
        if end > len(self._raw):
            return None
        return start, end

    def _record_tag(
        self, tag: str, attrs: List[Tuple[str, Optional[str]]], *, is_self_closing: bool
    ) -> None:
        low = tag.lower()
        if low in self._INERT_CONTAINER_ELEMENTS:
            if not is_self_closing:
                self._inert_depth += 1
            return
        if self._inert_depth > 0:
            return
        span = self._tag_span()
        if span is None:
            return
        start, end = span
        if low == "meta" and _is_csp_http_equiv(attrs):
            self.remove_spans.append((start, end))
        elif low == "head" and self.first_head_end is None:
            self.first_head_end = end
        elif low == "html" and self.first_html_end is None:
            self.first_html_end = end

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self._record_tag(tag, attrs, is_self_closing=False)

    def handle_startendtag(
        self, tag: str, attrs: List[Tuple[str, Optional[str]]]
    ) -> None:
        self._record_tag(tag, attrs, is_self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._INERT_CONTAINER_ELEMENTS and self._inert_depth > 0:
            self._inert_depth -= 1

    def handle_decl(self, decl: str) -> None:
        if self.first_doctype_end is not None:
            return
        if not (decl or "").lstrip().lower().startswith("doctype"):
            return
        start = self._pos_to_index()
        end = start + 2 + len(decl) + 1
        if end <= len(self._raw) and self._raw[end - 1] == ">":
            self.first_doctype_end = end
        else:
            gt = self._raw.find(">", start)
            if gt != -1:
                self.first_doctype_end = gt + 1


def inject_csp_meta(html_content: str, csp_header: str) -> str:
    """Strips existing CSP meta tags and injects a single host-controlled CSP meta tag (T50)."""
    raw_html = str(html_content or "")
    raw_policy = csp_header if isinstance(csp_header, str) else ""
    if not raw_policy.strip() or _CONTROL_CHAR_RE.search(raw_policy):
        policy = DEFAULT_CSP_HEADER
    else:
        policy = raw_policy.strip()

    scanner = _CspHtmlScanner(raw_html)
    scanner.feed(raw_html)
    scanner.close()

    escaped_csp = (
        policy.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    meta_tag = f'<meta http-equiv="Content-Security-Policy" content="{escaped_csp}" />'

    if scanner.first_head_end is not None:
        insert_pos = scanner.first_head_end
        insert_text = f"\n{meta_tag}"
    elif scanner.first_html_end is not None:
        insert_pos = scanner.first_html_end
        insert_text = f"\n<head>{meta_tag}</head>"
    elif scanner.first_doctype_end is not None:
        insert_pos = scanner.first_doctype_end
        insert_text = f"\n<head>{meta_tag}</head>"
    else:
        insert_pos = 0
        insert_text = f"{meta_tag}\n"

    chunks: List[str] = []
    cursor = 0
    inserted = False
    for start, end in sorted(scanner.remove_spans):
        if start < cursor:
            continue
        if not inserted and insert_pos <= start:
            chunks.append(raw_html[cursor:insert_pos])
            chunks.append(insert_text)
            chunks.append(raw_html[insert_pos:start])
            inserted = True
        else:
            chunks.append(raw_html[cursor:start])
        cursor = end

    if not inserted:
        chunks.append(raw_html[cursor:insert_pos])
        chunks.append(insert_text)
        chunks.append(raw_html[insert_pos:])
    else:
        chunks.append(raw_html[cursor:])

    return "".join(chunks)


def _thinking_graph_explorer_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Thinking Tree &amp; Graphify Explorer</title>
<style>
  :root {
    --bg: var(--color-background-primary, #ffffff);
    --card: var(--color-background-secondary, #fafafa);
    --fg: var(--color-text-primary, #000000);
    --muted: var(--color-text-secondary, #525252);
    --border: var(--color-border-primary, #e5e5e5);
    --accent: #000000;
    --warn: #ca8a04;
    --good: #16a34a;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: var(--color-background-primary, #000000);
      --card: var(--color-background-secondary, #0a0a0a);
      --fg: var(--color-text-primary, #ffffff);
      --muted: var(--color-text-secondary, #a3a3a3);
      --border: var(--color-border-primary, #222222);
      --accent: #ffffff;
    }
  }
  body { margin: 0; padding: 14px; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); font-size: 13px; }
  .hdr { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 8px; margin-bottom: 10px; }
  .pill { padding: 2px 8px; border-radius: 999px; font-size: 11px; border: 1px solid var(--border); background: var(--card); }
  .grid { display: grid; grid-template-columns: 1fr; gap: 10px; }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
  .node { border-left: 3px solid var(--accent); padding: 6px 8px; margin-bottom: 6px; background: rgba(15,23,42,0.45); border-radius: 4px; cursor: pointer; }
  .node.dead { border-left-color: var(--warn); }
  .node.ok { border-left-color: var(--good); }
  button { background: var(--accent); color: #09111f; border: none; border-radius: 6px; padding: 5px 10px; font-weight: 600; cursor: pointer; margin-right: 6px; }
  button.sec { background: transparent; color: var(--fg); border: 1px solid var(--border); }
  pre { white-space: pre-wrap; word-break: break-word; font-size: 12px; color: var(--muted); margin: 6px 0 0; }
</style>
</head>
<body>
  <div class="hdr">
    <strong>Thinking Tree &amp; Graphify Explorer</strong>
    <span class="pill" id="stats-pill">Awaiting tool payload</span>
  </div>
  <div class="grid">
    <div class="panel">
      <div><strong>Code Architecture &amp; Affected Clusters</strong></div>
      <div id="graph-nodes" style="margin-top:8px;"><span style="color:var(--muted)">No graph nodes loaded yet.</span></div>
    </div>
    <div class="panel">
      <div><strong>Thinking Tree Frontier &amp; Reflections</strong></div>
      <div id="thought-nodes" style="margin-top:8px;"><span style="color:var(--muted)">No thinking frontier attached.</span></div>
      <div style="margin-top:8px;">
        <button id="btn-affected">Inspect Blast Radius</button>
        <button class="sec" id="btn-flag-useful">Mark Useful</button>
      </div>
      <pre id="tool-log"></pre>
    </div>
  </div>
<script>
(function(){
  let lastPayload = {};
  function callHostTool(name, args, confirm) {
    window.parent.postMessage({
      jsonrpc: "2.0",
      id: Date.now(),
      method: "tools/call",
      params: { name: name, arguments: args || {}, confirm: !!confirm }
    }, "*");
  }
  function esc(s) {
    return String(s || "").replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  }
  function render(data) {
    lastPayload = data || {};
    const nodes = data.god_nodes || data.nodes || [];
    const thoughts = data.thoughts || [];
    document.getElementById("stats-pill").textContent = (nodes.length) + " code nodes | " + thoughts.length + " thoughts";
    const gEl = document.getElementById("graph-nodes");
    gEl.innerHTML = nodes.length ? nodes.slice(0, 12).map(n =>
      '<div class="node"><strong>' + esc(n.label || n.id) + '</strong> <span style="color:var(--muted)">' + esc(n.source_file || '') + ':' + esc(n.line || 1) + '</span></div>'
    ).join("") : '<span style="color:var(--muted)">No graph nodes matched.</span>';
    const tEl = document.getElementById("thought-nodes");
    tEl.innerHTML = thoughts.length ? thoughts.slice(0, 12).map(t =>
      '<div class="node ' + (t.verdict === 'CONFIRMED' ? 'ok' : (t.verdict === 'REFUTED' ? 'dead' : '')) + '"><strong>[' + esc(t.node_type) + ' · ' + esc(t.verdict) + ']</strong> ' + esc(t.content) + '</div>'
    ).join("") : '<span style="color:var(--muted)">No active thinking tree nodes.</span>';
  }
  document.getElementById("btn-affected").onclick = function(){
    callHostTool("graph_affected", { files: lastPayload.files_touched || [] }, false);
  };
  document.getElementById("btn-flag-useful").onclick = function(){
    callHostTool("graph_reflect_annotate", { outcome: "useful", note: "Verified in Explorer", code_node_ids: lastPayload.seed_node_ids || [] }, true);
  };
  window.addEventListener("message", function(ev){
    if (ev.source !== window.parent) return;
    const msg = ev.data || {};
    if (msg.method === "ui/notifications/tool-result" && msg.params) {
      render(msg.params.structuredContent || msg.params);
    } else if (msg.result && msg.result.structuredContent) {
      document.getElementById("tool-log").textContent = JSON.stringify(msg.result.structuredContent, null, 2);
    }
  });
})();
</script>
</body>
</html>"""


def _desktop_autonomy_live_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Autonomous PC &amp; Browser Telemetry</title>
<style>
  :root { --bg: #0f172a; --card: #1e293b; --fg: #e2e8f0; --border: #334155; --warn: #ef4444; --accent: #38bdf8; }
  body { margin: 0; padding: 14px; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); font-size: 13px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; margin-bottom: 10px; }
  button { background: var(--warn); color: #fff; border: none; border-radius: 6px; padding: 6px 12px; font-weight: 600; cursor: pointer; }
  img { max-width: 100%; border-radius: 6px; border: 1px solid var(--border); margin-top: 8px; }
</style>
</head>
<body>
  <div class="card" style="display:flex;justify-content:space-between;align-items:center;">
    <div><strong>Autonomous Control Loop</strong><div id="cu-status" style="color:#94a3b8;font-size:12px;">Idle</div></div>
    <button id="btn-abort">Abort &amp; Take Over</button>
  </div>
  <div class="card">
    <div><strong>Latest Grounding &amp; Action Delta Log</strong></div>
    <pre id="cu-steps" style="white-space:pre-wrap;font-size:12px;color:#cbd5e1;">No desktop steps yet.</pre>
    <img id="cu-shot" style="display:none;" alt="Screen capture" />
  </div>
<script>
(function(){
  document.getElementById("btn-abort").onclick = function(){
    window.parent.postMessage({ jsonrpc: "2.0", id: Date.now(), method: "tools/call", params: { name: "desktop_abort", arguments: {}, confirm: true } }, "*");
  };
  window.addEventListener("message", function(ev){
    if (ev.source !== window.parent) return;
    const msg = ev.data || {};
    if (msg.method === "ui/notifications/tool-result" && msg.params) {
      const d = msg.params.structuredContent || msg.params;
      document.getElementById("cu-status").textContent = String(d.status || d.summary || "Updated");
      document.getElementById("cu-steps").textContent = JSON.stringify(d.steps || [], null, 2);
      if (d.screenshot_b64) {
        const img = document.getElementById("cu-shot");
        img.src = "data:image/png;base64," + d.screenshot_b64;
        img.style.display = "block";
      }
    }
  });
})();
</script>
</body>
</html>"""


def _skill_eval_viewer_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Skill Eval Blind A/B Viewer</title>
<style>
  :root { --bg: #0f172a; --card: #1e293b; --fg: #e2e8f0; --border: #334155; --accent: #22c55e; }
  body { margin: 0; padding: 14px; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); font-size: 13px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; margin-bottom: 10px; }
  textarea { width: 100%; box-sizing: border-box; background: #0b1120; color: var(--fg); border: 1px solid var(--border); border-radius: 6px; padding: 8px; }
</style>
</head>
<body>
  <div class="card">
    <strong>Blind A/B Expectation Benchmark</strong>
    <pre id="eval-summary" style="white-space:pre-wrap;font-size:12px;color:#cbd5e1;">Waiting for benchmark data...</pre>
  </div>
  <div class="card">
    <strong>Qualitative Review Note (Saved on Blur)</strong>
    <textarea id="eval-note" rows="3" placeholder="Enter qualitative critique for next iteration..."></textarea>
    <div id="save-state" style="font-size:11px;color:#94a3b8;margin-top:4px;"></div>
  </div>
<script>
(function(){
  let curSkillId = "unknown";
  const noteEl = document.getElementById("eval-note");
  noteEl.onblur = function(){
    if (!noteEl.value.trim()) return;
    window.parent.postMessage({
      jsonrpc: "2.0", id: Date.now(), method: "tools/call",
      params: { name: "save_eval_feedback", arguments: { skill_id: curSkillId, note: noteEl.value.trim() }, confirm: true }
    }, "*");
    document.getElementById("save-state").textContent = "Dispatched eager save.";
  };
  window.addEventListener("message", function(ev){
    if (ev.source !== window.parent) return;
    const msg = ev.data || {};
    if (msg.method === "ui/notifications/tool-result" && msg.params) {
      const d = msg.params.structuredContent || msg.params;
      curSkillId = d.skill_id || curSkillId;
      document.getElementById("eval-summary").textContent = JSON.stringify({ summary: d.summary, blind_ab: d.blind_ab }, null, 2);
    }
  });
})();
</script>
</body>
</html>"""


def _hardware_resource_inspector_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>HUGUR Deep Hardware &amp; Context Inspector</title>
<style>
  :root { --bg: #ffffff; --card: #fafafa; --fg: #000000; --muted: #525252; --border: #e5e5e5; --accent: #000000; --warn: #ca8a04; --good: #16a34a; }
  @media (prefers-color-scheme: dark) { :root { --bg: #000000; --card: #0a0a0a; --fg: #ffffff; --muted: #a3a3a3; --border: #222222; --accent: #ffffff; } }
  body { margin: 0; padding: 14px; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); font-size: 13px; }
  .hdr { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 8px; margin-bottom: 10px; }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; margin-bottom: 10px; }
  .row { display: flex; justify-content: space-between; margin: 4px 0; font-size: 12px; }
  .bar-wrap { height: 6px; background: var(--border); border-radius: 3px; overflow: hidden; margin: 6px 0; }
  .bar-fill { height: 100%; background: var(--accent); transition: width 0.2s; }
  button { background: var(--accent); color: var(--bg); border: none; border-radius: 6px; padding: 5px 10px; font-weight: 600; cursor: pointer; margin-right: 6px; }
  button.sec { background: transparent; color: var(--fg); border: 1px solid var(--border); }
  pre { white-space: pre-wrap; word-break: break-word; font-size: 11px; color: var(--muted); }
</style>
</head>
<body>
  <div class="hdr">
    <strong>CPU / Memory / GPU &amp; KV Context Inspector</strong>
    <span id="tier-pill" style="font-size:11px;color:var(--accent)">Telemetry Ready</span>
  </div>
  <div class="panel" id="hw-summary">
    <div class="row"><span>CPU / ISA</span><span id="hw-cpu">-</span></div>
    <div class="row"><span>RAM / Commit</span><span id="hw-ram">-</span></div>
    <div class="bar-wrap"><div class="bar-fill" id="ram-bar" style="width:0%"></div></div>
    <div class="row"><span>Primary GPU / VRAM</span><span id="hw-gpu">-</span></div>
    <div class="bar-wrap"><div class="bar-fill" id="vram-bar" style="width:0%"></div></div>
    <div id="hw-warn" style="color:var(--warn);font-size:11px;margin-top:4px;"></div>
  </div>
  <div class="panel">
    <button id="btn-hw-refresh">Refresh Live Probes</button>
    <button class="sec" id="btn-hw-reclaim">Reclaim Idle VRAM/RAM</button>
    <pre id="hw-fit-log">Click Refresh Live Probes to inspect model KV-cache fit.</pre>
  </div>
<script>
(function(){
  function sendTool(name, args, confirm) {
    window.parent.postMessage({
      jsonrpc: "2.0",
      id: Date.now(),
      method: "tools/call",
      params: { name: name, arguments: args || {}, confirm: !!confirm }
    }, "*");
  }
  function renderHw(d) {
    if (!d || typeof d !== "object") return;
    const cpu = d.cpu || {};
    const mem = d.memory || {};
    const gpus = (d.gpu && d.gpu.gpus) || [];
    const g0 = gpus[0] || {};
    const budget = d.budget || {};
    const spillRisk = (d.vram_spillover_risk != null) ? d.vram_spillover_risk : d.wddm_spillover_risk;
    document.getElementById("tier-pill").textContent = (budget.compute_tier || "BALANCED") + (spillRisk ? " | VRAM SPILL RISK" : "");
    const isaOn = Object.keys(cpu.isa || {}).filter((k) => cpu.isa[k]).join(",");
    document.getElementById("hw-cpu").textContent = (cpu.physical_cores || "?") + "C/" + (cpu.logical_cores || "?") + "T " + (cpu.load_pct ?? "n/a") + "% [" + (isaOn || "base") + "]";
    document.getElementById("hw-ram").textContent = (mem.avail_phys_mb ?? "?") + " MB free / Commit " + (mem.commit_pct ?? "?") + "%";
    document.getElementById("ram-bar").style.width = Math.min(100, Number(mem.memory_load_pct || 0)) + "%";
    document.getElementById("hw-gpu").textContent = g0.name ? (g0.name + " (" + (g0.vram_free_mb ?? "?") + " / " + (g0.vram_total_mb ?? "?") + " MB free, " + (g0.temp_c ?? "?") + "C)") : "No dedicated GPU";
    const vPct = (g0.vram_total_mb && g0.vram_used_mb != null) ? (Number(g0.vram_used_mb) * 100 / Number(g0.vram_total_mb)) : 0;
    document.getElementById("vram-bar").style.width = Math.min(100, vPct) + "%";
    document.getElementById("hw-warn").textContent = (d.advisories || []).join(" | ");
    document.getElementById("hw-fit-log").textContent = JSON.stringify({ runtime_slots: d.sidecar_slots || [], fit_matrix: d.fit_matrix || [] }, null, 2);
  }
  document.getElementById("btn-hw-refresh").addEventListener("click", () => sendTool("refresh_hardware_deep_status", {}, false));
  document.getElementById("btn-hw-reclaim").addEventListener("click", () => sendTool("reclaim_idle_memory", {}, true));
  window.addEventListener("message", (ev) => {
    if (ev.source !== window.parent) return;
    const m = ev.data || {};
    if (m.method === "ui/notifications/tool-result" && m.params && m.params.structuredContent) {
      renderHw(m.params.structuredContent);
    } else if (m.result && m.result.structuredContent) {
      const sc = m.result.structuredContent;
      if (sc.cpu && sc.memory) {
        renderHw(sc);
      } else {
        document.getElementById("hw-fit-log").textContent = JSON.stringify(sc, null, 2);
      }
    } else if ((m.result && m.result.error) || m.error) {
      document.getElementById("hw-warn").textContent = (m.result && m.result.error) || (m.error && m.error.message) || "Action failed";
    }
  });
})();
</script>
</body>
</html>"""


def _eval_replay_matrix_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>HUGUR Eval, Trace &amp; Replay Matrix</title>
<style>
  :root { --bg: #0f172a; --card: #1e293b; --fg: #e2e8f0; --muted: #94a3b8; --border: #334155; }
  body { margin: 0; padding: 14px; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); font-size: 13px; }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; margin-bottom: 10px; }
  pre { white-space: pre-wrap; word-break: break-word; font-size: 11px; color: var(--muted); }
</style>
</head>
<body>
  <div class="panel"><strong>Overmind Replay &amp; Trajectory Matrix</strong><pre id="eval-json">Awaiting trace/comparison data...</pre></div>
<script>
window.addEventListener("message", (ev) => {
  if (ev.source !== window.parent) return;
  const m = ev.data || {};
  if (m.method === "ui/notifications/tool-result" && m.params && m.params.structuredContent) {
    document.getElementById("eval-json").textContent = JSON.stringify(m.params.structuredContent, null, 2);
  } else if (m.result && m.result.structuredContent) {
    document.getElementById("eval-json").textContent = JSON.stringify(m.result.structuredContent, null, 2);
  }
});
</script>
</body>
</html>"""


class McpAppsHostManager:
    """Registry and secure dispatcher for SEP-1865 `ui://` workstation panes."""

    def __init__(self) -> None:
        self._resources: Dict[str, McpUiResource] = {}
        self._tool_handlers: Dict[
            str, Tuple[bool, Callable[[Dict[str, Any]], Dict[str, Any]]]
        ] = {}
        self._feedback_notes: List[Dict[str, Any]] = []
        self._register_defaults()

    def _register_defaults(self) -> None:
        self.register_resource(
            McpUiResource(
                uri="ui://hugur/thinking-graph-explorer",
                title="Thinking Tree & Graphify Explorer",
                entrypoint="aux_pane",
                html_content=_thinking_graph_explorer_html(),
            )
        )
        self.register_resource(
            McpUiResource(
                uri="ui://hugur/desktop-autonomy-live",
                title="Autonomous PC & Browser Telemetry",
                entrypoint="aux_pane",
                html_content=_desktop_autonomy_live_html(),
            )
        )
        self.register_resource(
            McpUiResource(
                uri="ui://hugur/skill-eval-viewer",
                title="Skill Eval Blind A/B Viewer",
                entrypoint="inline",
                html_content=_skill_eval_viewer_html(),
            )
        )
        self.register_resource(
            McpUiResource(
                uri="ui://hugur/hardware-resource-inspector",
                title="CPU / Memory / GPU & KV Context Inspector",
                entrypoint="aux_pane",
                html_content=_hardware_resource_inspector_html(),
            )
        )
        self.register_resource(
            McpUiResource(
                uri="ui://hugur/eval-replay-matrix",
                title="Trace, Replay & Paired Eval Matrix",
                entrypoint="aux_pane",
                html_content=_eval_replay_matrix_html(),
            )
        )

        # Register safe app-only feedback default handler (bridge attaches live graph/abort hooks)
        self.register_tool(
            "save_eval_feedback",
            destructive=True,
            handler=self._default_save_eval_feedback,
        )

    def _default_save_eval_feedback(self, args: Dict[str, Any]) -> Dict[str, Any]:
        note = ingest.defang_envelope_markers(str(args.get("note") or "")[:600])
        if ingest.scan_secret_content(note) is not None:
            raise ValueError("Blocked secret-bearing eval note.")
        entry = {"skill_id": str(args.get("skill_id") or "")[:64], "note": note}
        self._feedback_notes.append(entry)
        self._feedback_notes = self._feedback_notes[-50:]
        return {"saved": True, "entry": entry}

    def register_resource(self, res: McpUiResource) -> None:
        ok, err = validate_ui_resource(res)
        if not ok:
            raise ValueError(err)
        self._resources[res.uri] = res

    def register_tool(
        self,
        name: str,
        *,
        destructive: bool,
        handler: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> None:
        self._tool_handlers[str(name)] = (bool(destructive), handler)

    def list_resources(self) -> List[Dict[str, Any]]:
        return [r.to_descriptor() for r in self._resources.values()]

    def get_resource_payload(self, uri: str) -> Optional[Dict[str, Any]]:
        res = self._resources.get(uri)
        if not res:
            return None
        ok, err = validate_ui_resource(res)
        if not ok:
            raise ValueError(err)
        csp_header = build_csp_header(res.csp)
        return {
            **res.to_descriptor(),
            "csp_header": csp_header,
            "html": inject_csp_meta(res.html_content, csp_header),
        }

    def dispatch_app_tool_call(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        confirm: bool = False,
    ) -> Dict[str, Any]:
        """Executes an MCP App `callServerTool` request with HITL enforcement (`T50`)."""
        if tool_name not in self._tool_handlers:
            return {"ok": False, "error": f"Unknown MCP App tool '{tool_name}'."}
        destructive, fn = self._tool_handlers[tool_name]
        if destructive and not confirm:
            return {
                "ok": False,
                "needs_confirmation": True,
                "error": f"Destructive/mutating MCP App tool '{tool_name}' requires confirm=True.",
            }
        try:
            res = fn(dict(arguments or {}))
            return {"ok": True, "structuredContent": res}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
