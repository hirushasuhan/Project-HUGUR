/**
 * HUGUR Studio Shared HTML Content-Security-Policy (CSP) Meta Sanitizer
 *
 * Pure, dependency-free computation module usable from:
 * - Main UI thread (via <script src="csp_sanitizer.js">)
 * - VM / browser preview hosts (via global.HugurCspSanitizer)
 * - Node.js test harnesses (via CommonJS module.exports)
 *
 * Defense-in-depth HTML sanitization for sandboxed srcdoc iframes (T50, T128):
 * strips untrusted Content-Security-Policy / Content-Security-Policy-Report-Only
 * meta tags and prepends the normalized host CSP policy via DOMParser with a
 * comment- and raw-text-aware HTML tokenizer fallback.
 */
(function (global) {
  "use strict";

  function normalizeCspHeader(cspHeader, defaultPolicy) {
    const fallback = typeof defaultPolicy === "string" ? defaultPolicy : "";
    if (typeof cspHeader !== "string") return fallback;
    if (Array.from(cspHeader).some((ch) => { const c = ch.charCodeAt(0); return c <= 0x1f || c === 0x7f; })) return fallback;
    const trimmed = cspHeader.trim();
    if (!trimmed) return fallback;
    return trimmed;
  }

  function decodeHtmlAttrEntities(value) {
    return String(value || "")
      .replace(/&#x([0-9a-f]+);?/gi, (_, hex) => {
        const code = parseInt(hex, 16);
        return Number.isFinite(code) && code > 0 && code <= 0x10ffff
          ? String.fromCodePoint(code)
          : "";
      })
      .replace(/&#([0-9]+);?/g, (_, dec) => {
        const code = parseInt(dec, 10);
        return Number.isFinite(code) && code > 0 && code <= 0x10ffff
          ? String.fromCodePoint(code)
          : "";
      })
      .replace(/&amp;/gi, "&")
      .replace(/&quot;/gi, '"')
      .replace(/&apos;|&#39;/gi, "'")
      .replace(/&lt;/gi, "<")
      .replace(/&gt;/gi, ">");
  }

  function isCspMetaTag(attrSegment) {
    const s = String(attrSegment || "");
    const len = s.length;
    let idx = 0;
    while (idx < len) {
      while (idx < len && /[\s/]/.test(s[idx])) idx += 1;
      if (idx >= len) break;
      const nameStart = idx;
      while (idx < len && !/[\s=/>]/.test(s[idx])) idx += 1;
      const attrName = s.slice(nameStart, idx).toLowerCase();
      while (idx < len && /\s/.test(s[idx])) idx += 1;
      let attrVal = "";
      if (idx < len && s[idx] === "=") {
        idx += 1;
        while (idx < len && /\s/.test(s[idx])) idx += 1;
        if (idx < len && (s[idx] === '"' || s[idx] === "'")) {
          const quote = s[idx];
          idx += 1;
          const valStart = idx;
          while (idx < len && s[idx] !== quote) idx += 1;
          attrVal = s.slice(valStart, idx);
          if (idx < len && s[idx] === quote) idx += 1;
        } else {
          const valStart = idx;
          while (idx < len && !/[\s>]/.test(s[idx])) idx += 1;
          attrVal = s.slice(valStart, idx);
        }
      }
      if (attrName === "http-equiv") {
        const decoded = decodeHtmlAttrEntities(attrVal).trim().toLowerCase();
        if (
          decoded === "content-security-policy" ||
          decoded === "content-security-policy-report-only" ||
          decoded.includes("content-security-policy")
        ) {
          return true;
        }
      }
    }
    return false;
  }

  function injectCspMetaTokenizer(htmlStr, policy) {
    const src = String(htmlStr || "");
    const len = src.length;
    const rawTextTags = new Set([
      "script",
      "style",
      "title",
      "textarea",
      "noscript",
      "xmp",
      "iframe",
      "noembed",
      "noframes",
    ]);
    const inertContainerTags = new Set(["template", "svg", "math"]);
    const removeSpans = [];
    let inertDepth = 0;
    let firstHeadEnd = null;
    let firstHtmlEnd = null;
    let firstDoctypeEnd = null;

    let i = 0;
    while (i < len) {
      const lt = src.indexOf("<", i);
      if (lt === -1) break;
      i = lt;

      // Skip HTML comments (including abrupt <!--> / <!---> and unclosed comments)
      if (src.startsWith("<!--", i)) {
        if (src.startsWith("<!-->", i)) {
          i += 5;
        } else if (src.startsWith("<!--->", i)) {
          i += 6;
        } else {
          const endComment = src.indexOf("-->", i + 4);
          i = endComment === -1 ? len : endComment + 3;
        }
        continue;
      }

      // Handle <!DOCTYPE ...> and other declarations / processing instructions
      if (src[i + 1] === "!" || src[i + 1] === "?") {
        const isDoctype = /^<!doctype(?:\s|>)/i.test(src.slice(i, i + 10));
        let j = i + 2;
        let quote = null;
        while (j < len) {
          const ch = src[j];
          if (quote) {
            if (ch === quote) quote = null;
          } else if (ch === '"' || ch === "'") {
            quote = ch;
          } else if (ch === ">") {
            j += 1;
            break;
          }
          j += 1;
        }
        if (isDoctype && firstDoctypeEnd === null && j <= len && src[j - 1] === ">") {
          firstDoctypeEnd = j;
        }
        i = j;
        continue;
      }

      // Handle closing tags (track inert/foreign container nesting)
      if (src[i + 1] === "/") {
        const closeMatch = /^<\/([A-Za-z][A-Za-z0-9:-]*)/.exec(src.slice(i, i + 64));
        if (closeMatch && inertContainerTags.has(closeMatch[1].toLowerCase()) && inertDepth > 0) {
          inertDepth -= 1;
        }
        const gt = src.indexOf(">", i + 2);
        i = gt === -1 ? len : gt + 1;
        continue;
      }

      // Match opening / self-closing tag name
      const nameMatch = /^<([A-Za-z][A-Za-z0-9:-]*)/.exec(src.slice(i, i + 64));
      if (!nameMatch) {
        i += 1;
        continue;
      }
      const rawTagName = nameMatch[1];
      const tagName = rawTagName.toLowerCase();
      const attrStart = i + 1 + rawTagName.length;
      if (attrStart < len && !/[\s/>]/.test(src[attrStart])) {
        i += 1;
        continue;
      }

      // Scan to closing '>' while respecting quoted attribute values
      let j = attrStart;
      let quote = null;
      let foundGt = false;
      while (j < len) {
        const ch = src[j];
        if (quote) {
          if (ch === quote) quote = null;
        } else if (ch === '"' || ch === "'") {
          quote = ch;
        } else if (ch === ">") {
          j += 1;
          foundGt = true;
          break;
        }
        j += 1;
      }
      if (!foundGt) break;

      const selfClosing = src.slice(attrStart, j - 1).trimEnd().endsWith("/");

      if (rawTextTags.has(tagName)) {
        i = j;
        if (!selfClosing) {
          const closeRe = new RegExp("</" + tagName + "(?:[\\s/>])", "i");
          const closeMatch = closeRe.exec(src.slice(i));
          if (!closeMatch) {
            i = len;
          } else {
            const closeGt = src.indexOf(">", i + closeMatch.index + 2 + tagName.length);
            i = closeGt === -1 ? len : closeGt + 1;
          }
        }
        continue;
      }

      if (inertContainerTags.has(tagName)) {
        if (!selfClosing) {
          inertDepth += 1;
        }
        i = j;
        continue;
      }

      if (inertDepth > 0) {
        i = j;
        continue;
      }

      if (tagName === "meta") {
        const attrSegment = src.slice(attrStart, j - 1);
        if (isCspMetaTag(attrSegment)) {
          removeSpans.push([i, j]);
        }
      } else if (tagName === "head" && firstHeadEnd === null) {
        firstHeadEnd = j;
      } else if (tagName === "html" && firstHtmlEnd === null) {
        firstHtmlEnd = j;
      }
      i = j;
    }

    const escaped = String(policy || "")
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
    const metaTag = `<meta http-equiv="Content-Security-Policy" content="${escaped}">`;

    let insertPos = 0;
    let insertText = metaTag;
    if (firstHeadEnd !== null) {
      insertPos = firstHeadEnd;
      insertText = metaTag;
    } else if (firstHtmlEnd !== null) {
      insertPos = firstHtmlEnd;
      insertText = "<head>" + metaTag + "</head>";
    } else if (firstDoctypeEnd !== null) {
      insertPos = firstDoctypeEnd;
      insertText = "<head>" + metaTag + "</head>";
    }

    const parts = [];
    let cursor = 0;
    let inserted = false;
    for (const [start, end] of removeSpans) {
      if (start < cursor) continue;
      if (!inserted && insertPos <= start) {
        parts.push(src.slice(cursor, insertPos));
        parts.push(insertText);
        parts.push(src.slice(insertPos, start));
        inserted = true;
      } else {
        parts.push(src.slice(cursor, start));
      }
      cursor = end;
    }
    if (!inserted) {
      parts.push(src.slice(cursor, insertPos));
      parts.push(insertText);
      parts.push(src.slice(insertPos));
    } else {
      parts.push(src.slice(cursor));
    }
    return parts.join("");
  }

  function injectCspMeta(rawHtml, cspHeader, defaultPolicy) {
    const htmlStr = String(rawHtml || "");
    const policy = normalizeCspHeader(cspHeader, defaultPolicy);

    if (typeof global.DOMParser === "function") {
      try {
        const parser = new global.DOMParser();
        const doc = parser.parseFromString(htmlStr, "text/html");
        if (doc && doc.documentElement) {
          const metas = Array.from(doc.querySelectorAll("meta[http-equiv]"));
          for (const meta of metas) {
            const equiv = String(meta.getAttribute("http-equiv") || "").trim().toLowerCase();
            if (
              equiv === "content-security-policy" ||
              equiv === "content-security-policy-report-only" ||
              equiv.includes("content-security-policy")
            ) {
              meta.remove();
            }
          }
          let head = doc.head;
          if (!head) {
            head = doc.createElement("head");
            doc.documentElement.insertBefore(head, doc.documentElement.firstChild);
          }
          const hostMeta = doc.createElement("meta");
          hostMeta.setAttribute("http-equiv", "Content-Security-Policy");
          hostMeta.setAttribute("content", policy);
          head.insertBefore(hostMeta, head.firstChild);
          const doctypePrefix =
            doc.doctype && doc.doctype.name ? "<!DOCTYPE " + doc.doctype.name + ">\n" : "";
          return doctypePrefix + doc.documentElement.outerHTML;
        }
      } catch {
        // Fall through to tokenizer
      }
    }

    return injectCspMetaTokenizer(htmlStr, policy);
  }

  const Sanitizer = {
    normalizeCspHeader,
    decodeHtmlAttrEntities,
    isCspMetaTag,
    injectCspMetaTokenizer,
    injectCspMeta,
  };

  global.HugurCspSanitizer = Sanitizer;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = Sanitizer;
  }
})(typeof self !== "undefined" ? self : typeof window !== "undefined" ? window : globalThis);
