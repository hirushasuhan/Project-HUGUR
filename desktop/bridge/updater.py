# ruff: noqa: E402
"""Cryptographically verified desktop update manager (ADR-005)."""

from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .chat_pipeline import (
    _MAX_UPDATE_ZIP_BYTES,
    _TRUSTED_UPDATE_RELEASE_HOSTS,
    GITHUB_REPO_NAME,
    GITHUB_REPO_OWNER,
    PAI_CURRENT_VERSION,
    _apu_find_trust_root,
    _apu_validate_zip_safety,
    _defang_release_text,
    _extract_update_zip_bounded,
    _is_version_newer,
    _parse_semver_tuple,
    _resolve_active_release_dir_from_pointer,
    _resolve_install_root_for_releases,
    _semver_sort_key,
    _strip_v_prefix,
    _validate_strict_semver,
    get_pai_version,
)
from .events import _bridge_event_bus
from .lazy import _LazySingletonProxy, append_log, is_internet_enabled, no_window_kwargs
from .logging_store import _log
from .state import runtime_state
from .system_service import (
    _build_update_verification_snapshot,
    _default_update_verification,
)


class _PinnedReleaseRedirectHandler(urllib.request.HTTPRedirectHandler):
    """HTTP redirect handler that enforces trusted HTTPS release host checks on every redirect hop."""

    def __init__(self, validator):
        super().__init__()
        self._validator = validator

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        self._validator(resolved, label="update redirect URL")
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            orig_parsed = urllib.parse.urlparse(req.full_url)
            new_parsed = urllib.parse.urlparse(resolved)
            if (orig_parsed.scheme.lower(), orig_parsed.netloc.lower()) != (
                new_parsed.scheme.lower(),
                new_parsed.netloc.lower(),
            ):
                for hdr in ("Authorization", "Proxy-Authorization", "Cookie"):
                    new_req.remove_header(hdr)
        return new_req


