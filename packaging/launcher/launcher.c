/*
 * Personal Agentic AI (PAI) / HUGUR AI - Native Windows Launcher (hugur.exe / pai.exe)
 *
 * Responsibilities:
 *  1. Resolve installation root relative to launcher location (bin\pai.exe or pai.exe).
 *  2. Read manifest.json and manifest.sig and verify Ed25519 signature in-process against
 *     non-revoked embedded trust-root keys (research/trust.json) before parsing.
 *  3. Parse manifest.json strictly (jsmn JSMN_STRICT; rejects duplicate keys, traversal
 *     segments, and malformed digests).
 *  4. Verify SHA-256 digests (via Windows BCrypt) from the signed manifest for:
 *     - bin\pai-core.exe
 *     - research\hugur.py (or research\pai.py)
 *     - python\python.exe (when using embedded Python runtime)
 *     before calling CreateProcessW (fail-closed).
 *  5. Enforce security boundary:
 *     - Set PAI_CORE_BIN to <install_root>\bin\pai-core.exe.
 *     - Set PAI_CORE_SHA256 to the signed pinned hash (overrides user environment, Finding BE).
 *     - Set PAI_INSTALL_DIR to <install_root>.
 *     - Clear dangerous Python variables: PYTHONPATH, PYTHONHOME, PYTHONSTARTUP.
 *  6. Discover Python runtime:
 *     - Production / release: requires embedded runtime at <install_root>\python\python.exe.
 *     - Developer opt-in: system Python enabled only with PAI_ALLOW_SYSTEM_PYTHON=1 (with -E -s).
 *  7. Inherit caller's working directory (lpCurrentDirectory = NULL, Finding BM).
 *  8. Ignore Ctrl-C in launcher so Python child handles KeyboardInterrupt (Finding BT).
 *  9. Set safe DLL search order (Finding BS).
 * 10. Invoke python.exe -B research\<hugur|pai>.py %* forwarding all arguments and exit codes.
 *
 * Zero external DLL dependencies. Uses only standard Windows APIs (kernel32, bcrypt).
 */

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif

#include <windows.h>
#include <bcrypt.h>
#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#include "manifest_parser.h"
#include "trust_keys.h"

#define PAI_MAX_PATH 32768
#define SHA256_HEX_LEN 64
#define SHA256_BYTE_LEN 32
#define PAI_MAX_SIG_BYTES 512u

/* Helper: print wide error message to stderr */
static void print_error(const wchar_t *msg) {
    fwprintf(stderr, L"[PAI Launcher Error] %ls\n", msg);
    fflush(stderr);
}

/* Helper: bounds-checked wide string append (avoids MSVCRT vs ISO C99 swprintf signature differences) */
static BOOL wbuf_append(wchar_t *dst, size_t dst_cap, size_t *pos, const wchar_t *src) {
    if (!dst || !pos || !src || *pos >= dst_cap) {
        return FALSE;
    }
    size_t slen = wcslen(src);
    if (slen >= dst_cap - *pos) {
        return FALSE;
    }
    memcpy(dst + *pos, src, slen * sizeof(wchar_t));
    *pos += slen;
    dst[*pos] = L'\0';
    return TRUE;
}

/* Helper: join base path and relative suffix with backslash into dst */
static BOOL join_wide_path(wchar_t *dst, size_t dst_cap, const wchar_t *base, const wchar_t *suffix) {
    if (!dst || dst_cap == 0 || !base || !suffix) {
        return FALSE;
    }
    size_t pos = 0;
    dst[0] = L'\0';
    return wbuf_append(dst, dst_cap, &pos, base) &&
           wbuf_append(dst, dst_cap, &pos, L"\\") &&
           wbuf_append(dst, dst_cap, &pos, suffix);
}

/* Check if file exists */
static BOOL file_exists(const wchar_t *path) {
    DWORD attr = GetFileAttributesW(path);
    return (attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY));
}

