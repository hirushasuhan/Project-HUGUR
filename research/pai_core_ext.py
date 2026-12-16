"""
In-process native extension loader for HUGUR AI / PAI Rust Core (`pai_core_ext`).

Loads the compiled `pai_core_ext` C-ABI shared library (`libpai_core_ext.so` on Linux,
`pai_core_ext.dll` on Windows, `libpai_core_ext.dylib` on macOS) via `ctypes` to invoke
Rust policy primitives and the full bridge dispatcher directly inside the Python process
with zero OS subprocess creation.

Security controls:
- Optional pinned SHA-256 verification (`HUGUR_CORE_EXT_SHA256` / `PAI_CORE_EXT_SHA256`)
  enforced BEFORE `ctypes.CDLL` loads the library.
- In-process handshake validation (`protocol_version == 1` and compiled
  `conformance_vectors_hash` matching repository conformance vectors).
- Kill-switch `HUGUR_DISABLE_NATIVE_EXT=1` / `PAI_DISABLE_NATIVE_EXT=1` forces fallback
  to the `--bridge` subprocess path.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("pai.core_ext")

EXT_OK = 0
EXT_TRUE = 1
EXT_FALSE = 0
EXT_ERR_INVALID_ARG = -1
EXT_ERR_INVALID_PARAM = -2
EXT_ERR_TOO_LARGE = -3
EXT_ERR_PANIC = -4


class NativeExtensionError(RuntimeError):
    """Raised when loading, verifying, or invoking the native `pai_core_ext` library fails."""


def _env_first(
    primary: str, legacy: str, default: Optional[str] = None
) -> Optional[str]:
    val = os.environ.get(primary)
    if val is not None and val != "":
        return val
    val = os.environ.get(legacy)
    if val is not None and val != "":
        return val
    return default


def is_native_ext_disabled() -> bool:
    """Returns True if the native in-process extension is explicitly disabled via env."""
    val = _env_first("HUGUR_DISABLE_NATIVE_EXT", "PAI_DISABLE_NATIVE_EXT", "0") or "0"
    return val.lower() in ("1", "true", "yes")


def native_ext_filename(platform: Optional[str] = None) -> str:
    """Returns the expected shared library filename for the target platform."""
    plat = platform or sys.platform
    if plat in ("win32", "win-x64"):
        return "pai_core_ext.dll"
    if plat == "darwin":
        return "libpai_core_ext.dylib"
    return "libpai_core_ext.so"


_VERIFIED_EXT_HASH_CACHE: Optional[Tuple[str, float, str]] = None


def verify_pinned_ext_hash(lib_path: str) -> Optional[str]:
    """
    Verifies the native extension library SHA-256 against `HUGUR_CORE_EXT_SHA256` /
    `PAI_CORE_EXT_SHA256` if configured. Caches `(path, mtime, digest)` to avoid
    redundant file reads on repeated lookups.
    """
    global _VERIFIED_EXT_HASH_CACHE
    pinned = _env_first("HUGUR_CORE_EXT_SHA256", "PAI_CORE_EXT_SHA256")
    if not pinned:
        return None
    pinned_norm = pinned.strip().lower()
    try:
        mtime = os.path.getmtime(lib_path)
    except OSError as exc:
        raise NativeExtensionError(
            f"Native extension library not accessible at '{lib_path}': {exc}"
        ) from exc

    if (
        _VERIFIED_EXT_HASH_CACHE is not None
        and _VERIFIED_EXT_HASH_CACHE[0] == lib_path
        and _VERIFIED_EXT_HASH_CACHE[1] == mtime
        and _VERIFIED_EXT_HASH_CACHE[2] == pinned_norm
    ):
        return pinned_norm

    h = hashlib.sha256()
    with open(lib_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    actual = h.hexdigest().lower()
    if actual != pinned_norm:
        raise NativeExtensionError(
            f"Native extension library at '{lib_path}' failed pinned SHA-256 check: "
            f"expected {pinned_norm}, got {actual}"
        )
    _VERIFIED_EXT_HASH_CACHE = (lib_path, mtime, actual)
    return actual


class NativeCoreExt:
    """In-process ctypes wrapper around the `pai_core_ext` C-ABI library."""

    def __init__(self, lib_path: str) -> None:
        self.lib_path = lib_path
        try:
            lib = ctypes.CDLL(lib_path)
        except OSError as exc:
            raise NativeExtensionError(
                f"Failed to load native extension '{lib_path}': {exc}"
            ) from exc
        self._lib = lib

        c_u8_p = ctypes.c_char_p
        c_void_p = ctypes.c_void_p
        c_size_t = ctypes.c_size_t
        c_int32 = ctypes.c_int32

        self._free_buffer = lib.pai_ext_free_buffer
        self._free_buffer.argtypes = [c_void_p, c_size_t]
        self._free_buffer.restype = None

        self._is_secret_file = lib.pai_ext_is_secret_file
        self._is_secret_file.argtypes = [c_u8_p, c_size_t]
        self._is_secret_file.restype = c_int32

        self._is_junk_dir = lib.pai_ext_is_junk_dir
        self._is_junk_dir.argtypes = [c_u8_p, c_size_t]
        self._is_junk_dir.restype = c_int32

        self._scan_secret_content = lib.pai_ext_scan_secret_content
        self._scan_secret_content.argtypes = [
            c_u8_p,
            c_size_t,
            c_u8_p,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._scan_secret_content.restype = c_int32

        self._sanitize_header = lib.pai_ext_sanitize_header
        self._sanitize_header.argtypes = [
            c_u8_p,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._sanitize_header.restype = c_int32

        self._sanitize_terminal_output = lib.pai_ext_sanitize_terminal_output
        self._sanitize_terminal_output.argtypes = [
            c_u8_p,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._sanitize_terminal_output.restype = c_int32

        self._sanitize_text_content = lib.pai_ext_sanitize_text_content
        self._sanitize_text_content.argtypes = [
            c_u8_p,
            c_size_t,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._sanitize_text_content.restype = c_int32

        self._defang_envelope_markers = lib.pai_ext_defang_envelope_markers
        self._defang_envelope_markers.argtypes = [
            c_u8_p,
            c_size_t,
            c_u8_p,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._defang_envelope_markers.restype = c_int32

        self._wrap_untrusted_envelope = lib.pai_ext_wrap_untrusted_envelope
        self._wrap_untrusted_envelope.argtypes = [
            c_u8_p,
            c_size_t,
            c_u8_p,
            c_size_t,
            c_u8_p,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._wrap_untrusted_envelope.restype = c_int32

        self._verify_ed25519 = lib.pai_ext_verify_ed25519
        self._verify_ed25519.argtypes = [
            c_u8_p,
            c_size_t,
            c_u8_p,
            c_size_t,
            c_u8_p,
            c_size_t,
        ]
        self._verify_ed25519.restype = c_int32

        self._bridge_call_json = lib.pai_ext_bridge_call_json
        self._bridge_call_json.argtypes = [
            c_u8_p,
            c_size_t,
            ctypes.POINTER(c_void_p),
            ctypes.POINTER(c_size_t),
        ]
        self._bridge_call_json.restype = c_int32

        # Cache ctypes constructors locally for fast-path calls
        self._c_void_p = c_void_p
        self._c_size_t = c_size_t
        self._byref = ctypes.byref
        self._string_at = ctypes.string_at

    def _take_bytes(self, out_ptr: ctypes.c_void_p, out_len: ctypes.c_size_t) -> bytes:
        ptr_val = out_ptr.value
        length = out_len.value
        if not ptr_val or length == 0:
            return b""
        try:
            return self._string_at(ptr_val, length)
        finally:
            self._free_buffer(ptr_val, length)

    def is_secret_file(self, path: str) -> bool:
        b = path.encode("utf-8")
        rc = self._is_secret_file(b, len(b))
        if rc == EXT_TRUE:
            return True
        if rc == EXT_FALSE:
            return False
        raise NativeExtensionError(f"pai_ext_is_secret_file failed with code {rc}")

    def is_junk_dir(self, dirname: str) -> bool:
        b = dirname.encode("utf-8")
        rc = self._is_junk_dir(b, len(b))
        if rc == EXT_TRUE:
            return True
        if rc == EXT_FALSE:
            return False
        raise NativeExtensionError(f"pai_ext_is_junk_dir failed with code {rc}")

    def scan_secret_content(
        self, text: str, file_path: Optional[str] = None
    ) -> Optional[str]:
        tb = text.encode("utf-8")
        if file_path is None:
            fb = None
            flen = 0
        else:
            fb = file_path.encode("utf-8")
            flen = len(fb)
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._scan_secret_content(
            tb, len(tb), fb, flen, self._byref(out_ptr), self._byref(out_len)
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc == EXT_FALSE:
            return None
        if rc == EXT_TRUE:
            return data.decode("utf-8")
        raise NativeExtensionError(f"pai_ext_scan_secret_content failed with code {rc}")

    def sanitize_header(self, header: str) -> str:
        hb = header.encode("utf-8")
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._sanitize_header(
            hb, len(hb), self._byref(out_ptr), self._byref(out_len)
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc != EXT_OK:
            raise NativeExtensionError(f"pai_ext_sanitize_header failed with code {rc}")
        return data.decode("utf-8")

    def sanitize_terminal_output(self, text: str) -> str:
        tb = text.encode("utf-8")
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._sanitize_terminal_output(
            tb, len(tb), self._byref(out_ptr), self._byref(out_len)
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc != EXT_OK:
            raise NativeExtensionError(
                f"pai_ext_sanitize_terminal_output failed with code {rc}"
            )
        return data.decode("utf-8")

    def sanitize_text_content(self, text: str, max_line_length: int = 4096) -> str:
        tb = text.encode("utf-8")
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._sanitize_text_content(
            tb, len(tb), max_line_length, self._byref(out_ptr), self._byref(out_len)
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc == EXT_ERR_INVALID_PARAM:
            raise ValueError(
                "Rust core bridge error (InvalidParameter): max_line_length must be between 1 and 1000000"
            )
        if rc != EXT_OK:
            raise NativeExtensionError(
                f"pai_ext_sanitize_text_content failed with code {rc}"
            )
        return data.decode("utf-8")

    def defang_envelope_markers(self, text: str, nonce: Optional[str] = None) -> str:
        tb = text.encode("utf-8")
        if nonce is None:
            nb = None
            nlen = 0
        else:
            nb = nonce.encode("utf-8")
            nlen = len(nb)
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._defang_envelope_markers(
            tb, len(tb), nb, nlen, self._byref(out_ptr), self._byref(out_len)
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc != EXT_OK:
            raise NativeExtensionError(
                f"pai_ext_defang_envelope_markers failed with code {rc}"
            )
        return data.decode("utf-8")

    def wrap_untrusted_envelope(
        self, content: str, header: Optional[str], nonce: str
    ) -> str:
        cb = content.encode("utf-8")
        if header is None:
            hb = None
            hlen = 0
        else:
            hb = header.encode("utf-8")
            hlen = len(hb)
        nb = nonce.encode("utf-8")
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._wrap_untrusted_envelope(
            cb,
            len(cb),
            hb,
            hlen,
            nb,
            len(nb),
            self._byref(out_ptr),
            self._byref(out_len),
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc != EXT_OK:
            raise NativeExtensionError(
                f"pai_ext_wrap_untrusted_envelope failed with code {rc}"
            )
        return data.decode("utf-8")

    def verify_ed25519_hex(
        self, public_key_hex: str, message_hex: str, signature_hex: str
    ) -> bool:
        pk_clean = public_key_hex.strip()
        sig_clean = signature_hex.strip()
        msg_clean = message_hex.strip()
        if len(pk_clean) != 64 or len(sig_clean) != 128 or (len(msg_clean) % 2) != 0:
            return False
        try:
            pk_bytes = bytes.fromhex(pk_clean)
            sig_bytes = bytes.fromhex(sig_clean)
            msg_bytes = bytes.fromhex(msg_clean)
        except ValueError:
            return False
        rc = self._verify_ed25519(
            pk_bytes,
            len(pk_bytes),
            msg_bytes,
            len(msg_bytes),
            sig_bytes,
            len(sig_bytes),
        )
        if rc == EXT_TRUE:
            return True
        if rc == EXT_FALSE:
            return False
        raise NativeExtensionError(f"pai_ext_verify_ed25519 failed with code {rc}")

    def bridge_call_json(self, req_bytes: bytes) -> bytes:
        out_ptr = self._c_void_p()
        out_len = self._c_size_t(0)
        rc = self._bridge_call_json(
            req_bytes, len(req_bytes), self._byref(out_ptr), self._byref(out_len)
        )
        data = self._take_bytes(out_ptr, out_len)
        if rc == EXT_ERR_PANIC:
            raise NativeExtensionError(
                "pai_ext_bridge_call_json panicked in native extension"
            )
        return data

    def handshake(self, expected_vectors_hash: Optional[str] = None) -> Dict[str, Any]:
        raw_resp = self.bridge_call_json(b'{"op":"handshake"}')
        try:
            resp = json.loads(raw_resp.decode("utf-8"))
        except Exception as exc:
            raise NativeExtensionError(
                f"Native extension handshake returned invalid JSON: {exc}"
            ) from exc
        if not isinstance(resp, dict) or resp.get("status") != "ok":
            raise NativeExtensionError(f"Native extension handshake rejected: {resp}")
        result = resp.get("result", {})
        if not isinstance(result, dict) or result.get("protocol_version") != 1:
            raise NativeExtensionError(
                f"Incompatible native extension protocol version: {result}"
            )
        if expected_vectors_hash is not None:
            ext_hash = result.get("conformance_vectors_hash")
            if ext_hash != expected_vectors_hash:
                raise NativeExtensionError(
                    f"Native extension was built with outdated vector set: "
                    f"ext={ext_hash} vs repo={expected_vectors_hash}. "
                    "Run `cargo build --release --manifest-path core/Cargo.toml`."
                )
        return result


_NATIVE_EXT_CACHE: Optional[NativeCoreExt] = None
_NATIVE_EXT_NOT_FOUND: bool = False


def reset_native_ext_cache() -> None:
    """Resets cached native extension handle, negative lookup state, and hash cache."""
    global _NATIVE_EXT_CACHE, _NATIVE_EXT_NOT_FOUND, _VERIFIED_EXT_HASH_CACHE
    _NATIVE_EXT_CACHE = None
    _NATIVE_EXT_NOT_FOUND = False
    _VERIFIED_EXT_HASH_CACHE = None


def load_native_ext(
    expected_vectors_hash: Optional[str] = None,
    sibling_binary_path: Optional[str] = None,
    vectors_hash_fn: Optional[Callable[[], str]] = None,
) -> Optional[NativeCoreExt]:
    """
    Discovers, verifies (SHA-256 pin + handshake), and returns the cached `NativeCoreExt`
    instance, or `None` if unavailable/disabled.

    Fail-closed behavior:
    - If `HUGUR_CORE_EXT` / `PAI_CORE_EXT` or `HUGUR_CORE_EXT_SHA256` / `PAI_CORE_EXT_SHA256`
      is explicitly set and validation fails, raises `NativeExtensionError` rather than
      silently falling back.
    """
    global _NATIVE_EXT_CACHE, _NATIVE_EXT_NOT_FOUND
    env = os.environ
    if "HUGUR_DISABLE_NATIVE_EXT" in env or "PAI_DISABLE_NATIVE_EXT" in env:
        if is_native_ext_disabled():
            return None

    ext = _NATIVE_EXT_CACHE
    if ext is not None:
        if "HUGUR_CORE_EXT_SHA256" in env or "PAI_CORE_EXT_SHA256" in env:
            verify_pinned_ext_hash(ext.lib_path)
        return ext

    if _NATIVE_EXT_NOT_FOUND:
        return None

    lib_name = native_ext_filename()
    explicit_ext = _env_first("HUGUR_CORE_EXT", "PAI_CORE_EXT")
    pinned_hash = _env_first("HUGUR_CORE_EXT_SHA256", "PAI_CORE_EXT_SHA256")

    if expected_vectors_hash is None and vectors_hash_fn is not None:
        expected_vectors_hash = vectors_hash_fn()

    # 1. Explicit path override (strict fail-closed)
    if explicit_ext:
        p = Path(explicit_ext).resolve()
        if not p.is_file():
            raise NativeExtensionError(
                f"Configured HUGUR_CORE_EXT/PAI_CORE_EXT='{explicit_ext}' does not exist"
            )
        cand_str = str(p)
        verify_pinned_ext_hash(cand_str)
        ext = NativeCoreExt(cand_str)
        ext.handshake(expected_vectors_hash=expected_vectors_hash)
        _NATIVE_EXT_CACHE = ext
        _NATIVE_EXT_NOT_FOUND = False
        return ext

    # 2. Candidate locations: sibling of verified core binary, then repo core/target/{release,debug}
    candidates: List[Path] = []
    if sibling_binary_path:
        try:
            sib = Path(sibling_binary_path).resolve().parent / lib_name
            candidates.append(sib)
        except Exception:
            pass

    root_dir = Path(__file__).resolve().parent.parent
    for target_dir in ("release", "debug"):
        cand = root_dir / "core" / "target" / target_dir / lib_name
        if cand not in candidates:
            candidates.append(cand)

    for c in candidates:
        if not c.is_file():
            continue
        cand_str = str(c)
        # If a pinned SHA-256 is set, fail closed immediately on mismatch
        if pinned_hash:
            verify_pinned_ext_hash(cand_str)
        try:
            ext = NativeCoreExt(cand_str)
            ext.handshake(expected_vectors_hash=expected_vectors_hash)
            _NATIVE_EXT_CACHE = ext
            _NATIVE_EXT_NOT_FOUND = False
            return ext
        except Exception as exc:
            logger.debug(
                "Native extension candidate %s failed load/handshake: %s", cand_str, exc
            )
            if pinned_hash:
                raise
            continue

    _NATIVE_EXT_NOT_FOUND = True
    return None
