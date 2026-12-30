/**
 * HUGUR Studio Shared Markdown & Hybrid OpenUI Parser Core
 *
 * Pure computation module usable from:
 * - Main UI thread (via <script src="markdown_core.js">)
 * - Dedicated local Web Worker (via importScripts("markdown_core.js"))
 * - Node.js test/benchmark harnesses (via CommonJS exports)
 *
 * Preserves all FINDING-09 (sanitizeUrl, escapeHtml) and T55 (stripScriptsMarker)
 * security controls without accessing network or host APIs.
 */
(function (global) {
  "use strict";

  const _OPENUI_FENCE_START = /^```(?:openui-lang|openui)\s*$/i;
  const _FENCE_CLOSE = /^```\s*$/;
  const _SCRIPTS_MARKER_RE = /^\]\]>openui:scripts\b[\s\S]*$/m;

  // Sanitizes external URLs before inserting into anchor href attributes (FINDING-09)
  function sanitizeUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return "#";
    const trimmed = rawUrl.trim();
    const lower = trimmed.toLowerCase();
    if (lower.startsWith("javascript:") || lower.startsWith("vbscript:") || lower.startsWith("data:")) {
      return "#";
    }
    if (/^(https?:|mailto:|file:|\/|\.\/|#)/i.test(trimmed)) {
      return trimmed;
    }
    return "#";
  }

  function escapeHtml(text) {
    if (!text) return "";
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function _unescapeHtml(text) {
    if (!text) return "";
    return String(text)
      .replace(/&#039;/g, "'")
      .replace(/&quot;/g, '"')
      .replace(/&gt;/g, ">")
      .replace(/&lt;/g, "<")
      .replace(/&amp;/g, "&");
  }

  function _getHljs() {
    const h = global && global.hljs;
    return h && typeof h.highlight === "function" && typeof h.getLanguage === "function" ? h : null;
  }

  function _getKatex() {
    const k = global && global.katex;
    return k && typeof k.renderToString === "function" ? k : null;
  }

  function highlightCode(code, lang) {
    const rawCode = String(code || "");
    const rawLang = String(lang || "").trim();
    const hljs = _getHljs();
    if (hljs && rawCode && rawLang) {
      const normalized = rawLang.toLowerCase();
      if (hljs.getLanguage(normalized)) {
        try {
          return {
            html: hljs.highlight(rawCode, { language: normalized, ignoreIllegals: true }).value,
            highlighted: true,
          };
        } catch (_) {
          // Fall back to escaped plain text if tokenizer throws
        }
      }
    }
    return {
      html: escapeHtml(rawCode),
      highlighted: false,
    };
  }

  function renderMath(rawLatex, displayMode) {
    const trimmed = String(rawLatex || "").trim();
    if (!trimmed) return null;
    const katex = _getKatex();
    if (!katex) return null;
    try {
      const rendered = katex.renderToString(trimmed, {
        displayMode: !!displayMode,
        throwOnError: false,
        strict: false,
        trust: false,
      });
      if (displayMode) {
        return `<div class="hugur-math hugur-math-display a11y-scroll-region" data-action="copy-latex" data-latex="${escapeHtml(trimmed)}" tabindex="0" role="button" aria-describedby="hugur-math-copy-hint" title="Click to copy LaTeX">${rendered}</div>`;
      }
      return `<span class="hugur-math hugur-math-inline" data-action="copy-latex" data-latex="${escapeHtml(trimmed)}" tabindex="0" role="button" aria-describedby="hugur-math-copy-hint" title="Click to copy LaTeX">${rendered}</span>`;
    } catch (_) {
      return null;
    }
  }

  function _buildMathPlaceholder(rawLatex, displayMode) {
    const trimmed = String(rawLatex || "").trim();
    if (!trimmed) return null;
    const escaped = escapeHtml(trimmed);
    if (displayMode) {
      return `<div class="hugur-math hugur-math-display hugur-math-pending a11y-scroll-region" data-action="copy-latex" data-latex="${escaped}" data-math-display="true" data-math-pending="true" tabindex="0" role="button" aria-describedby="hugur-math-copy-hint" title="Click to copy LaTeX">${escaped}</div>`;
    }
    return `<span class="hugur-math hugur-math-inline hugur-math-pending" data-action="copy-latex" data-latex="${escaped}" data-math-display="false" data-math-pending="true" tabindex="0" role="button" aria-describedby="hugur-math-copy-hint" title="Click to copy LaTeX">${escaped}</span>`;
  }

  function _renderMathOrPlaceholder(rawLatex, displayMode) {
    const trimmed = String(rawLatex || "").trim();
    if (!trimmed) return null;
    if (_getKatex()) {
      return renderMath(trimmed, displayMode);
    }
    return _buildMathPlaceholder(trimmed, displayMode);
  }

  function _isLikelyCurrencyExpr(inner) {
    if (!inner) return true;
    const t = inner.trim();
    if (!t) return true;
    // Pure number / currency-like expression without any LaTeX math operators or commands
    if (/^\d[\d,.]*(?:\s*(?:k|m|b|usd|eur|gbp|cad|aud|jpy))?$/i.test(t)) return true;
    if (/^\d[\d,.]*\s+(?:to|and|or|per|-|–|—)\b/i.test(t) && !/[\\^_={}]/.test(t)) return true;
    return false;
  }

  function _hasInlineDollarMath(input) {
    if (!input || !input.includes("$")) return false;
    let i = 0;
    const len = input.length;
    while (i < len) {
      if (input[i] === "$" && (i === 0 || input[i - 1] !== "\\")) {
        if (i + 1 < len && input[i + 1] === "$") {
          i += 2;
          continue;
        }
        const prevCh = i > 0 ? input[i - 1] : "";
        if (prevCh && /[\w$]/.test(prevCh)) {
          i += 1;
          continue;
        }
        if (i + 1 >= len || /\s/.test(input[i + 1])) {
          i += 1;
          continue;
        }
        let j = i + 1;
        let closeIdx = -1;
        while (j < len) {
          const ch = input[j];
          if (ch === "\n") break;
          if (ch === "\\" && j + 1 < len) {
            j += 2;
            continue;
          }
          if (ch === "$") {
            const beforeClose = input[j - 1];
            const afterClose = j + 1 < len ? input[j + 1] : "";
            if (!/\s/.test(beforeClose) && !/[\d$]/.test(afterClose)) {
              closeIdx = j;
              break;
            }
          }
          j++;
        }
        if (closeIdx !== -1) {
          const rawInner = input.slice(i + 1, closeIdx);
          if (!_isLikelyCurrencyExpr(rawInner)) {
            return true;
          }
          i = closeIdx + 1;
          continue;
        }
      }
      i++;
    }
    return false;
  }

  function hasRenderableMath(text) {
    if (!text) return false;
    const raw = String(text);
    if (!raw.includes("$") && !raw.includes("\\[") && !raw.includes("\\(")) return false;
    // Strip fenced code blocks before checking for math delimiters
    let stripped = raw.replace(/```[a-zA-Z0-9_\-]*\r?\n[\s\S]*?```/g, "");
    stripped = stripped.replace(/```[a-zA-Z0-9_\-]*\r?\n[\s\S]*$/, "");
    if (!stripped.includes("$") && !stripped.includes("\\[") && !stripped.includes("\\(")) return false;

    const blockDollar = /(^|\r?\n)[ \t]*\$\$([\s\S]+?)\$\$[ \t]*(?=\r?\n|$)/g;
    let m;
    while ((m = blockDollar.exec(stripped)) !== null) {
      if (m[2] && m[2].trim()) return true;
    }
    const blockBracket = /(^|\r?\n)[ \t]*\\\[([\s\S]+?)\\\][ \t]*(?=\r?\n|$)/g;
    while ((m = blockBracket.exec(stripped)) !== null) {
      if (m[2] && m[2].trim()) return true;
    }

    // Strip inline code spans before scanning inline math delimiters
    const noInlineCode = stripped.replace(/`[^`]+`/g, "");
    if (/\\\[([^\n]+?)\\\]/.test(noInlineCode)) {
      const bm = noInlineCode.match(/\\\[([^\n]+?)\\\]/);
      if (bm && bm[1] && bm[1].trim()) return true;
    }
    if (/\\\(([^\n]+?)\\\)/.test(noInlineCode)) {
      const pm = noInlineCode.match(/\\\(([^\n]+?)\\\)/);
      if (pm && pm[1] && pm[1].trim()) return true;
    }
    if (/\$\$([^\n$]+?)\$\$/.test(noInlineCode)) {
      const dm = noInlineCode.match(/\$\$([^\n$]+?)\$\$/);
      if (dm && dm[1] && dm[1].trim()) return true;
    }
    return _hasInlineDollarMath(noInlineCode);
  }

  function _replaceInlineDollarMath(input, mathSpans) {
    if (!input || !input.includes("$")) return input;
    let out = "";
    let i = 0;
    const len = input.length;
    while (i < len) {
      if (input[i] === "$" && (i === 0 || input[i - 1] !== "\\")) {
        // Ignore $$ (display math handled separately)
        if (i + 1 < len && input[i + 1] === "$") {
          out += "$$";
          i += 2;
          continue;
        }
        // Opening $ must not be preceded by word/digit character or $
        const prevCh = i > 0 ? input[i - 1] : "";
        if (prevCh && /[\w$]/.test(prevCh)) {
          out += "$";
          i += 1;
          continue;
        }
        // Char immediately after opening $ must not be whitespace
        if (i + 1 >= len || /\s/.test(input[i + 1])) {
          out += "$";
          i += 1;
          continue;
        }
        // Scan for matching closing $ on the same line
        let j = i + 1;
        let closeIdx = -1;
        while (j < len) {
          const ch = input[j];
          if (ch === "\n") break;
          if (ch === "\\" && j + 1 < len) {
            j += 2;
            continue;
          }
          if (ch === "$") {
            // Closing $ must not be preceded by whitespace, and not followed by digit or $
            const beforeClose = input[j - 1];
            const afterClose = j + 1 < len ? input[j + 1] : "";
            if (!/\s/.test(beforeClose) && !/[\d$]/.test(afterClose)) {
              closeIdx = j;
              break;
            }
          }
          j++;
        }
        if (closeIdx !== -1) {
          const rawInnerEscaped = input.slice(i + 1, closeIdx);
          const rawInner = _unescapeHtml(rawInnerEscaped);
          if (!_isLikelyCurrencyExpr(rawInner)) {
            const rendered = _renderMathOrPlaceholder(rawInner, false);
            if (rendered) {
              const idx = mathSpans.length;
              mathSpans.push(rendered);
              out += `__INLINE_MATH_${idx}__`;
              i = closeIdx + 1;
              continue;
            }
          }
        }
      }
      out += input[i];
      i++;
    }
    return out;
  }

  function _renderColorProgressBar(pct, inverse = false, note = "") {
    const cleanPct = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
    let cls = "meter-good";
    if (inverse) {
      cls = cleanPct >= 88 ? "meter-crit" : (cleanPct >= 68 ? "meter-warn" : "meter-good");
    } else {
      cls = cleanPct >= 70 ? "meter-good" : (cleanPct >= 40 ? "meter-warn" : "meter-crit");
    }
    const safeNote = note ? ` <span class="chat-meter-note">${escapeHtml(note)}</span>` : "";
    return `<span class="chat-meter-wrap" title="${cleanPct}%"><span class="chat-meter-track"><span class="chat-meter-fill ${cls}" style="width: ${Math.max(4, cleanPct)}%;"></span></span><span class="chat-meter-pct ${cls}">${cleanPct}%</span>${safeNote}</span>`;
  }

  function _applyInlineMd(rawEscaped) {
    let s = rawEscaped;
    // Convert legacy `[#####]` / `[###..]` or colored emoji percentage badges to crisp Red/Yellow/Green bars
    const barSpans = [];
    s = s.replace(
      /(?:<strong>)?(\d{1,3})%(?:<\/strong>)?\s*(?:`)?\[([#.]{3,10})\](?:`)?/gi,
      (_, pctStr) => {
        const idx = barSpans.length;
        barSpans.push(_renderColorProgressBar(parseInt(pctStr, 10), false));
        return `__COLOR_BAR_${idx}__`;
      }
    );
    s = s.replace(/`?\[(#+)(\.*)\]`?/g, (_, hashes, dots) => {
      const total = Math.max(1, hashes.length + dots.length);
      const pct = Math.round((hashes.length / total) * 100);
      const idx = barSpans.length;
      barSpans.push(_renderColorProgressBar(pct, false));
      return `__COLOR_BAR_${idx}__`;
    });
    s = s.replace(/(?:🟢|🟡|🔴)\s*(\d{1,3})%(?:\s*\((Strong|Fair|Weak)\))?/gi, (_, pctStr, lbl) => {
      const idx = barSpans.length;
      barSpans.push(_renderColorProgressBar(parseInt(pctStr, 10), false, lbl || ""));
      return `__COLOR_BAR_${idx}__`;
    });
    // Inline code first (protect inner chars cleanly)
    const codeSpans = [];
    s = s.replace(/`([^`]+)`/g, (_, inner) => {
      const idx = codeSpans.length;
      codeSpans.push(`<code class="font-mono-target">${inner}</code>`);
      return `__INLINE_CODE_${idx}__`;
    });
    // Inline and single-line LaTeX math (protected before bold/italic/links)
    const mathSpans = [];
    s = s.replace(/\\\[([^\n]+?)\\\]/g, (match, inner) => {
      const rendered = _renderMathOrPlaceholder(_unescapeHtml(inner), true);
      if (!rendered) return match;
      const idx = mathSpans.length;
      mathSpans.push(rendered);
      return `__INLINE_MATH_${idx}__`;
    });
    s = s.replace(/\\\(([^\n]+?)\\\)/g, (match, inner) => {
      const rendered = _renderMathOrPlaceholder(_unescapeHtml(inner), false);
      if (!rendered) return match;
      const idx = mathSpans.length;
      mathSpans.push(rendered);
      return `__INLINE_MATH_${idx}__`;
    });
    s = s.replace(/\$\$([^\n$]+?)\$\$/g, (match, inner) => {
      const rendered = _renderMathOrPlaceholder(_unescapeHtml(inner), true);
      if (!rendered) return match;
      const idx = mathSpans.length;
      mathSpans.push(rendered);
      return `__INLINE_MATH_${idx}__`;
    });
    s = _replaceInlineDollarMath(s, mathSpans);
    // Markdown links [text](url)
    s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, lbl, rawUrl) => {
      const clean = sanitizeUrl(rawUrl.replace(/&amp;/g, "&"));
      return `<a href="${escapeHtml(clean)}" target="_blank" rel="noopener noreferrer">${lbl}</a>`;
    });
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    s = s.replace(/__INLINE_MATH_(\d+)__/g, (_, idx) => mathSpans[Number(idx)] || "");
    s = s.replace(/__INLINE_CODE_(\d+)__/g, (_, idx) => codeSpans[Number(idx)] || "");
    s = s.replace(/__COLOR_BAR_(\d+)__/g, (_, idx) => barSpans[Number(idx)] || "");
    return s;
  }

  function _isMdTableRow(line) {
    const t = line.trim();
    return t.startsWith("|") && t.endsWith("|") && t.split("|").length >= 3;
  }

  function _isMdTableSep(line) {
    const t = line.trim();
    if (!t.includes("|") || !t.includes("-")) return false;
    return /^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(t);
  }

  function _splitTableCells(line) {
    const inner = line.trim().replace(/^\|/, "").replace(/\|$/, "");
    return inner.split("|").map((c) => c.trim());
  }

  function renderScrollableCodeRegion(contentHtml, options) {
    const {
      label = "Scrollable code block",
      preClass = "",
      codeClass = "",
      wrapInCode = false,
    } = options || {};
    const normalizedLabel = String(label || "Scrollable code block").trim() || "Scrollable code block";
    const classes = ["a11y-scroll-region"];
    if (preClass) {
      for (const cls of String(preClass).trim().split(/\s+/)) {
        if (cls && !classes.includes(cls)) classes.push(cls);
      }
    }
    const inner = wrapInCode
      ? `<code${codeClass ? ` class="${escapeHtml(codeClass)}"` : ""}>${contentHtml}</code>`
      : contentHtml;
    return `<pre class="${escapeHtml(classes.join(" "))}" tabindex="0" role="region" aria-label="${escapeHtml(normalizedLabel)}">${inner}</pre>`;
  }

  function renderAccessibleTable(headersHtml, rowsHtml, options) {
    const {
      wrapperClass = "md-table-wrap",
      tableClass = "md-table",
      caption = "Data table",
      ariaLabel = "",
      ariaLabelledBy = "",
    } = options || {};
    const safeCaption = String(caption || "Data table").trim() || "Data table";
    const wrapClasses = ["a11y-scroll-region"];
    if (wrapperClass) {
      for (const cls of String(wrapperClass).trim().split(/\s+/)) {
        if (cls && !wrapClasses.includes(cls)) wrapClasses.push(cls);
      }
    }
    const regionNameAttr = ariaLabelledBy
      ? `aria-labelledby="${escapeHtml(String(ariaLabelledBy).trim())}"`
      : `aria-label="${escapeHtml(String(ariaLabel || safeCaption).trim())}"`;
    const thead = `<thead><tr>${(Array.isArray(headersHtml) ? headersHtml : []).map((h) => `<th scope="col">${h}</th>`).join("")}</tr></thead>`;
    const tbody = `<tbody>${(Array.isArray(rowsHtml) ? rowsHtml : []).join("")}</tbody>`;
    const tableClassAttr = tableClass ? ` class="${escapeHtml(String(tableClass).trim())}"` : "";
    return `<div class="${escapeHtml(wrapClasses.join(" "))}" tabindex="0" role="region" ${regionNameAttr}><table${tableClassAttr}><caption class="sr-only">${escapeHtml(safeCaption)}</caption>${thead}${tbody}</table></div>`;
  }

  function _isPreviewableCodeBlock(lang, code) {
    const norm = String(lang || "").trim().toLowerCase();
    if (norm === "html" || norm === "htm" || norm === "svg") return true;
    if (norm === "xml" && /<svg(?:\s|>|\/)/i.test(String(code || ""))) return true;
    return false;
  }

  function _isRunnablePythonCodeBlock(lang) {
    const norm = String(lang || "").trim().toLowerCase();
    return norm === "python" || norm === "py";
  }

  function _buildCodeBlockHeaderInnerHtml(language, previewLang, isRunnablePython = false) {
    const previewBtn = previewLang
      ? `<button type="button" class="btn-preview-code" data-action="preview-code-block" data-preview-lang="${escapeHtml(previewLang)}" title="Open live sandboxed preview" aria-label="Preview ${escapeHtml(previewLang.toUpperCase())} code block"><svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg><span>Preview</span></button>`
      : "";
    const copyBtn = `<button type="button" class="btn-copy-code" data-action="copy-code-block" title="Copy code block"><svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg><span>Copy</span></button>`;
    const runBtn = isRunnablePython
      ? `<button type="button" class="btn-run-code" data-action="run-code-block" title="Run Python code block in OS sandbox" aria-label="Run Python code block"><svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4" fill="currentColor"></polygon></svg><span>Run</span></button>`
      : "";
    return `<span class="code-lang font-mono-target">${language}</span><div class="code-block-actions">${previewBtn}${copyBtn}${runBtn}</div>`;
  }

  function _buildMermaidBlockHtml(code, isClosed = true) {
    const trimmed = String(code || "").trim();
    const streamingAttr = isClosed ? "" : ' data-mermaid-streaming="true"';
    const sourceRegion = renderScrollableCodeRegion(escapeHtml(trimmed), {
      label: "Mermaid diagram source",
      preClass: "mermaid-source-view",
      wrapInCode: true,
      codeClass: "language-mermaid font-mono-target mermaid-source-code",
    });
    const headerHtml = [
      '<div class="mermaid-header-left">',
      '<span class="code-lang font-mono-target">mermaid</span>',
      '<div class="mermaid-view-toggle" role="group" aria-label="Mermaid display mode">',
      '<button type="button" class="mermaid-toggle-btn" data-action="mermaid-view-diagram" aria-pressed="false">Diagram</button>',
      '<button type="button" class="mermaid-toggle-btn active" data-action="mermaid-view-source" aria-pressed="true">Source</button>',
      "</div>",
      "</div>",
      '<div class="mermaid-header-controls">',
      '<div class="mermaid-zoom-group hidden" role="group" aria-label="Diagram zoom controls">',
      '<button type="button" class="mermaid-zoom-btn" data-action="mermaid-zoom-out" title="Zoom out" aria-label="Zoom out">&minus;</button>',
      '<button type="button" class="mermaid-zoom-btn mermaid-zoom-reset" data-action="mermaid-zoom-reset" title="Reset zoom"><span class="mermaid-zoom-label">100%</span><span class="sr-only"> Reset zoom</span></button>',
      '<button type="button" class="mermaid-zoom-btn" data-action="mermaid-zoom-in" title="Zoom in" aria-label="Zoom in">+</button>',
      "</div>",
      '<span class="mermaid-header-divider hidden" aria-hidden="true"></span>',
      '<button type="button" class="btn-copy-code" data-action="copy-code-block" title="Copy Mermaid source"><svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg><span>Copy</span></button>',
      "</div>",
    ].join("");
    return `<div class="code-block-wrapper mermaid-block-wrapper" data-mermaid-rendered="false" data-mermaid-view="source" data-mermaid-zoom="1"${streamingAttr}><div class="code-block-header mermaid-block-header">${headerHtml}</div><div class="mermaid-diagram-view a11y-scroll-region hidden" tabindex="0" role="region" aria-label="Mermaid diagram"><div class="mermaid-render-target"></div></div><div class="mermaid-error-banner hidden" role="alert"></div>${sourceRegion}</div>`;
  }

  function _buildCodeBlockHtml(lang, code, isClosed = true) {
    const rawLang = (lang || "").trim();
    if (rawLang.toLowerCase() === "mermaid") {
      return _buildMermaidBlockHtml(code, isClosed);
    }
    const language = escapeHtml(rawLang || "code");
    const normLang = rawLang.toLowerCase();
    const canPreview = isClosed && _isPreviewableCodeBlock(rawLang, code);
    const canRunPython = isClosed && _isRunnablePythonCodeBlock(rawLang);
    const previewLang = canPreview
      ? (normLang === "svg" || normLang === "xml" ? "svg" : "html")
      : "";
    const trimmed = String(code || "").trim();
    const hl = highlightCode(trimmed, rawLang);
    const codeRegion = renderScrollableCodeRegion(hl.html, {
      label: rawLang ? `Code block (${rawLang})` : "Code block",
      wrapInCode: true,
      codeClass: `language-${rawLang || "code"} font-mono-target${hl.highlighted ? " hljs" : ""}`,
    });
    const previewAttrs = canPreview
      ? ` data-previewable="true" data-preview-lang="${escapeHtml(previewLang)}"`
      : "";
    const runnableAttrs = canRunPython
      ? ' data-runnable="true" data-run-lang="python"'
      : "";
    return `<div class="code-block-wrapper"${previewAttrs}${runnableAttrs}><div class="code-block-header">${_buildCodeBlockHeaderInnerHtml(language, previewLang, canRunPython)}</div>${codeRegion}</div>`;
  }

  function _buildMdTableHeaderMeta(headers) {
    return headers.map((h) => {
      const hdr = String(h || "").toLowerCase();
      return {
        isPctCol: /(signal|usage|used|battery|health|load|progress|confidence|score)/.test(hdr),
        inverse: /(usage|used|load)/.test(hdr),
      };
    });
  }

  function _renderMdTableRowCellsHtml(escapedLine, headerMeta) {
    const cells = _splitTableCells(escapedLine);
    return cells.map((c, cIdx) => {
      const meta = headerMeta[cIdx];
      if (meta && meta.isPctCol) {
        const plainCell = String(c || "").replace(/<[^>]+>/g, "").trim();
        const pctOnly = plainCell.match(/^(\d{1,3}(?:\.\d+)?)%$/);
        if (pctOnly) {
          return `<td>${_renderColorProgressBar(parseFloat(pctOnly[1]), meta.inverse)}</td>`;
        }
      }
      return `<td>${_applyInlineMd(c)}</td>`;
    }).join("");
  }

  /**
   * Parse Markdown text into an ordered array of top-level sanitized HTML block strings.
   * Joining the returned array with "\n" produces the exact output of formatMarkdown().
   */
  function formatMarkdownBlocks(text) {
    if (!text) return [];
    // Extract fenced code blocks before escaping/block parsing
    const codeBlocks = [];
    let withPlaceholders = String(text).replace(/```([a-zA-Z0-9_\-]*)\r?\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(_buildCodeBlockHtml(lang, code, true));
      return `\n__CODE_BLOCK_${idx}__\n`;
    });
    // Extract any unclosed trailing fenced code block so fallback parses never run _applyInlineMd on code lines
    withPlaceholders = withPlaceholders.replace(/```([a-zA-Z0-9_\-]*)\r?\n([\s\S]*)$/, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(_buildCodeBlockHtml(lang, code, false));
      return `\n__CODE_BLOCK_${idx}__\n`;
    });

    // Extract display math blocks ($$...$$ and \[...\]) before escaping/block parsing
    const mathBlocks = [];
    withPlaceholders = withPlaceholders.replace(
      /(^|\r?\n)[ \t]*\$\$([\s\S]+?)\$\$[ \t]*(?=\r?\n|$)/g,
      (match, lead, expr) => {
        const rendered = _renderMathOrPlaceholder(expr, true);
        if (!rendered) return match;
        const idx = mathBlocks.length;
        mathBlocks.push(rendered);
        return `${lead}\n__MATH_BLOCK_${idx}__\n`;
      }
    );
    withPlaceholders = withPlaceholders.replace(
      /(^|\r?\n)[ \t]*\\\[([\s\S]+?)\\\][ \t]*(?=\r?\n|$)/g,
      (match, lead, expr) => {
        const rendered = _renderMathOrPlaceholder(expr, true);
        if (!rendered) return match;
        const idx = mathBlocks.length;
        mathBlocks.push(rendered);
        return `${lead}\n__MATH_BLOCK_${idx}__\n`;
      }
    );

    const lines = escapeHtml(withPlaceholders).split(/\r?\n/);
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const rawLine = lines[i];
      const trimmed = rawLine.trim();

      if (!trimmed) {
        i++;
        continue;
      }

      const cbMatch = trimmed.match(/^__CODE_BLOCK_(\d+)__$/);
      if (cbMatch) {
        out.push(codeBlocks[Number(cbMatch[1])] || "");
        i++;
        continue;
      }

      const mbMatch = trimmed.match(/^__MATH_BLOCK_(\d+)__$/);
      if (mbMatch) {
        out.push(mathBlocks[Number(mbMatch[1])] || "");
        i++;
        continue;
      }

      // Markdown Table
      if (i + 1 < lines.length && _isMdTableRow(rawLine) && _isMdTableSep(lines[i + 1])) {
        const headers = _splitTableCells(rawLine);
        const headerMeta = _buildMdTableHeaderMeta(headers);
        i += 2;
        const rows = [];
        while (i < lines.length && _isMdTableRow(lines[i])) {
          rows.push(lines[i]);
          i++;
        }
        const headerCells = headers.map((h) => _applyInlineMd(h));
        const bodyRows = rows.map((rLine) => `<tr>${_renderMdTableRowCellsHtml(rLine, headerMeta)}</tr>`);
        out.push(renderAccessibleTable(headerCells, bodyRows, {
          wrapperClass: "md-table-wrap",
          tableClass: "md-table",
          caption: "Chat data table",
          ariaLabel: "Chat data table",
        }));
        continue;
      }

      // Horizontal Rule
      if (/^[-*_]{3,}$/.test(trimmed)) {
        out.push("<hr />");
        i++;
        continue;
      }

      // Headings
      if (trimmed.startsWith("#### ")) {
        out.push(`<h4>${_applyInlineMd(trimmed.slice(5))}</h4>`);
        i++;
        continue;
      }
      if (trimmed.startsWith("### ")) {
        out.push(`<h3>${_applyInlineMd(trimmed.slice(4))}</h3>`);
        i++;
        continue;
      }
      if (trimmed.startsWith("## ")) {
        out.push(`<h2>${_applyInlineMd(trimmed.slice(3))}</h2>`);
        i++;
        continue;
      }
      if (trimmed.startsWith("# ")) {
        out.push(`<h2>${_applyInlineMd(trimmed.slice(2))}</h2>`);
        i++;
        continue;
      }

      // Blockquote
      if (trimmed.startsWith("&gt; ")) {
        const bq = [];
        while (i < lines.length && lines[i].trim().startsWith("&gt; ")) {
          bq.push(_applyInlineMd(lines[i].trim().slice(5)));
          i++;
        }
        out.push(`<blockquote>${bq.join("<br />")}</blockquote>`);
        continue;
      }

      // Unordered list
      if (/^[-*]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
          items.push(`<li>${_applyInlineMd(lines[i].trim().replace(/^[-*]\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ul class="md-list">${items.join("")}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\d+\.\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
          items.push(`<li>${_applyInlineMd(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ol class="md-list">${items.join("")}</ol>`);
        continue;
      }

      // Paragraph block (accumulate consecutive plain lines until blank or block start)
      const para = [];
      while (i < lines.length) {
        const l = lines[i].trim();
        if (
          !l ||
          /^__CODE_BLOCK_\d+__$/.test(l) ||
          /^__MATH_BLOCK_\d+__$/.test(l) ||
          /^#{1,4}\s/.test(l) ||
          /^[-*_]{3,}$/.test(l) ||
          l.startsWith("&gt; ") ||
          /^[-*]\s+/.test(l) ||
          /^\d+\.\s+/.test(l) ||
          (i + 1 < lines.length && _isMdTableRow(lines[i]) && _isMdTableSep(lines[i + 1]))
        ) {
          break;
        }
        para.push(_applyInlineMd(l));
        i++;
      }
      if (para.length) {
        out.push(`<p>${para.join("<br />")}</p>`);
      }
    }

    return out;
  }

  function formatMarkdown(text) {
    if (!text) return "";
    return formatMarkdownBlocks(text).join("\n");
  }

  /**
   * Strip any `]]>openui:scripts` blocks (HUGUR blocks dynamic script payloads, Threat T55).
   */
  function stripScriptsMarker(dsl) {
    if (!dsl) return "";
    return String(dsl).replace(_SCRIPTS_MARKER_RE, "").trim();
  }

  function hasOpenUISegments(rawText) {
    if (!rawText) return false;
    if (/```(?:openui-lang|openui)\b/i.test(rawText)) return true;
    if (!rawText.includes("```") && /^\s*root\s*=\s*(?:Card|Stack)\s*\(/m.test(rawText)) return true;
    return false;
  }

  /**
   * Split assistant text into ordered `{ type: "markdown" | "openui", content, complete }` segments.
   * Supports both fenced ```openui-lang blocks (including unclosed blocks while streaming)
   * and bare top-level `root = Card(...)` programs if the model omits fences.
   * When an optional `scanState` object is supplied during streaming, completed prefix segments
   * are reused without re-splitting from line 0.
   */
  function parseHybridSegments(rawText, isStreaming, scanState) {
    const text = String(rawText || "");
    if (!text.trim()) {
      if (scanState && typeof scanState === "object") {
        scanState.committedOffset = 0;
        scanState.committedPrefix = "";
        scanState.committedSegments = [];
      }
      return [];
    }

    // Fast path: bare openui-lang program without fences
    if (!text.includes("```") && /^\s*root\s*=\s*(?:Card|Stack)\s*\(/m.test(text)) {
      if (scanState && typeof scanState === "object") {
        scanState.committedOffset = 0;
        scanState.committedPrefix = "";
        scanState.committedSegments = [];
      }
      const m = text.match(/^\s*root\s*=\s*(?:Card|Stack)\s*\(/m);
      const idx = m ? m.index : 0;
      const prefix = text.slice(0, idx).trim();
      const dsl = stripScriptsMarker(text.slice(idx));
      const segs = [];
      if (prefix) segs.push({ type: "markdown", content: prefix, complete: true });
      if (dsl) segs.push({ type: "openui", content: dsl, complete: !isStreaming });
      return segs;
    }

    let startOffset = 0;
    let segments = [];
    if (
      scanState &&
      typeof scanState === "object" &&
      scanState.committedOffset > 0 &&
      typeof scanState.committedPrefix === "string" &&
      scanState.committedPrefix.length === scanState.committedOffset &&
      Array.isArray(scanState.committedSegments) &&
      text.startsWith(scanState.committedPrefix)
    ) {
      startOffset = scanState.committedOffset;
      segments = scanState.committedSegments.slice();
    } else if (scanState && typeof scanState === "object") {
      scanState.committedOffset = 0;
      scanState.committedPrefix = "";
      scanState.committedSegments = [];
    }

    let mdBuf = [];
    let uiBuf = [];
    let inOpenUI = false;
    let inOtherFence = false;
    let nextCommittedOffset = startOffset;
    let nextCommittedSegments = null;

    const flushMd = () => {
      const joined = mdBuf.join("\n").trim();
      mdBuf = [];
      if (joined) segments.push({ type: "markdown", content: joined, complete: true });
    };

    const flushUi = (complete) => {
      const cleaned = stripScriptsMarker(uiBuf.join("\n"));
      uiBuf = [];
      if (cleaned) segments.push({ type: "openui", content: cleaned, complete: !!complete });
    };

    let pos = startOffset;
    const len = text.length;
    while (pos < len) {
      const nlIdx = text.indexOf("\n", pos);
      const hasNewline = nlIdx !== -1;
      const lineEnd = hasNewline ? nlIdx + 1 : len;
      const rawEnd = hasNewline && nlIdx > pos && text.charCodeAt(nlIdx - 1) === 13
        ? nlIdx - 1
        : (hasNewline ? nlIdx : len);
      const line = text.slice(pos, rawEnd);
      const trimmed = line.trim();

      if (inOpenUI) {
        if (_FENCE_CLOSE.test(trimmed)) {
          inOpenUI = false;
          flushUi(true);
          if (scanState && typeof scanState === "object" && (hasNewline || !isStreaming)) {
            nextCommittedOffset = lineEnd;
            nextCommittedSegments = segments.slice();
          }
        } else {
          uiBuf.push(line);
        }
        pos = lineEnd;
        continue;
      }

      if (inOtherFence) {
        mdBuf.push(line);
        if (_FENCE_CLOSE.test(trimmed)) {
          inOtherFence = false;
        }
        pos = lineEnd;
        continue;
      }

      if (_OPENUI_FENCE_START.test(trimmed)) {
        flushMd();
        if (scanState && typeof scanState === "object" && hasNewline) {
          nextCommittedOffset = pos;
          nextCommittedSegments = segments.slice();
        }
        inOpenUI = true;
        pos = lineEnd;
        continue;
      }

      if (trimmed.startsWith("```")) {
        inOtherFence = true;
        mdBuf.push(line);
        pos = lineEnd;
        continue;
      }

      mdBuf.push(line);
      pos = lineEnd;
    }

    if (inOpenUI) {
      flushUi(!isStreaming);
    } else {
      flushMd();
    }

    if (scanState && typeof scanState === "object" && nextCommittedSegments && nextCommittedOffset > startOffset) {
      scanState.committedOffset = nextCommittedOffset;
      scanState.committedPrefix = text.slice(0, nextCommittedOffset);
      scanState.committedSegments = nextCommittedSegments;
    }

    return segments;
  }

  /**
   * Parse a streaming assistant payload into either plain Markdown blocks or
   * hybrid segments (each Markdown segment pre-parsed into sanitized HTML blocks).
   */
  function parseStreamingPayload(rawText, isStreaming) {
    const raw = String(rawText || "");
    if (!hasOpenUISegments(raw)) {
      return {
        hasOpenUI: false,
        blocks: formatMarkdownBlocks(raw),
        segments: [],
      };
    }

    const rawSegments = parseHybridSegments(raw, !!isStreaming);
    if (!rawSegments.length) {
      return {
        hasOpenUI: false,
        blocks: formatMarkdownBlocks(raw),
        segments: [],
      };
    }

    const segments = rawSegments.map((seg) => {
      if (seg.type === "markdown") {
        return {
          type: "markdown",
          content: seg.content,
          complete: !!seg.complete,
          blocks: formatMarkdownBlocks(seg.content),
        };
      }
      return {
        type: "openui",
        content: seg.content,
        complete: !!seg.complete,
      };
    });

    return {
      hasOpenUI: segments.some((s) => s.type === "openui"),
      blocks: [],
      segments,
    };
  }

  /**
   * Create a latest-wins Web Worker client with per-taskId single in-flight queueing,
   * monotonic generation IDs, stale-response dropping, and transparent synchronous fallback.
   */
  function createStreamingParseClient(opts = {}) {
    const workerUrl = opts.workerUrl || "markdown_worker.js";
    const createWorker =
      typeof opts.createWorker === "function"
        ? opts.createWorker
        : () => {
            if (typeof Worker === "undefined") return null;
            return new Worker(workerUrl);
          };

    let worker = null;
    let workerUnavailable = false;
    let nextGen = 0;
    const jobStates = new Map();

    function _getOrCreateState(taskId) {
      const key = String(taskId || "__default__");
      let st = jobStates.get(key);
      if (!st) {
        st = {
          minValidGen: 0,
          lastAppliedGen: 0,
          inFlight: null,
          pending: null,
          chunkInFlight: null,
          chunkQueue: [],
        };
        jobStates.set(key, st);
      }
      return st;
    }

    function _fallbackSyncAll() {
      for (const [taskId, st] of jobStates.entries()) {
        const latest = st.pending || st.inFlight;
        st.inFlight = null;
        st.pending = null;
        if (latest && latest.gen >= st.minValidGen && latest.gen > st.lastAppliedGen) {
          st.lastAppliedGen = latest.gen;
          const result = parseStreamingPayload(latest.text, latest.isStreaming);
          if (typeof latest.onResult === "function") {
            latest.onResult(result, { taskId, gen: latest.gen, fallback: true });
          }
        }

        const pendingChunks = [];
        if (st.chunkInFlight) pendingChunks.push(st.chunkInFlight);
        if (st.chunkQueue.length) pendingChunks.push(...st.chunkQueue);
        st.chunkInFlight = null;
        st.chunkQueue = [];
        for (const chunkReq of pendingChunks) {
          if (!chunkReq || chunkReq.gen < st.minValidGen) continue;
          const html = formatMarkdown(chunkReq.text);
          if (typeof chunkReq.onResult === "function") {
            chunkReq.onResult(html, { taskId, gen: chunkReq.gen, fallback: true });
          }
        }
      }
    }

    function _disableWorker() {
      workerUnavailable = true;
      if (worker) {
        try {
          worker.terminate();
        } catch (_) {}
        worker = null;
      }
      _fallbackSyncAll();
    }

    function _dispatchNext(taskId, st) {
      if (!st || st.inFlight || !st.pending) return;
      const req = st.pending;
      st.pending = null;
      if (req.gen < st.minValidGen) return;
      st.inFlight = req;
      try {
        worker.postMessage({
          type: "parse",
          taskId,
          gen: req.gen,
          text: req.text,
          isStreaming: !!req.isStreaming,
        });
      } catch (_) {
        st.inFlight = null;
        st.pending = req;
        _disableWorker();
      }
    }

    function _dispatchNextChunk(taskId, st) {
      if (!st || st.chunkInFlight || !st.chunkQueue.length) return;
      while (st.chunkQueue.length) {
        const req = st.chunkQueue.shift();
        if (!req || req.gen < st.minValidGen) continue;
        st.chunkInFlight = req;
        try {
          worker.postMessage({
            type: "parse_chunk",
            taskId,
            gen: req.gen,
            text: req.text,
          });
        } catch (_) {
          st.chunkInFlight = null;
          st.chunkQueue.unshift(req);
          _disableWorker();
        }
        return;
      }
    }

    function _handleWorkerMessage(ev) {
      const msg = ev && ev.data ? ev.data : null;
      if (!msg || typeof msg !== "object") return;
      const taskId = String(msg.taskId || "__default__");
      const gen = Number(msg.gen || 0);
      const st = jobStates.get(taskId);
      if (!st) return;

      if (msg.type === "parsed_chunk" || (msg.type === "error" && st.chunkInFlight && st.chunkInFlight.gen === gen)) {
        const matchedChunk = st.chunkInFlight && st.chunkInFlight.gen === gen ? st.chunkInFlight : null;
        if (matchedChunk) {
          st.chunkInFlight = null;
        }
        if (matchedChunk && gen >= st.minValidGen) {
          if (msg.type === "parsed_chunk") {
            const html = typeof msg.html === "string" ? msg.html : "";
            if (typeof matchedChunk.onResult === "function") {
              matchedChunk.onResult(html, { taskId, gen, fallback: false });
            }
          } else {
            const fallbackHtml = formatMarkdown(matchedChunk.text);
            if (typeof matchedChunk.onResult === "function") {
              matchedChunk.onResult(fallbackHtml, { taskId, gen, fallback: true });
            }
          }
        }
        if (jobStates.get(taskId) === st && !workerUnavailable && worker) {
          _dispatchNextChunk(taskId, st);
        }
        return;
      }

      const matchedInFlight = st.inFlight && st.inFlight.gen === gen ? st.inFlight : null;
      if (matchedInFlight) {
        st.inFlight = null;
      }

      if (msg.type === "parsed" && matchedInFlight && gen >= st.minValidGen && gen > st.lastAppliedGen) {
        st.lastAppliedGen = gen;
        if (typeof matchedInFlight.onResult === "function") {
          matchedInFlight.onResult(msg.result, { taskId, gen, fallback: false });
        }
      } else if (msg.type === "error" && matchedInFlight && gen >= st.minValidGen && gen > st.lastAppliedGen) {
        st.lastAppliedGen = gen;
        const fallbackResult = parseStreamingPayload(matchedInFlight.text, matchedInFlight.isStreaming);
        if (typeof matchedInFlight.onResult === "function") {
          matchedInFlight.onResult(fallbackResult, { taskId, gen, fallback: true });
        }
      }

      // Immediately dispatch queued latest-wins snapshot if still valid
      if (jobStates.get(taskId) === st && !workerUnavailable && worker) {
        _dispatchNext(taskId, st);
      }
    }

    function _ensureWorker() {
      if (workerUnavailable) return false;
      if (worker) return true;
      try {
        const w = createWorker();
        if (!w || typeof w.postMessage !== "function") {
          workerUnavailable = true;
          return false;
        }
        w.onmessage = _handleWorkerMessage;
        w.onerror = () => {
          _disableWorker();
        };
        worker = w;
        return true;
      } catch (_) {
        workerUnavailable = true;
        worker = null;
        return false;
      }
    }

    return {
      isUsingWorker() {
        return !workerUnavailable && !!worker;
      },

      canUseWorker() {
        if (workerUnavailable) return false;
        if (worker) return true;
        return typeof opts.createWorker === "function" || typeof Worker !== "undefined";
      },

      requestParse(taskId, text, isStreaming, onResult) {
        const key = String(taskId || "__default__");
        const st = _getOrCreateState(key);
        const gen = ++nextGen;
        const req = {
          gen,
          text: String(text || ""),
          isStreaming: !!isStreaming,
          onResult,
        };

        if (!_ensureWorker()) {
          st.inFlight = null;
          st.pending = null;
          st.lastAppliedGen = gen;
          const result = parseStreamingPayload(req.text, req.isStreaming);
          if (typeof onResult === "function") {
            onResult(result, { taskId: key, gen, fallback: true });
          }
          return gen;
        }

        if (!st.inFlight) {
          st.pending = req;
          _dispatchNext(key, st);
        } else {
          // Latest-wins coalescing: keep at most one queued request per active job
          st.pending = req;
        }
        return gen;
      },

      requestChunkParse(taskId, text, onResult) {
        const key = String(taskId || "__default__");
        const st = _getOrCreateState(key);
        const gen = ++nextGen;
        const req = {
          gen,
          text: String(text || ""),
          onResult,
        };

        if (!_ensureWorker()) {
          const html = formatMarkdown(req.text);
          if (typeof onResult === "function") {
            onResult(html, { taskId: key, gen, fallback: true });
          }
          return gen;
        }

        st.chunkQueue.push(req);
        if (!st.chunkInFlight) {
          _dispatchNextChunk(key, st);
        }
        return gen;
      },

      invalidate(taskId) {
        const key = String(taskId || "__default__");
        const st = jobStates.get(key);
        if (!st) return;
        st.minValidGen = ++nextGen;
        st.inFlight = null;
        st.pending = null;
        st.chunkInFlight = null;
        st.chunkQueue = [];
      },

      cancel(taskId) {
        const key = String(taskId || "__default__");
        ++nextGen;
        jobStates.delete(key);
      },

      invalidateAll() {
        const barrier = ++nextGen;
        for (const st of jobStates.values()) {
          st.minValidGen = barrier;
          st.inFlight = null;
          st.pending = null;
          st.chunkInFlight = null;
          st.chunkQueue = [];
        }
      },

      dispose() {
        ++nextGen;
        jobStates.clear();
        if (worker) {
          try {
            worker.terminate();
          } catch (_) {}
          worker = null;
        }
      },
    };
  }

  function parseMarkdownChunk(rawText) {
    return formatMarkdown(rawText);
  }

  const Core = {
    sanitizeUrl,
    escapeHtml,
    _renderColorProgressBar,
    _applyInlineMd,
    _isMdTableRow,
    _isMdTableSep,
    _splitTableCells,
    renderScrollableCodeRegion,
    renderAccessibleTable,
    _isRunnablePythonCodeBlock,
    _buildCodeBlockHeaderInnerHtml,
    _buildMermaidBlockHtml,
    _buildCodeBlockHtml,
    highlightCode,
    renderMath,
    hasRenderableMath,
    _buildMdTableHeaderMeta,
    _renderMdTableRowCellsHtml,
    formatMarkdownBlocks,
    formatMarkdown,
    parseMarkdownChunk,
    stripScriptsMarker,
    hasOpenUISegments,
    parseHybridSegments,
    parseStreamingPayload,
    createStreamingParseClient,
  };

  global.HugurMarkdownCore = Core;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = Core;
  }
})(typeof self !== "undefined" ? self : typeof window !== "undefined" ? window : globalThis);