/* Helper: read entire file into heap buffer (up to max_bytes) */
static BOOL read_file_bytes(const wchar_t *path, size_t max_bytes,
                            uint8_t **buf_out, size_t *len_out) {
    HANDLE hFile = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL,
                               OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, NULL);
    if (hFile == INVALID_HANDLE_VALUE) {
        return FALSE;
    }

    LARGE_INTEGER size;
    if (!GetFileSizeEx(hFile, &size) || size.QuadPart <= 0 ||
        (uint64_t)size.QuadPart > (uint64_t)max_bytes) {
        CloseHandle(hFile);
        return FALSE;
    }

    DWORD file_size = (DWORD)size.QuadPart;
    uint8_t *buf = (uint8_t *)malloc((size_t)file_size + 1u);
    if (!buf) {
        CloseHandle(hFile);
        return FALSE;
    }

    DWORD total_read = 0;
    while (total_read < file_size) {
        DWORD chunk_read = 0;
        if (!ReadFile(hFile, buf + total_read, file_size - total_read, &chunk_read, NULL) ||
            chunk_read == 0) {
            free(buf);
            CloseHandle(hFile);
            return FALSE;
        }
        total_read += chunk_read;
    }

    CloseHandle(hFile);
    buf[file_size] = '\0';
    *buf_out = buf;
    *len_out = (size_t)file_size;
    return TRUE;
}

/* Helper: compute SHA-256 of a file using Windows BCrypt */
static BOOL compute_file_sha256(const wchar_t *path, char hex_out_lower[SHA256_HEX_LEN + 1]) {
    HANDLE hFile = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL,
                               OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, NULL);
    if (hFile == INVALID_HANDLE_VALUE) {
        return FALSE;
    }

    BCRYPT_ALG_HANDLE hAlg = NULL;
    BCRYPT_HASH_HANDLE hHash = NULL;
    NTSTATUS status = BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, NULL, 0);
    if (status != 0) {
        CloseHandle(hFile);
        return FALSE;
    }

    status = BCryptCreateHash(hAlg, &hHash, NULL, 0, NULL, 0, 0);
    if (status != 0) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        CloseHandle(hFile);
        return FALSE;
    }

    BYTE buffer[65536];
    DWORD bytesRead = 0;
    BOOL ok = TRUE;

    while (ReadFile(hFile, buffer, sizeof(buffer), &bytesRead, NULL) && bytesRead > 0) {
        status = BCryptHashData(hHash, buffer, bytesRead, 0);
        if (status != 0) {
            ok = FALSE;
            break;
        }
    }

    BYTE hash_bytes[SHA256_BYTE_LEN];
    if (ok) {
        status = BCryptFinishHash(hHash, hash_bytes, sizeof(hash_bytes), 0);
        if (status != 0) {
            ok = FALSE;
        }
    }

    BCryptDestroyHash(hHash);
    BCryptCloseAlgorithmProvider(hAlg, 0);
    CloseHandle(hFile);

    if (ok) {
        static const char HEX_DIGITS[] = "0123456789abcdef";
        for (int i = 0; i < SHA256_BYTE_LEN; i++) {
            hex_out_lower[i * 2]     = HEX_DIGITS[(hash_bytes[i] >> 4) & 0x0f];
            hex_out_lower[i * 2 + 1] = HEX_DIGITS[hash_bytes[i] & 0x0f];
        }
        hex_out_lower[SHA256_HEX_LEN] = '\0';
    }

    return ok;
}

/* Helper: convert short ASCII string to wide string safely */
static void ascii_to_wide(const char *src, wchar_t *dst, size_t dst_cap) {
    if (dst_cap == 0) {
        return;
    }
    size_t i = 0;
    for (; src[i] != '\0' && i + 1 < dst_cap; i++) {
        dst[i] = (wchar_t)(unsigned char)src[i];
    }
    dst[i] = L'\0';
}

/* Helper: ASCII case-insensitive prefix check on wide strings */
static BOOL wcs_starts_with_ascii_ci(const wchar_t *s, const char *prefix) {
    for (size_t i = 0; prefix[i] != '\0'; i++) {
        wchar_t wc = s[i];
        if (wc == L'\0' || wc > 0x7F) {
            return FALSE;
        }
        int c1 = tolower((int)(unsigned char)wc);
        int c2 = tolower((int)(unsigned char)prefix[i]);
        if (c1 != c2) {
            return FALSE;
        }
    }
    return TRUE;
}

