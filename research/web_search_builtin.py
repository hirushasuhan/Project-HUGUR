"""Built-in DuckDuckGo search, independent of provider orchestration."""

from __future__ import annotations

import html
import logging
import re
import urllib.parse
import urllib.request

from research import net_guard

_diagnostic_log = logging.getLogger(__name__)

USER_AGENT = "PAIAssistantApp/1.1 (Interactive AI Assistant; Windows x64; contact: pai-dev@localdomain.org)"


def _clean_html_text(text: str) -> str:
    """Clean HTML tags and unescape all named & numeric HTML entities (e.g. &#x27;)."""
    if not text:
        return ""
    s = re.sub(r"<[^<]+?>", "", text)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def search_duckduckgo_lite(
    query: str,
    max_results: int = 5,
    timeout: float = 6.0,
    *,
    open_url=net_guard.guarded_urlopen,
    read_response=net_guard.read_bounded,
) -> list[dict[str, str]]:
    """Performs live web search using DuckDuckGo Lite to retrieve real, current web snippets."""
    if not net_guard.is_internet_enabled():
        return []
    url = "https://lite.duckduckgo.com/lite/"
    data = urllib.parse.urlencode({"q": query}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    results = []
    try:
        with open_url(req, timeout=timeout, allow_private=False) as resp:
            raw_ddg, _ = read_response(resp, max_bytes=1024 * 1024)
            ddg_html = raw_ddg.decode("utf-8", errors="ignore")
            links = re.findall(
                r"<a\b(?=[^>]*class=['\"]result-link['\"])(?=[^>]*href=['\"]([^'\"]+)['\"])[^>]*>([\s\S]*?)</a>",
                ddg_html,
            )
            snippets = re.findall(
                r"<td[^>]+class=['\"]result-snippet['\"][^>]*>([\s\S]*?)</td>", ddg_html
            )

            for i in range(min(len(links), len(snippets))):
                raw_href, raw_title = links[i]
                raw_snippet = snippets[i]
                clean_url = raw_href
                if "uddg=" in raw_href:
                    m = re.search(r"uddg=([^&]+)", raw_href)
                    if m:
                        clean_url = urllib.parse.unquote(m.group(1))
                if not clean_url.lower().startswith(("http://", "https://")):
                    continue

                clean_title = _clean_html_text(raw_title)
                clean_snippet = _clean_html_text(raw_snippet)

                if clean_title and clean_snippet:
                    results.append(
                        {
                            "title": clean_title,
                            "url": clean_url,
                            "snippet": clean_snippet,
                            "source": "Live Web Search",
                        }
                    )
                if len(results) >= max_results:
                    break
    except Exception:
        _diagnostic_log.debug(
            "Optional operation unavailable in search_duckduckgo_lite"
        )
    return results