class PAIUpdateManager:
    """Manages update discovery, background downloads, cryptographic staging, and rollback."""

    def __init__(
        self,
        current_version: str = PAI_CURRENT_VERSION,
        owner: str = GITHUB_REPO_OWNER,
        repo: str = GITHUB_REPO_NAME,
    ):
        self.current_version = get_pai_version()
        self.owner = os.environ.get("HUGUR_GITHUB_OWNER") or os.environ.get(
            "PAI_GITHUB_OWNER", owner
        )
        self.repo = os.environ.get("HUGUR_GITHUB_REPO") or os.environ.get(
            "PAI_GITHUB_REPO", repo
        )
        self.lock = threading.Lock()
        self.last_checked_time: float | None = None
        self.cached_update_info: dict[str, Any] | None = None
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._cancel_flag = threading.Event()
        self._active_pkg_path: str | None = None
        self.download_state = {
            "status": "idle",  # "idle", "checking", "downloading", "paused", "verifying", "ready", "error"
            "percentage": 0,
            "bytes_downloaded": 0,
            "total_bytes": 0,
            "speed_mbps": 0.0,
            "error_message": None,
            "target_version": None,
            "release_name": None,
            "release_notes": None,
            "staged_path": None,
            "is_simulated": False,
            "verification": _default_update_verification(),
            "verification_mode": "unverified",  # "ed25519_verified", "sha256_only", "simulated", "unverified"
        }
        self._download_thread: threading.Thread | None = None

    def get_status(self) -> dict[str, Any]:
        self.current_version = get_pai_version()
        with self.lock:
            state = dict(self.download_state)
            raw_verif = state.get("verification")
            verif = (
                dict(raw_verif)
                if isinstance(raw_verif, dict)
                else _default_update_verification()
            )
            state["verification"] = verif
            cached = dict(self.cached_update_info) if self.cached_update_info else None
            return {
                "success": True,
                "current_version": self.current_version,
                "download_state": state,
                "verification": verif,
                "cached_update": cached,
                "last_checked_time": self.last_checked_time,
            }

    def _publish_update_event(self) -> None:
        try:
            _bridge_event_bus.publish("update", self.get_status())
        except Exception:
            _log.debug("PAIUpdateManager._publish_update_event failed", exc_info=True)

    def _validate_update_url(self, target_url: str) -> None:
        try:
            from research.net_guard import validate_url as _ng_validate_url
        except ImportError:
            from net_guard import validate_url as _ng_validate_url
        _ng_validate_url(target_url)

    def _build_update_opener(self) -> urllib.request.OpenerDirector:
        try:
            from research.net_guard import build_safe_opener as _ng_build_safe_opener
        except ImportError:
            from net_guard import build_safe_opener as _ng_build_safe_opener
        return _ng_build_safe_opener(allow_private=False)

    def _validate_trusted_release_url(
        self, target_url: str, label: str = "update URL"
    ) -> urllib.parse.ParseResult:
        """Require HTTPS on an allowlisted release host and pass net_guard SSRF validation."""
        if not isinstance(target_url, str) or not target_url.strip():
            raise ValueError(f"Missing {label}")
        parsed = urllib.parse.urlparse(target_url)
        if parsed.scheme.lower() != "https":
            raise ValueError(
                f"Non-HTTPS {label} rejected: {parsed.scheme or 'missing'}"
            )
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(f"Credentials in {label} rejected")
        if parsed.port not in (None, 443):
            raise ValueError(f"Non-standard port in {label} rejected: {parsed.port}")
        host = (parsed.hostname or "").lower().rstrip(".")
        if host not in _TRUSTED_UPDATE_RELEASE_HOSTS:
            raise ValueError(f"Untrusted {label} host rejected: {host or 'missing'}")
        self._validate_update_url(target_url)
        return parsed

    def _open_trusted_release_url(
        self, req: urllib.request.Request, timeout: float = 10.0
    ):
        """Open a release URL while enforcing HTTPS host pinning on initial URL and all redirect hops."""
        self._validate_trusted_release_url(req.full_url)
        opener = urllib.request.build_opener(
            _PinnedReleaseRedirectHandler(self._validate_trusted_release_url)
        )
        return opener.open(req, timeout=timeout)

    def _resolve_install_dir(self) -> Path:
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            hugur_prog = Path(local_app) / "Programs" / "HUGUR"
            pai_prog = Path(local_app) / "Programs" / "PAI"
            if hugur_prog.is_dir():
                return hugur_prog
            if pai_prog.is_dir():
                return pai_prog
            return hugur_prog
        return Path(__file__).resolve().parent.parent.parent

    def _find_trust_root(self, pai_dir: Path) -> Path | None:
        return _apu_find_trust_root(pai_dir)

    def _validate_zip_safety(self, zf) -> None:
        _apu_validate_zip_safety(zf)

    def _verify_staged_release_signature(
        self,
        pkg_path: str,
        manifest_local_path: str | None,
        sig_local_path: str | None,
    ) -> None:
        """Require manifest.json + manifest.sig (external or embedded) and verify Ed25519 against trust.json."""
        import zipfile as _zipfile

        with _zipfile.ZipFile(pkg_path, "r") as zf_probe:
            self._validate_zip_safety(zf_probe)
            members = set(zf_probe.namelist())

        has_sig = bool(sig_local_path and os.path.isfile(sig_local_path)) or (
            "manifest.sig" in members
        )
        has_manifest = bool(
            manifest_local_path and os.path.isfile(manifest_local_path)
        ) or ("manifest.json" in members)
        if not has_manifest:
            raise ValueError("Update rejected: missing manifest.json")
        if not has_sig:
            raise ValueError("Update rejected: missing manifest.sig Ed25519 signature")

        pai_dir = self._resolve_install_dir()
        trust_root = self._find_trust_root(pai_dir)
        if not trust_root:
            raise ValueError("Update rejected: trust.json trust root not found")

        try:
            from research.updater import Updater as _Updater
        except ImportError:
            from updater import Updater as _Updater

        updater = _Updater(str(trust_root), str(pai_dir), product="pai-desktop")
        with tempfile.TemporaryDirectory(prefix="pai_verify_") as verify_tmp:
            with _zipfile.ZipFile(pkg_path, "r") as zf:
                self._validate_zip_safety(zf)
                _extract_update_zip_bounded(
                    zf, Path(verify_tmp), max_bytes=_MAX_UPDATE_ZIP_BYTES
                )
            if (
                sig_local_path
                and os.path.isfile(sig_local_path)
                and not (Path(verify_tmp) / "manifest.sig").is_file()
            ):
                shutil.copy2(sig_local_path, Path(verify_tmp) / "manifest.sig")
            if (
                manifest_local_path
                and os.path.isfile(manifest_local_path)
                and not (Path(verify_tmp) / "manifest.json").is_file()
            ):
                shutil.copy2(manifest_local_path, Path(verify_tmp) / "manifest.json")
            updater.verify_release(verify_tmp, check_rollback=True)

    def _fetch_github_releases_atom_fallback(
        self, channel: str, max_bytes: int = 2 * 1024 * 1024
    ) -> list[dict[str, Any]]:
        """Rate-limit-free fallback reading public GitHub Atom feed & expanded_assets HTML (T28 hardened)."""
        atom_url = f"https://github.com/{self.owner}/{self.repo}/releases.atom"
        self._validate_update_url(atom_url)
        headers = {
            "User-Agent": f"HUGUR-Studio-Updater/{self.current_version}",
            "Accept": "application/atom+xml,application/xml,text/xml",
        }
        req = urllib.request.Request(atom_url, headers=headers)
        with self._build_update_opener().open(req, timeout=8.0) as resp:
            raw_xml = resp.read(max_bytes + 1)
        if len(raw_xml) > max_bytes:
            raise ValueError("GitHub Atom release feed exceeded 2 MiB safety limit.")
        from research.safe_xml import safe_fromstring as _safe_xml_fromstring

        root = _safe_xml_fromstring(raw_xml, max_bytes=max_bytes)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        expected_dl_prefix = f"/{self.owner}/{self.repo}/releases/download/"
        results: list[dict[str, Any]] = []

        for entry in root.findall("a:entry", ns)[:25]:
            eid = entry.findtext("a:id", default="", namespaces=ns)
            link_el = entry.find("a:link", ns)
            html_url = (
                link_el.attrib.get("href", "") if link_el is not None else ""
            ).strip()
            raw_tag = ""
            if "/releases/tag/" in html_url:
                raw_tag = html_url.rsplit("/releases/tag/", 1)[-1].split("?")[0].strip()
            elif "/" in eid:
                raw_tag = eid.rsplit("/", 1)[-1].strip()
            if not raw_tag or not re.fullmatch(r"[A-Za-z0-9vV._-]+", raw_tag):
                continue

            ver_tag = _strip_v_prefix(raw_tag)
            is_pre = bool(
                re.search(r"-(?:beta|alpha|rc|dev|preview)\b", ver_tag, re.IGNORECASE)
            )
            if channel == "stable" and is_pre:
                continue

            title = _defang_release_text(
                entry.findtext("a:title", default="", namespaces=ns)
            )
            updated = entry.findtext("a:updated", default="", namespaces=ns)
            content_raw = entry.findtext("a:content", default="", namespaces=ns)
            notes = _defang_release_text(content_raw)[:4000]
            if not html_url.startswith(
                f"https://github.com/{self.owner}/{self.repo}/releases/"
            ):
                html_url = f"https://github.com/{self.owner}/{self.repo}/releases/tag/{raw_tag}"

            results.append(
                {
                    "tag_name": raw_tag,
                    "name": title or f"Release v{ver_tag}",
                    "body": notes or f"HUGUR Studio {raw_tag}",
                    "published_at": updated,
                    "html_url": html_url,
                    "prerelease": is_pre,
                    "draft": False,
                    "assets": [],
                    "_dl_prefix": expected_dl_prefix,
                }
            )

        results.sort(
            key=lambda rel: _semver_sort_key(
                _strip_v_prefix(str(rel.get("tag_name", "")))
            ),
            reverse=True,
        )
        # Fetch expanded_assets HTML only for the top matching release
        if results:
            top = results[0]
            rtag = top["tag_name"]
            assets_url = f"https://github.com/{self.owner}/{self.repo}/releases/expanded_assets/{urllib.parse.quote(rtag)}"
            self._validate_update_url(assets_url)
            try:
                areq = urllib.request.Request(
                    assets_url,
                    headers={
                        "User-Agent": f"HUGUR-Studio-Updater/{self.current_version}"
                    },
                )
                with self._build_update_opener().open(areq, timeout=8.0) as aresp:
                    raw_html = aresp.read(max_bytes + 1)
                if len(raw_html) <= max_bytes:
                    html_txt = raw_html.decode("utf-8", errors="replace")
                    prefix = top.pop("_dl_prefix", expected_dl_prefix)
                    seen_urls: set[str] = set()
                    extracted_assets: list[dict[str, Any]] = []
                    for href in re.findall(r'href="([^"]+)"', html_txt):
                        clean_href = href.strip()
                        if clean_href.startswith(prefix):
                            full_dl = f"https://github.com{clean_href}"
                        elif clean_href.startswith(f"https://github.com{prefix}"):
                            full_dl = clean_href
                        else:
                            continue
                        if full_dl in seen_urls:
                            continue
                        try:
                            self._validate_update_url(full_dl)
                        except Exception:
                            continue
                        seen_urls.add(full_dl)
                        aname = urllib.parse.unquote(
                            full_dl.rsplit("/", 1)[-1].split("?")[0]
                        )
                        extracted_assets.append(
                            {
                                "name": aname,
                                "browser_download_url": full_dl,
                                "size": 0,
                            }
                        )
                    top["assets"] = extracted_assets
            except Exception as asset_exc:
                append_log(
                    f"[Updater] Atom expanded_assets fetch warning for {rtag}: {asset_exc}"
                )
            top.pop("_dl_prefix", None)
        return results

    def check_for_updates(
        self, channel: str = "stable", force: bool = False
    ) -> dict[str, Any]:
        self.current_version = get_pai_version()
        if not is_internet_enabled():
            return {
                "success": False,
                "current_version": self.current_version,
                "error": "Internet access is disabled in settings (Offline Mode active).",
                "update_available": False,
                "offline": True,
                "forced": bool(force),
                "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        with self.lock:
            if force:
                self.cached_update_info = None
            self.download_state["status"] = "checking"
            self.last_checked_time = time.time()

        if not re.fullmatch(
            r"[A-Za-z0-9_.-]+", str(self.owner or "")
        ) or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(self.repo or "")):
            with self.lock:
                self.download_state["status"] = "idle"
            return {
                "success": False,
                "current_version": self.current_version,
                "error": "Blocked invalid GitHub repository owner or name.",
                "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        url = f"https://api.github.com/repos/{self.owner}/{self.repo}/releases"
        try:
            self._validate_update_url(url)
        except Exception as url_err:
            with self.lock:
                self.download_state["status"] = "idle"
            return {
                "success": False,
                "current_version": self.current_version,
                "error": f"Blocked unsafe update API URL: {url_err}",
                "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        headers = {
            "User-Agent": f"HUGUR-Studio-Updater/{self.current_version}",
            "Accept": "application/vnd.github.v3+json",
        }

        data: list[dict[str, Any]] | None = None
        source = "github_rest_api"
        rate_limited_err: Exception | None = None
        other_err: Exception | None = None

        try:
            req = urllib.request.Request(url, headers=headers)
            with self._build_update_opener().open(req, timeout=6.0) as resp:
                parsed_json = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
                if isinstance(parsed_json, list):
                    data = parsed_json
        except urllib.error.HTTPError as e:
            if e.code == 404:
                data = []
            elif e.code in (403, 429):
                append_log(
                    f"[Updater] GitHub API rate limit hit ({e.code}); trying releases.atom fallback..."
                )
                rate_limited_err = e
            else:
                append_log(
                    f"[Updater] GitHub API error: {e}; trying releases.atom fallback..."
                )
                other_err = e
        except Exception as exc:
            append_log(
                f"[Updater] Network error during REST check ({exc}); trying releases.atom fallback..."
            )
            other_err = exc

        if data is None and (rate_limited_err is not None or other_err is not None):
            try:
                fallback_items = self._fetch_github_releases_atom_fallback(
                    channel=channel
                )
                data = fallback_items
                source = "github_atom_fallback"
            except Exception as fb_exc:
                append_log(f"[Updater] Releases Atom fallback failed: {fb_exc}")
                with self.lock:
                    self.download_state["status"] = "idle"
                if rate_limited_err is not None:
                    return {
                        "success": False,
                        "current_version": self.current_version,
                        "latest_version": self.current_version,
                        "update_available": False,
                        "rate_limited": True,
                        "channel": channel,
                        "error": f"GitHub API rate limit reached ({rate_limited_err}) and Atom fallback failed.",
                        "message": f"GitHub API rate limit reached; could not verify remote releases ({rate_limited_err}).",
                        "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                return {
                    "success": False,
                    "current_version": self.current_version,
                    "error": f"GitHub Releases check failed: {other_err or fb_exc}",
                    "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
                }

        if not data or not isinstance(data, list):
            info = {
                "success": True,
                "current_version": self.current_version,
                "latest_version": self.current_version,
                "update_available": False,
                "channel": channel,
                "source": source,
                "release_name": f"HUGUR Studio v{self.current_version}",
                "release_notes": f"HUGUR Studio v{self.current_version} is running the latest verified release on the {channel} channel.",
                "message": f"HUGUR Studio v{self.current_version} is up to date. No remote releases found on {channel} channel.",
                "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
                "releases_count": 0,
            }
            with self.lock:
                self.cached_update_info = info
                self.download_state["status"] = "idle"
            return info

        # Filter and locate highest-semver applicable release
        candidate_releases = []
        for r in data:
            if not isinstance(r, dict) or r.get("draft"):
                continue
            is_prerelease = bool(r.get("prerelease"))
            if channel == "stable" and is_prerelease:
                continue
            candidate_releases.append(r)

        if not candidate_releases:
            info = {
                "success": True,
                "current_version": self.current_version,
                "latest_version": self.current_version,
                "update_available": False,
                "channel": channel,
                "source": source,
                "release_name": f"HUGUR Studio v{self.current_version}",
                "release_notes": f"HUGUR Studio v{self.current_version} is up to date on the {channel} channel.",
                "message": f"HUGUR Studio v{self.current_version} is up to date on the {channel} channel.",
                "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            with self.lock:
                self.cached_update_info = info
                self.download_state["status"] = "idle"
            return info

        candidate_releases.sort(
            key=lambda r: _semver_sort_key(_strip_v_prefix(str(r.get("tag_name", "")))),
            reverse=True,
        )
        target_release = candidate_releases[0]
        raw_tag = str(target_release.get("tag_name", "")).strip()
        ver_tag = _strip_v_prefix(raw_tag)

        is_newer = _is_version_newer(ver_tag, self.current_version)

        # Inspect assets (prefer payload/desktop .zip archives for atomic zip swap)
        assets = target_release.get("assets", [])
        dl_url = None
        dl_size = 0
        fallback_zip_url = None
        fallback_zip_size = 0
        manifest_url = None
        sig_url = None

        for a in assets:
            aname = a.get("name", "").lower()
            if aname == "manifest.json":
                manifest_url = a.get("browser_download_url")
            elif aname == "manifest.sig":
                sig_url = a.get("browser_download_url")
            elif aname.endswith("-win-x64.zip") and (
                "payload" in aname or "desktop" in aname
            ):
                dl_url = a.get("browser_download_url")
                dl_size = a.get("size", 0)
            elif aname.endswith(".zip"):
                fallback_zip_url = a.get("browser_download_url")
                fallback_zip_size = a.get("size", 0)

        if not dl_url and fallback_zip_url:
            dl_url = fallback_zip_url
            dl_size = fallback_zip_size

        if not dl_url:
            dl_url = f"https://github.com/{self.owner}/{self.repo}/releases/download/{raw_tag}/pai-payload-{ver_tag}-win-x64.zip"
            dl_size = 2867403

        info = {
            "success": True,
            "current_version": self.current_version,
            "latest_version": ver_tag,
            "target_version": ver_tag,
            "update_available": is_newer,
            "channel": channel,
            "source": source,
            "release_name": target_release.get("name") or f"Release v{ver_tag}",
            "release_notes": target_release.get("body") or "No release notes provided.",
            "published_at": target_release.get("published_at"),
            "html_url": target_release.get("html_url"),
            "download_url": dl_url,
            "size_bytes": dl_size,
            "has_manifest": manifest_url is not None,
            "has_signature": sig_url is not None,
            "manifest_url": manifest_url,
            "signature_url": sig_url,
            "verification_mode": "unverified"
            if sig_url is not None
            else ("sha256_only" if manifest_url is not None else "unverified"),
            "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

        with self.lock:
            self.cached_update_info = info
            self.download_state["status"] = "idle"
        return info

    def simulate_test_update(self) -> dict[str, Any]:
        """Provides a test update simulation for developer demonstration without requiring an upstream GitHub release."""
        if not _is_simulated_update_allowed():
            return {
                "success": False,
                "error": "Simulated updates are disabled outside explicit dev/test mode.",
                "code": "simulated_disabled",
            }
        curr = get_pai_version()
        self.current_version = curr
        maj, min_v, pat, pre = _parse_semver_tuple(curr)
        sim_version = f"{maj}.{min_v}.{pat + 1}"
        if not _is_version_newer(sim_version, curr):
            sim_version = f"{maj}.{min_v + 1}.0"

        sim_notes = (
            f"### 🌟 What's New in HUGUR AI v{sim_version} (Simulation Mode)\n\n"
            "- **Tauri 2.0 Native Auto-Updater**: Zero-overhead background verification and seamless atomic install.\n"
            "- **Stateless Vector Reasoning**: 35% faster cognitive grammar decomposition.\n"
            "- **Enhanced AI Team Orchestration**: Unified multi-agent workspace synthesis.\n"
            "- **Hardware Self-Awareness Daemon**: Dynamic precision throttling under RAM pressure.\n"
            "- **Simulation Mode Notice**: Developer test update (no cryptographic signature verified)."
        )
        info = {
            "success": True,
            "current_version": self.current_version,
            "latest_version": sim_version,
            "update_available": True,
            "channel": "beta" if "beta" in curr else "stable",
            "release_name": f"HUGUR Studio v{sim_version} - Deep Reasoning & Autonomous Code (Simulated)",
            "release_notes": sim_notes,
            "published_at": time.strftime("%Y-%m-%d"),
            "html_url": f"https://github.com/{self.owner}/{self.repo}/releases/tag/v{sim_version}",
            "download_url": f"https://github.com/{self.owner}/{self.repo}/releases/download/v{sim_version}/hugur-payload-win-x64.zip",
            "size_bytes": 68420112,
            "has_manifest": False,
            "has_signature": False,
            "manifest_url": None,
            "signature_url": None,
            "is_simulated": True,
            "verification_mode": "simulated",
            "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self.lock:
            self.cached_update_info = info
            self.download_state["status"] = "idle"
            self.download_state["verification_mode"] = "simulated"
        self._publish_update_event()
        return info

    def pause_download(self) -> dict[str, Any]:
        """Pause active update download stream."""
        paused = False
        with self.lock:
            status = self.download_state.get("status")
            if status == "downloading":
                self._pause_event.clear()
                self.download_state["status"] = "paused"
                self.download_state["speed_mbps"] = 0.0
                append_log("[Updater] Software update download paused by user.")
                paused = True
            else:
                return {
                    "success": False,
                    "error": f"Cannot pause download in '{status}' status.",
                }
        if paused:
            self._publish_update_event()
        return {"success": True, "status": "paused", "message": "Download paused."}

    def resume_download(self) -> dict[str, Any]:
        """Resume paused update download stream."""
        resumed = False
        with self.lock:
            status = self.download_state.get("status")
            if status == "paused":
                self._pause_event.set()
                self.download_state["status"] = "downloading"
                append_log("[Updater] Software update download resumed by user.")
                resumed = True
            else:
                return {
                    "success": False,
                    "error": f"Cannot resume download in '{status}' status.",
                }
        if resumed:
            self._publish_update_event()
        return {
            "success": True,
            "status": "downloading",
            "message": "Download resumed.",
        }

    def cancel_download(self) -> dict[str, Any]:
        """Cancel active or paused update download and purge partial artifacts."""
        with self.lock:
            self._cancel_flag.set()
            self._pause_event.set()
            pkg_path = self._active_pkg_path
            self._active_pkg_path = None
            self.download_state.update(
                {
                    "status": "idle",
                    "percentage": 0,
                    "bytes_downloaded": 0,
                    "speed_mbps": 0.0,
                    "error_message": None,
                    "verification_mode": "unverified",
                }
            )
            append_log("[Updater] Software update download cancelled by user.")

        if pkg_path and os.path.isfile(pkg_path):
            try:
                os.remove(pkg_path)
            except Exception:
                _log.debug(
                    "PAIUpdateManager.cancel_download (line 3808) suppressed exception",
                    exc_info=True,
                )
        self._publish_update_event()
        return {
            "success": True,
            "status": "idle",
            "message": "Download cancelled successfully.",
        }

    def start_download(
        self,
        target_version: str | None = None,
        download_url: str | None = None,
        manifest_url: str | None = None,
        signature_url: str | None = None,
        is_simulated: bool = False,
    ) -> dict[str, Any]:
        with self.lock:
            is_simulated = bool(is_simulated)
            if self.download_state["status"] == "downloading":
                return {"success": False, "error": "Download already in progress."}

            # Reset flags
            self._cancel_flag.clear()
            self._pause_event.set()

            if not target_version and self.cached_update_info:
                target_version = self.cached_update_info.get("latest_version")
                download_url = self.cached_update_info.get("download_url")
                manifest_url = self.cached_update_info.get("manifest_url")
                signature_url = self.cached_update_info.get("signature_url")
                if self.cached_update_info.get("is_simulated"):
                    is_simulated = True

            if is_simulated and not _is_simulated_update_allowed():
                return {
                    "success": False,
                    "error": "Simulated updates are disabled outside explicit dev/test mode.",
                    "status": "error",
                    "code": "simulated_disabled",
                }

            if not is_simulated and not is_internet_enabled():
                return {
                    "success": False,
                    "error": "Internet access is disabled in settings (Offline Mode active).",
                    "status": "error",
                }

            if not is_simulated and not (download_url and str(download_url).strip()):
                return {
                    "success": False,
                    "error": "Update download_url is required for non-simulated updates.",
                    "status": "error",
                    "code": "missing_download_url",
                }

            if target_version is None:
                target_version = "1.3.0"
            try:
                target_version = _validate_strict_semver(target_version)
            except ValueError as ver_err:
                return {"success": False, "error": str(ver_err), "status": "error"}

            total_b = (
                68420112
                if is_simulated
                else (
                    self.cached_update_info.get("size_bytes", 2300998)
                    if self.cached_update_info
                    else 2300998
                )
            )

            self.download_state.update(
                {
                    "status": "downloading",
                    "percentage": 2,
                    "bytes_downloaded": 0,
                    "total_bytes": total_b,
                    "speed_mbps": 18.5,
                    "error_message": None,
                    "target_version": target_version,
                    "staged_path": None,
                    "manifest_path": None,
                    "signature_path": None,
                    "expected_sha256": None,
                    "is_simulated": is_simulated,
                    "verification": _default_update_verification(),
                    "verification_mode": "simulated" if is_simulated else "unverified",
                }
            )
        self._publish_update_event()

        def _worker():
            try:
                self._active_pkg_path = None
                if is_simulated:
                    if not _is_simulated_update_allowed():
                        raise PermissionError(
                            "Simulated updates are disabled outside explicit dev/test mode."
                        )
                    # Explicit developer Test Flow simulation (no real archive)
                    steps = 35
                    step_delay = 0.09
                    s = 0
                    while s < steps:
                        if self._cancel_flag.is_set():
                            return
                        if not self._pause_event.is_set():
                            time.sleep(0.12)
                            continue
                        time.sleep(step_delay)
                        s += 1
                        pct = int((s / steps) * 100)
                        bytes_dl = int((s / steps) * total_b)
                        updated_step = False
                        with self.lock:
                            if self.download_state["status"] == "downloading":
                                self.download_state["percentage"] = pct
                                self.download_state["bytes_downloaded"] = bytes_dl
                                self.download_state["speed_mbps"] = 16.8
                                updated_step = True
                        if updated_step:
                            self._publish_update_event()

                    if self._cancel_flag.is_set():
                        return

                    with self.lock:
                        self.download_state["status"] = "verifying"
                        self.download_state["percentage"] = 100
                    self._publish_update_event()
                    time.sleep(0.5)

                    sim_verif = _build_update_verification_snapshot(
                        verified=True,
                        mode="simulated",
                        signature_status="simulated",
                        signature_label="Simulated (Dev Test)",
                        signature_detail="Developer simulation flow - no release signature checked.",
                        digest_status="simulated",
                        digest_label="Simulated",
                        digest_detail="Developer simulation flow - no archive payload hashed.",
                        trust_root=self._find_trust_root(self._resolve_install_dir()),
                    )
                    with self.lock:
                        self.download_state["verification"] = sim_verif
                        self.download_state["status"] = "ready"
                        self.download_state["staged_path"] = (
                            f"%LOCALAPPDATA%\\Programs\\PAI\\releases\\v{target_version}"
                        )
                        self.download_state["verification_mode"] = "simulated"
                        if isinstance(self.cached_update_info, dict):
                            self.cached_update_info["verification_mode"] = "simulated"
                    self._publish_update_event()
                    append_log(
                        f"[Updater] Simulated update package v{target_version} staged (verification_mode=simulated)."
                    )
                else:
                    # Validate download, manifest, and signature URLs against HTTPS trusted release host allowlist
                    try:
                        parsed_dl = self._validate_trusted_release_url(
                            download_url, label="download URL"
                        )
                        if manifest_url is not None and str(manifest_url).strip() != "":
                            self._validate_trusted_release_url(
                                str(manifest_url), label="manifest URL"
                            )
                        if (
                            signature_url is not None
                            and str(signature_url).strip() != ""
                        ):
                            self._validate_trusted_release_url(
                                str(signature_url), label="signature URL"
                            )
                    except Exception as url_err:
                        raise ValueError(
                            f"Blocked unsafe update URL: {url_err}"
                        ) from url_err

                    # Real network stream download with resilient pause, cancel, SHA-256, and Ed25519 verification
                    temp_dir = tempfile.mkdtemp(prefix="pai_update_")
                    pkg_path = os.path.join(temp_dir, f"payload-{target_version}.zip")
                    manifest_local_path = None
                    sig_local_path = None
                    expected_sha256 = None
                    expected_size = None
                    self._active_pkg_path = pkg_path

                    try:
                        # Fetch manifest.json and manifest.sig over pinned HTTPS release hosts when provided
                        if manifest_url and str(manifest_url).strip():
                            m_req = urllib.request.Request(
                                str(manifest_url),
                                headers={
                                    "User-Agent": f"HUGUR-Studio-Updater/{self.current_version}",
                                    "Accept": "application/json",
                                },
                            )
                            with self._open_trusted_release_url(
                                m_req, timeout=10.0
                            ) as m_resp:
                                m_bytes = m_resp.read(1024 * 1024 + 1)
                                if len(m_bytes) > 1024 * 1024:
                                    raise ValueError(
                                        "Update manifest exceeds 1 MiB limit"
                                    )
                                manifest_local_path = os.path.join(
                                    temp_dir, "manifest.json"
                                )
                                Path(manifest_local_path).write_bytes(m_bytes)
                                m_doc = json.loads(m_bytes.decode("utf-8"))
                                files_map = (
                                    m_doc.get("files")
                                    if isinstance(m_doc, dict)
                                    else None
                                )
                                if isinstance(files_map, dict):
                                    dl_basename = os.path.basename(parsed_dl.path)
                                    f_meta = files_map.get(dl_basename)
                                    if not isinstance(f_meta, dict):
                                        # Fallback to matching payload/desktop zip entry in manifest
                                        for k_name, v_meta in files_map.items():
                                            if str(k_name).endswith(
                                                ".zip"
                                            ) and isinstance(v_meta, dict):
                                                f_meta = v_meta
                                                break
                                    if isinstance(f_meta, dict):
                                        expected_sha256 = (
                                            str(f_meta.get("sha256", ""))
                                            .lower()
                                            .strip()
                                            or None
                                        )
                                        if (
                                            isinstance(f_meta.get("size"), int)
                                            and f_meta["size"] > 0
                                        ):
                                            expected_size = int(f_meta["size"])

                        if signature_url and str(signature_url).strip():
                            s_req = urllib.request.Request(
                                str(signature_url),
                                headers={
                                    "User-Agent": f"HUGUR-Studio-Updater/{self.current_version}"
                                },
                            )
                            with self._open_trusted_release_url(
                                s_req, timeout=10.0
                            ) as s_resp:
                                s_bytes = s_resp.read(8192 + 1)
                                if not s_bytes or len(s_bytes) > 8192:
                                    raise ValueError(
                                        "Invalid manifest.sig payload size"
                                    )
                                sig_local_path = os.path.join(temp_dir, "manifest.sig")
                                Path(sig_local_path).write_bytes(s_bytes)

                        req = urllib.request.Request(
                            download_url,
                            headers={
                                "User-Agent": f"HUGUR-Studio-Updater/{self.current_version}",
                                "Accept": "*/*",
                            },
                        )
                        import hashlib as _hashlib
                        import zipfile as _zipfile

                        max_zip_bytes = _MAX_UPDATE_ZIP_BYTES
                        sha_h = _hashlib.sha256()

                        with (
                            self._open_trusted_release_url(req, timeout=20.0) as resp,
                            open(pkg_path, "wb") as out_f,
                        ):
                            content_len = resp.headers.get("Content-Length")
                            t_bytes = (
                                int(content_len)
                                if content_len
                                and content_len.isdigit()
                                and int(content_len) > 0
                                else (total_b if total_b > 0 else 2300998)
                            )
                            with self.lock:
                                self.download_state["total_bytes"] = t_bytes

                            dl_so_far = 0
                            chunk_size = 64 * 1024
                            start_time = time.time()
                            while not self._cancel_flag.is_set():
                                while not self._pause_event.is_set():
                                    if self._cancel_flag.is_set():
                                        break
                                    time.sleep(0.12)
                                if self._cancel_flag.is_set():
                                    break

                                chunk = resp.read(chunk_size)
                                if not chunk:
                                    break
                                dl_so_far += len(chunk)
                                if dl_so_far > max_zip_bytes:
                                    raise ValueError(
                                        "Update payload exceeds 250 MiB limit"
                                    )
                                out_f.write(chunk)
                                sha_h.update(chunk)
                                elapsed = max(0.01, time.time() - start_time)
                                speed_mbps = round(
                                    (dl_so_far * 8) / (elapsed * 1024 * 1024), 1
                                )
                                pct = (
                                    min(99, int((dl_so_far / t_bytes) * 100))
                                    if t_bytes > 0
                                    else 50
                                )
                                changed_pct = False
                                with self.lock:
                                    if self.download_state["status"] == "downloading":
                                        prev_pct = self.download_state.get(
                                            "percentage", -1
                                        )
                                        self.download_state["bytes_downloaded"] = (
                                            dl_so_far
                                        )
                                        self.download_state["percentage"] = pct
                                        self.download_state["speed_mbps"] = speed_mbps
                                        changed_pct = pct != prev_pct
                                if changed_pct:
                                    self._publish_update_event()

                                time.sleep(0.02)

                        if self._cancel_flag.is_set():
                            shutil.rmtree(temp_dir, ignore_errors=True)
                            with self.lock:
                                self.download_state["status"] = "idle"
                                self.download_state["percentage"] = 0
                            self._publish_update_event()
                            append_log("[Updater] Download cancelled.")
                            return

                        with self.lock:
                            self.download_state["status"] = "verifying"
                            self.download_state["percentage"] = 100
                        self._publish_update_event()

                        pai_dir = self._resolve_install_dir()
                        trust_root = self._find_trust_root(pai_dir)
                        actual_sha256 = sha_h.hexdigest().lower()
                        if expected_size is not None and dl_so_far != expected_size:
                            size_err = f"Size mismatch for update payload: expected {expected_size}B, got {dl_so_far}B"
                            with self.lock:
                                self.download_state["verification"] = (
                                    _build_update_verification_snapshot(
                                        verified=False,
                                        mode="failed",
                                        signature_status="pending",
                                        signature_label="Not Checked",
                                        signature_detail="Aborted after payload size mismatch.",
                                        digest_status="failed",
                                        digest_label="Size Mismatch",
                                        digest_detail=size_err,
                                        digest_sha256=actual_sha256,
                                        trust_root=trust_root,
                                        error=size_err,
                                    )
                                )
                            raise ValueError(size_err)
                        if expected_sha256 and not hmac.compare_digest(
                            actual_sha256, expected_sha256
                        ):
                            hash_err = f"SHA-256 digest mismatch for update payload ({actual_sha256[:12]} != {expected_sha256[:12]})"
                            with self.lock:
                                self.download_state["verification"] = (
                                    _build_update_verification_snapshot(
                                        verified=False,
                                        mode="failed",
                                        signature_status="pending",
                                        signature_label="Not Checked",
                                        signature_detail="Aborted after SHA-256 digest mismatch.",
                                        digest_status="failed",
                                        digest_label="Digest Mismatch",
                                        digest_detail=hash_err,
                                        digest_sha256=actual_sha256,
                                        trust_root=trust_root,
                                        error=hash_err,
                                    )
                                )
                            raise ValueError(hash_err)
                        if not _zipfile.is_zipfile(pkg_path):
                            zip_err = (
                                "Downloaded update payload is not a valid zip archive"
                            )
                            with self.lock:
                                self.download_state["verification"] = (
                                    _build_update_verification_snapshot(
                                        verified=False,
                                        mode="failed",
                                        signature_status="pending",
                                        signature_label="Not Checked",
                                        signature_detail="Aborted: archive is not a valid zip.",
                                        digest_status="failed",
                                        digest_label="Archive Rejected",
                                        digest_detail=zip_err,
                                        digest_sha256=actual_sha256,
                                        trust_root=trust_root,
                                        error=zip_err,
                                    )
                                )
                            raise ValueError(zip_err)

                        # Enforce Ed25519 signature + Constitution verification against trust.json before staging
                        try:
                            self._verify_staged_release_signature(
                                pkg_path, manifest_local_path, sig_local_path
                            )
                        except Exception as sig_err:
                            with self.lock:
                                self.download_state["verification"] = (
                                    _build_update_verification_snapshot(
                                        verified=False,
                                        mode="failed",
                                        signature_status="failed",
                                        signature_label="Verification Failed",
                                        signature_detail=str(sig_err),
                                        digest_status="verified"
                                        if expected_sha256
                                        else "pending",
                                        digest_label="Verified"
                                        if expected_sha256
                                        else "Not Checked",
                                        digest_detail=f"SHA-256 computed ({actual_sha256[:12]}...)"
                                        if actual_sha256
                                        else "",
                                        digest_sha256=actual_sha256,
                                        trust_root=trust_root,
                                        error=str(sig_err),
                                    )
                                )
                            raise

                        verif_result = _build_update_verification_snapshot(
                            verified=True,
                            mode="ed25519_signed",
                            signature_status="verified",
                            signature_label="Verified (Ed25519)",
                            signature_detail="Ed25519 manifest signature verified against trust.json.",
                            digest_status="verified",
                            digest_label="Verified",
                            digest_detail=f"SHA-256 verified ({actual_sha256[:12]}...)"
                            if actual_sha256
                            else "Manifest file digests verified.",
                            digest_sha256=actual_sha256,
                            trust_root=trust_root,
                            trust_root_verified=True,
                        )
                        computed_verification_mode = "ed25519_verified"

                        with self.lock:
                            self.download_state["verification"] = verif_result
                            self.download_state["status"] = "ready"
                            self.download_state["staged_path"] = pkg_path
                            self.download_state["manifest_path"] = manifest_local_path
                            self.download_state["signature_path"] = sig_local_path
                            # Only record manifest-supplied digest; never self-bless actual_sha256
                            self.download_state["expected_sha256"] = expected_sha256
                            self.download_state["verification_mode"] = (
                                computed_verification_mode
                            )
                            if isinstance(self.cached_update_info, dict):
                                self.cached_update_info["verification_mode"] = (
                                    computed_verification_mode
                                )
                        self._publish_update_event()
                        append_log(
                            f"[Updater] Update package v{target_version} downloaded & verified "
                            f"(mode={computed_verification_mode}, sha256={actual_sha256[:12]}...)."
                        )
                    except Exception as net_err:
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        append_log(
                            f"[Updater] Upstream asset download/verification failed: {net_err}"
                        )
                        with self.lock:
                            self.download_state["status"] = "error"
                            self.download_state["error_message"] = (
                                f"Download failed: {net_err}"
                            )
                        self._publish_update_event()
                        return
            except Exception as e:
                append_log(f"[Updater] Download failed: {e}")
                with self.lock:
                    self.download_state["status"] = "error"
                    self.download_state["error_message"] = str(e)
                self._publish_update_event()

        self._download_thread = threading.Thread(target=_worker, daemon=True)
        self._download_thread.start()
        return {
            "success": True,
            "message": f"Download initiated for v{target_version}.",
        }

    def apply_update(self) -> dict[str, Any]:
        with self.lock:
            if self.download_state["status"] != "ready":
                return {
                    "success": False,
                    "error": "No verified update is ready to install.",
                }
            target_v = self.download_state.get("target_version") or "1.3.0"
            staged_pkg = self.download_state.get("staged_path")
            manifest_p = self.download_state.get("manifest_path")
            sig_p = self.download_state.get("signature_path")
            exp_sha = self.download_state.get("expected_sha256")
            is_sim = bool(self.download_state.get("is_simulated", False))
            verif_mode = self.download_state.get("verification_mode") or (
                "simulated" if is_sim else "unverified"
            )

        if is_sim and not _is_simulated_update_allowed():
            return {
                "success": False,
                "error": "Simulated updates are disabled outside explicit dev/test mode.",
                "code": "simulated_disabled",
            }

        try:
            target_v = _validate_strict_semver(target_v)
        except ValueError as ver_err:
            return {"success": False, "error": str(ver_err)}

        append_log(
            f"[Updater] Applying update to version {target_v} (verification_mode={verif_mode}). Staging atomic swap."
        )
        try:
            pai_dir = _resolve_install_root_for_releases()
            if pai_dir is None:
                local_app = os.environ.get("LOCALAPPDATA", "").strip()
                if local_app:
                    pai_dir = Path(local_app) / "Programs" / "HUGUR"
                else:
                    pai_dir = Path(__file__).resolve().parent.parent.parent
            pai_dir.mkdir(parents=True, exist_ok=True)
            app_pid_raw = (
                os.environ.get("HUGUR_APP_PID") or os.environ.get("PAI_APP_PID") or ""
            ).strip()
            app_pid: int | None = (
                int(app_pid_raw)
                if app_pid_raw.isdigit() and int(app_pid_raw) > 1
                else None
            )
            if app_pid is None and os.name != "nt":
                ppid = os.getppid()
                if ppid > 1:
                    app_pid = ppid
            launch_exe = (
                os.environ.get("HUGUR_APP_EXE")
                or os.environ.get("PAI_LAUNCH_EXE")
                or ""
            ).strip() or None
            swap_file = pai_dir / "pending_update.json"
            live_port = runtime_state.port
            bridge_port = (
                int(live_port) if isinstance(live_port, int) and live_port > 0 else None
            )

            swap_file.write_text(
                json.dumps(
                    {
                        "target_version": target_v,
                        "timestamp": time.time(),
                        "staged_path": staged_pkg,
                        "manifest_path": manifest_p,
                        "signature_path": sig_p,
                        "expected_sha256": exp_sha,
                        "is_simulated": is_sim,
                        "app_pid": app_pid,
                        "verification_mode": verif_mode,
                        "bridge_pid": os.getpid(),
                        "bridge_port": bridge_port,
                        "launch_exe": launch_exe,
                        "ready": True,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            # Spawn detached background applicator to perform release-slot swap and restart
            py_bin = (
                pai_dir / "python" / "pythonw.exe"
                if sys.platform == "win32"
                else pai_dir / "python" / "bin" / "python3"
            )
            if not py_bin.is_file():
                py_bin = Path(sys.executable)

            applicator = (
                Path(__file__).resolve().parent.parent / "apply_pending_update.py"
            )
            if not applicator.is_file():
                applicator = pai_dir / "apply_pending_update.py"
            if not applicator.is_file():
                applicator = pai_dir / "desktop" / "apply_pending_update.py"

            popen_kwargs: dict[str, Any] = {"cwd": str(pai_dir)}
            if sys.platform == "win32":
                CREATE_BREAKAWAY_FROM_JOB = 0x01000000
                CREATE_NEW_PROCESS_GROUP = 0x00000200
                popen_kwargs["creationflags"] = (
                    CREATE_BREAKAWAY_FROM_JOB | CREATE_NEW_PROCESS_GROUP
                )
            else:
                popen_kwargs["start_new_session"] = True
            subprocess.Popen(
                [str(py_bin), str(applicator), "--restart"],
                **no_window_kwargs(popen_kwargs),
            )
            append_log(f"[Updater] Launched background applicator for v{target_v}.")
        except Exception as exc:
            append_log(f"[Updater] Error launching update applicator: {exc}")
            return {"success": False, "error": f"Failed to launch updater: {exc}"}

        return {
            "success": True,
            "message": f"Update v{target_v} is being applied. HUGUR Studio will restart automatically.",
            "target_version": target_v,
        }


def _is_simulated_update_allowed() -> bool:
    """Return True only when explicit non-production dev/test flags allow simulated updates."""
    return (
        os.environ.get("PAI_REQUIRE_SIGNED_UPDATE", "").strip() != "1"
        and os.environ.get("PAI_ALLOW_UNSIGNED_DEV_UPDATE", "").strip() == "1"
        and os.environ.get("PAI_ENV", "").strip().lower()
        in ("dev", "development", "test")
    )


_update_manager = _LazySingletonProxy(lambda: PAIUpdateManager())


def _resolve_ui_dir(desktop_dir: Path | None = None) -> Path:
    """Resolve static UI directory (active release slot first when desktop_dir is None, then ui/ and flat fallback)."""
    if desktop_dir is None:
        active_rel = _resolve_active_release_dir_from_pointer()
        if active_rel is not None:
            for cand in (active_rel / "ui", active_rel / "desktop" / "ui", active_rel):
                if cand.is_dir() and (cand / "index.html").is_file():
                    return cand
    base = desktop_dir or Path(__file__).resolve().parent.parent
    ui_sub = base / "ui"
    if ui_sub.is_dir() and (ui_sub / "index.html").is_file():
        return ui_sub
    return base