/* Helper: verify a file on disk matches its expected SHA-256 in the verified manifest */
static BOOL verify_file_against_manifest(const char *manifest_json, size_t manifest_len,
                                         const char *rel_posix, const wchar_t *disk_path,
                                         const wchar_t *label,
                                         char expected_sha256_out[SHA256_HEX_LEN + 1]) {
    char expected_sha256[SHA256_HEX_LEN + 1];
    if (!pai_manifest_extract_file_sha256(manifest_json, manifest_len, rel_posix, expected_sha256)) {
        wchar_t rel_w[256];
        ascii_to_wide(rel_posix, rel_w, sizeof(rel_w) / sizeof(rel_w[0]));
        fwprintf(stderr, L"[PAI Launcher Error] Failed to read or parse %ls SHA-256 in manifest.json.\n", rel_w);
        fflush(stderr);
        return FALSE;
    }

    if (!file_exists(disk_path)) {
        fwprintf(stderr, L"[PAI Launcher Error] %ls not found at %ls.\n", label, disk_path);
        fflush(stderr);
        return FALSE;
    }

    char actual_sha256[SHA256_HEX_LEN + 1];
    if (!compute_file_sha256(disk_path, actual_sha256)) {
        fwprintf(stderr, L"[PAI Launcher Error] Failed to compute SHA-256 for %ls\n", disk_path);
        fflush(stderr);
        return FALSE;
    }

    if (strcmp(expected_sha256, actual_sha256) != 0) {
        wchar_t exp_w[SHA256_HEX_LEN + 1];
        wchar_t act_w[SHA256_HEX_LEN + 1];
        ascii_to_wide(expected_sha256, exp_w, SHA256_HEX_LEN + 1);
        ascii_to_wide(actual_sha256, act_w, SHA256_HEX_LEN + 1);
        fwprintf(stderr, L"[PAI Launcher Error] %ls SHA-256 verification failed (tampered or corrupt file).\n", label);
        fwprintf(stderr, L"  Expected: %ls\n  Actual:   %ls\n", exp_w, act_w);
        fflush(stderr);
        return FALSE;
    }

    if (expected_sha256_out) {
        memcpy(expected_sha256_out, expected_sha256, SHA256_HEX_LEN + 1);
    }
    return TRUE;
}

/* Helper: strip trailing component from path in-place */
static void strip_last_component(wchar_t *path) {
    size_t len = wcslen(path);
    while (len > 0 && (path[len - 1] == L'\\' || path[len - 1] == L'/')) {
        path[len - 1] = L'\0';
        len--;
    }
    while (len > 0 && path[len - 1] != L'\\' && path[len - 1] != L'/') {
        path[len - 1] = L'\0';
        len--;
    }
    while (len > 0 && (path[len - 1] == L'\\' || path[len - 1] == L'/')) {
        path[len - 1] = L'\0';
        len--;
    }
}

int wmain(int argc, wchar_t *argv[]) {
    /* Hardening: restrict DLL search order to System32 to prevent DLL hijacking (Finding BS) */
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32);

    /* Ignore Ctrl-C in launcher process so child Python process handles KeyboardInterrupt (Finding BT) */
    SetConsoleCtrlHandler(NULL, TRUE);

    /* 1. Locate launcher executable path */
    wchar_t exe_path[PAI_MAX_PATH];
    DWORD len = GetModuleFileNameW(NULL, exe_path, PAI_MAX_PATH);
    if (len == 0 || len >= PAI_MAX_PATH) {
        print_error(L"Failed to determine launcher executable path.");
        return 1;
    }

    /* 2. Determine installation root directory */
    wchar_t launcher_dir[PAI_MAX_PATH];
    wcsncpy(launcher_dir, exe_path, PAI_MAX_PATH - 1);
    launcher_dir[PAI_MAX_PATH - 1] = L'\0';
    strip_last_component(launcher_dir);

    wchar_t install_root[PAI_MAX_PATH];
    wchar_t manifest_path[PAI_MAX_PATH];

    /* Test if manifest.json is in parent directory (standard bin\pai.exe layout) */
    wchar_t parent_dir[PAI_MAX_PATH];
    wcsncpy(parent_dir, launcher_dir, PAI_MAX_PATH - 1);
    parent_dir[PAI_MAX_PATH - 1] = L'\0';
    strip_last_component(parent_dir);

    if (join_wide_path(manifest_path, PAI_MAX_PATH, parent_dir, L"manifest.json") &&
        file_exists(manifest_path)) {
        wcsncpy(install_root, parent_dir, PAI_MAX_PATH - 1);
        install_root[PAI_MAX_PATH - 1] = L'\0';
    } else {
        /* Test if manifest.json is in launcher_dir directly */
        if (join_wide_path(manifest_path, PAI_MAX_PATH, launcher_dir, L"manifest.json") &&
            file_exists(manifest_path)) {
            wcsncpy(install_root, launcher_dir, PAI_MAX_PATH - 1);
            install_root[PAI_MAX_PATH - 1] = L'\0';
        } else {
            print_error(L"Cannot locate manifest.json in installation root. Reinstallation required.");
            return 1;
        }
    }

    /* 3. Load manifest.json and manifest.sig and verify Ed25519 signature in-process (fail-closed) */
    wchar_t sig_path[PAI_MAX_PATH];
    if (!join_wide_path(sig_path, PAI_MAX_PATH, install_root, L"manifest.sig")) {
        print_error(L"Installation path exceeds maximum supported length.");
        return 1;
    }

    uint8_t *manifest_buf = NULL;
    size_t manifest_len = 0;
    if (!read_file_bytes(manifest_path, PAI_MAX_MANIFEST_BYTES, &manifest_buf, &manifest_len)) {
        fwprintf(stderr, L"[PAI Launcher Error] Failed to read manifest.json at %ls\n", manifest_path);
        fflush(stderr);
        return 1;
    }

    uint8_t *sig_buf = NULL;
    size_t sig_len = 0;
    if (!read_file_bytes(sig_path, PAI_MAX_SIG_BYTES, &sig_buf, &sig_len)) {
        free(manifest_buf);
        fwprintf(stderr, L"[PAI Launcher Error] manifest.sig missing or unreadable at %ls\n", sig_path);
        fflush(stderr);
        return 1;
    }

    if (!pai_verify_manifest_signature(manifest_buf, manifest_len,
                                       sig_buf, sig_len,
                                       PAI_TRUST_KEYS, PAI_TRUST_KEY_COUNT)) {
        free(sig_buf);
        free(manifest_buf);
        print_error(L"Ed25519 signature verification failed for manifest.json (tampered or untrusted release).");
        return 1;
    }
    free(sig_buf);
    sig_buf = NULL;

    /* 4. Strictly validate manifest.json structure (duplicate keys, traversal, digests) */
    const char *manifest_json = (const char *)manifest_buf;
    if (!pai_manifest_validate_strict(manifest_json, manifest_len)) {
        free(manifest_buf);
        print_error(L"manifest.json failed strict JSON / path / digest validation.");
        return 1;
    }

    /* Detect invoked CLI identity from executable filename (hugur.exe vs pai.exe) */
    const wchar_t *exe_basename = exe_path;
    for (const wchar_t *p = exe_path; *p; p++) {
        if (*p == L'\\' || *p == L'/') {
            exe_basename = p + 1;
        }
    }
    BOOL is_hugur_cli = wcs_starts_with_ascii_ci(exe_basename, "hugur");

    /* Fast-path: hugur/pai --version / -v (prints verified tag, e.g. pai v1.0.0-rc1, Finding BT & spec §13) */
    if (argc == 2 && (wcscmp(argv[1], L"--version") == 0 || wcscmp(argv[1], L"-v") == 0)) {
        char ver_ascii[64];
        if (pai_manifest_extract_tag_or_version(manifest_json, manifest_len, ver_ascii, sizeof(ver_ascii))) {
            wchar_t ver_w[64];
            size_t i = 0;
            for (; ver_ascii[i] != '\0' && i < 63; i++) {
                ver_w[i] = (wchar_t)(unsigned char)ver_ascii[i];
            }
            ver_w[i] = L'\0';
            wprintf(L"%ls %ls\n", is_hugur_cli ? L"hugur" : L"pai", ver_w);
            free(manifest_buf);
            return 0;
        }
        free(manifest_buf);
        print_error(L"Failed to extract tag or version from verified manifest.json.");
        return 1;
    }

    /* 5. Verify bin\pai-core.exe SHA-256 against signed manifest */
    wchar_t core_bin_path[PAI_MAX_PATH];
    if (!join_wide_path(core_bin_path, PAI_MAX_PATH, install_root, L"bin\\pai-core.exe")) {
        free(manifest_buf);
        print_error(L"Installation path exceeds maximum supported length.");
        return 1;
    }

    char expected_sha256[SHA256_HEX_LEN + 1];
    if (!verify_file_against_manifest(manifest_json, manifest_len,
                                      "bin/pai-core.exe", core_bin_path,
                                      L"pai-core binary", expected_sha256)) {
        free(manifest_buf);
        return 1;
    }

    /* 6. Resolve and verify research\hugur.py (for hugur.exe) or research\pai.py SHA-256 */
    wchar_t script_path[PAI_MAX_PATH];
    const char *script_rel = "research/pai.py";
    if (is_hugur_cli) {
        if (!join_wide_path(script_path, PAI_MAX_PATH, install_root, L"research\\hugur.py")) {
            free(manifest_buf);
            print_error(L"Installation path exceeds maximum supported length.");
            return 1;
        }
        if (file_exists(script_path)) {
            script_rel = "research/hugur.py";
        } else {
            if (!join_wide_path(script_path, PAI_MAX_PATH, install_root, L"research\\pai.py")) {
                free(manifest_buf);
                print_error(L"Installation path exceeds maximum supported length.");
                return 1;
            }
            script_rel = "research/pai.py";
        }
    } else {
        if (!join_wide_path(script_path, PAI_MAX_PATH, install_root, L"research\\pai.py")) {
            free(manifest_buf);
            print_error(L"Installation path exceeds maximum supported length.");
            return 1;
        }
        script_rel = "research/pai.py";
    }

    if (!verify_file_against_manifest(manifest_json, manifest_len,
                                      script_rel, script_path,
                                      L"research entrypoint", NULL)) {
        free(manifest_buf);
        return 1;
    }

    /* 7. Discover and verify Python runtime (Finding BN: embedded required in release; opt-in for system) */
    wchar_t python_exe[PAI_MAX_PATH];
    wchar_t embedded_python[PAI_MAX_PATH];
    if (!join_wide_path(embedded_python, PAI_MAX_PATH, install_root, L"python\\python.exe")) {
        free(manifest_buf);
        print_error(L"Installation path exceeds maximum supported length.");
        return 1;
    }

    BOOL use_system_opt_in = FALSE;

    if (file_exists(embedded_python)) {
        if (!verify_file_against_manifest(manifest_json, manifest_len,
                                          "python/python.exe", embedded_python,
                                          L"embedded python.exe", NULL)) {
            free(manifest_buf);
            return 1;
        }
        wcsncpy(python_exe, embedded_python, PAI_MAX_PATH - 1);
        python_exe[PAI_MAX_PATH - 1] = L'\0';
    } else {
        /* Check for explicit developer opt-in */
        wchar_t allow_sys[32];
        DWORD allow_len = GetEnvironmentVariableW(L"PAI_ALLOW_SYSTEM_PYTHON", allow_sys, 32);
        if (allow_len == 0 || wcscmp(allow_sys, L"1") != 0) {
            free(manifest_buf);
            fwprintf(stderr, L"[PAI Launcher Error] Embedded Python runtime not found at %ls.\n", embedded_python);
            fwprintf(stderr, L"  Release installations require bundled embedded Python.\n");
            fwprintf(stderr, L"  (Developers: set PAI_ALLOW_SYSTEM_PYTHON=1 to opt-in to system Python).\n");
            fflush(stderr);
            return 1;
        }

        /* Developer opt-in: discover system Python by absolute path on PATH */
        DWORD found = SearchPathW(NULL, L"python.exe", NULL, PAI_MAX_PATH, python_exe, NULL);
        if (found == 0 || found >= PAI_MAX_PATH) {
            free(manifest_buf);
            print_error(L"System Python not found on PATH.");
            return 1;
        }

        /* Verify discovered python_exe is an absolute path */
        if (python_exe[0] == L'.' || (python_exe[1] != L':' && (python_exe[0] != L'\\' || python_exe[1] != L'\\'))) {
            free(manifest_buf);
            print_error(L"Discovered Python path is not an absolute path; refusing for security.");
            return 1;
        }
        use_system_opt_in = TRUE;
    }

    free(manifest_buf);
    manifest_buf = NULL;

    /* 8. Enforce security environment and set PAI variables */
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONSTARTUP", NULL);
    SetEnvironmentVariableW(L"PYTHONDONTWRITEBYTECODE", L"1"); /* Prevent writing .pyc into __pycache__ (Finding CH) */

    wchar_t expected_sha256_w[SHA256_HEX_LEN + 1];
    for (int i = 0; i <= SHA256_HEX_LEN; i++) {
        expected_sha256_w[i] = (wchar_t)(unsigned char)expected_sha256[i];
    }

    SetEnvironmentVariableW(L"PAI_CORE_BIN", core_bin_path);
    SetEnvironmentVariableW(L"PAI_CORE_SHA256", expected_sha256_w);
    SetEnvironmentVariableW(L"PAI_INSTALL_DIR", install_root);

    /* 9. Parse command-line arguments to forward to python */
    const wchar_t *raw_cmdline = GetCommandLineW();
    const wchar_t *args_start = raw_cmdline;

    /* Skip argv[0] */
    if (*args_start == L'"') {
        args_start++;
        while (*args_start && *args_start != L'"') {
            args_start++;
        }
        if (*args_start == L'"') {
            args_start++;
        }
    } else {
        while (*args_start && *args_start != L' ' && *args_start != L'\t') {
            args_start++;
        }
    }

    /* Skip whitespace after argv[0] */
    while (*args_start == L' ' || *args_start == L'\t') {
        args_start++;
    }

    /*
     * Build command line:
     * If developer opt-in system Python: "<python_exe>" -E -s -B "<script_path>" <args>
     * If embedded Python:               "<python_exe>" -B "<script_path>" <args>
     */
    size_t cmdline_len = wcslen(python_exe) + wcslen(script_path) + wcslen(args_start) + 32;
    wchar_t *full_cmdline = (wchar_t *)malloc(cmdline_len * sizeof(wchar_t));
    if (!full_cmdline) {
        print_error(L"Out of memory allocating child process command line.");
        return 1;
    }

    size_t cmd_pos = 0;
    full_cmdline[0] = L'\0';
    BOOL cmd_ok = wbuf_append(full_cmdline, cmdline_len, &cmd_pos, L"\"") &&
                  wbuf_append(full_cmdline, cmdline_len, &cmd_pos, python_exe) &&
                  wbuf_append(full_cmdline, cmdline_len, &cmd_pos,
                              use_system_opt_in ? L"\" -E -s -B \"" : L"\" -B \"") &&
                  wbuf_append(full_cmdline, cmdline_len, &cmd_pos, script_path) &&
                  wbuf_append(full_cmdline, cmdline_len, &cmd_pos, L"\"");
    if (cmd_ok && *args_start) {
        cmd_ok = wbuf_append(full_cmdline, cmdline_len, &cmd_pos, L" ") &&
                 wbuf_append(full_cmdline, cmdline_len, &cmd_pos, args_start);
    }
    if (!cmd_ok) {
        free(full_cmdline);
        print_error(L"Failed to format child process command line.");
        return 1;
    }

    /* 10. Execute Python subprocess inheriting caller's working directory (lpCurrentDirectory = NULL, Finding BM) */
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));

    BOOL created = CreateProcessW(
        python_exe,       /* Application name */
        full_cmdline,     /* Command line */
        NULL,             /* Process attributes */
        NULL,             /* Thread attributes */
        TRUE,             /* Inherit handles (stdio) */
        0,                /* Creation flags */
        NULL,             /* Environment (inherits current process with our SetEnvironmentVariableW overrides) */
        NULL,             /* Working directory: NULL inherits caller's working directory! */
        &si,
        &pi
    );

    free(full_cmdline);

    if (!created) {
        DWORD err = GetLastError();
        fwprintf(stderr, L"[PAI Launcher Error] Failed to launch Python (error code %lu).\n", err);
        return 1;
    }

    /* Wait for child process to exit */
    WaitForSingleObject(pi.hProcess, INFINITE);

    DWORD exit_code = 0;
    GetExitCodeProcess(pi.hProcess, &exit_code);

    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);

    return (int)exit_code;
}
