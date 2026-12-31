use std::io::{BufRead, BufReader, Read};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::atomic::AtomicBool;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::platform_win32::{attach_child_to_kill_on_close_job, BridgeJobObject};
use crate::release_slots;

#[derive(serde::Serialize, Clone)]
pub(crate) struct BridgeConfig {
    pub(crate) port: u16,
    pub(crate) token: String,
}

pub(crate) struct AppState {
    pub(crate) bridge_child: Mutex<Option<Child>>,
    pub(crate) bridge_job: Mutex<Option<BridgeJobObject>>,
    pub(crate) close_to_tray: Mutex<bool>,
    pub(crate) bridge_port: Mutex<u16>,
    pub(crate) bridge_token: Mutex<String>,
    pub(crate) main_revealed: AtomicBool,
}

fn generate_token_with_rng<F, E>(fill_bytes: F) -> Result<String, String>
where
    F: FnOnce(&mut [u8]) -> Result<(), E>,
    E: std::fmt::Display,
{
    use std::fmt::Write;

    let mut buf = [0u8; 32];
    fill_bytes(&mut buf)
        .map_err(|err| format!("OS CSPRNG failed while generating bridge token: {err}"))?;

    let mut token = String::with_capacity(buf.len() * 2);
    for b in buf {
        let _ = write!(&mut token, "{:02x}", b);
    }
    Ok(token)
}

fn generate_token() -> Result<String, String> {
    generate_token_with_rng(getrandom::fill)
}

fn generate_token_or_panic() -> String {
    generate_token().unwrap_or_else(|err| {
        panic!("Fatal: cannot start HUGUR bridge without a cryptographically random token: {err}");
    })
}

fn local_appdata_install_roots_from(local_app: Option<&str>) -> Vec<PathBuf> {
    let Some(trimmed) = local_app.map(str::trim).filter(|s| !s.is_empty()) else {
        return Vec::new();
    };
    let base = Path::new(trimmed);
    ["HUGUR", "PAI"]
        .into_iter()
        .map(|prog| base.join("Programs").join(prog))
        .collect()
}

fn local_appdata_install_roots() -> Vec<PathBuf> {
    let local_app = std::env::var("LOCALAPPDATA").ok();
    local_appdata_install_roots_from(local_app.as_deref())
}

fn resolve_install_dir() -> Option<PathBuf> {
    for env_key in ["HUGUR_INSTALL_DIR", "PAI_INSTALL_DIR"] {
        if let Ok(val) = std::env::var(env_key) {
            let trimmed = val.trim();
            if !trimmed.is_empty() {
                return Some(PathBuf::from(trimmed));
            }
        }
    }
    for cand in local_appdata_install_roots() {
        if cand.is_dir() {
            return Some(cand);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            if parent.join("releases").join("current.json").is_file() {
                return Some(parent.to_path_buf());
            }
            if let Some(grand) = parent.parent() {
                if grand.join("releases").join("current.json").is_file() {
                    return Some(grand.to_path_buf());
                }
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            let base = Path::new(&home).join("Library/Application Support");
            for prog in ["HUGUR", "PAI"] {
                let cand = base.join(prog);
                if cand.is_dir() {
                    return Some(cand);
                }
            }
        }
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let xdg_base = std::env::var("XDG_DATA_HOME")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var("HOME")
                    .ok()
                    .map(|h| Path::new(&h).join(".local/share"))
            });
        if let Some(base) = xdg_base {
            for prog in ["HUGUR", "PAI"] {
                let cand = base.join(prog);
                if cand.is_dir() {
                    return Some(cand);
                }
            }
        }
    }
    None
}

pub(crate) fn resolve_active_version() -> String {
    if let Some(install_dir) = resolve_install_dir() {
        if let Some(v) = release_slots::resolve_version_from_root(&install_dir) {
            return v;
        }
    }
    for root in local_appdata_install_roots() {
        if let Some(v) = release_slots::resolve_version_from_root(&root) {
            return v;
        }
    }
    env!("CARGO_PKG_VERSION").to_string()
}

fn terminate_bridge_child(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

pub(crate) fn shutdown_bridge_child(state: &AppState) {
    if let Ok(mut lock) = state.bridge_child.lock() {
        if let Some(mut child) = lock.take() {
            terminate_bridge_child(&mut child);
        }
    }
}

fn has_explicit_install_dir_override() -> bool {
    ["HUGUR_INSTALL_DIR", "PAI_INSTALL_DIR"].iter().any(|k| {
        std::env::var(k)
            .ok()
            .map(|v| !v.trim().is_empty())
            .unwrap_or(false)
    })
}

fn resolve_python_path() -> PathBuf {
    let explicit_override = has_explicit_install_dir_override();
    if let Some(root) = resolve_install_dir() {
        let pyw = root.join("python/pythonw.exe");
        if pyw.is_file() {
            return pyw;
        }
        let py = root.join("python/python.exe");
        if py.is_file() {
            return py;
        }
    }
    if !explicit_override {
        for root in local_appdata_install_roots() {
            let pyw = root.join("python/pythonw.exe");
            if pyw.is_file() {
                return pyw;
            }
            let py = root.join("python/python.exe");
            if py.is_file() {
                return py;
            }
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            let p1 = parent.join("python/pythonw.exe");
            if p1.is_file() {
                return p1;
            }
            let p2 = parent.join("../python/pythonw.exe");
            if p2.is_file() {
                return p2;
            }
        }
    }
    PathBuf::from(if cfg!(windows) {
        "pythonw.exe"
    } else {
        "python3"
    })
}

fn normalize_script_path(path: &Path) -> PathBuf {
    if let Ok(canonical) = std::fs::canonicalize(path) {
        return canonical;
    }
    if path.is_absolute() {
        return path.to_path_buf();
    }
    std::env::current_dir()
        .map(|cwd| cwd.join(path))
        .unwrap_or_else(|_| path.to_path_buf())
}

fn script_working_dir(script: &Path) -> Option<&Path> {
    script.parent().filter(|p| !p.as_os_str().is_empty())
}

fn resolve_bridge_script() -> Option<(PathBuf, Option<PathBuf>)> {
    // 1. Prefer active immutable release slot listed in releases/current.json
    if let Some(install_dir) = resolve_install_dir() {
        if let Some((script, from_slot)) =
            release_slots::resolve_bridge_script_from_root(&install_dir)
        {
            if from_slot {
                let slot_dir = release_slots::resolve_active_release_dir(&install_dir);
                return Some((script, slot_dir));
            }
        }
    }

    // 2. Fallback to legacy flat install paths
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            let p0 = parent.join("bridge_server.py");
            if p0.is_file() {
                return Some((p0, None));
            }
            let p1 = parent.join("desktop/bridge_server.py");
            if p1.is_file() {
                return Some((p1, None));
            }
            let p2 = parent.join("../../../desktop/bridge_server.py");
            if p2.is_file() {
                return Some((p2, None));
            }
            let p3 = parent.join("../../../../desktop/bridge_server.py");
            if p3.is_file() {
                return Some((p3, None));
            }
            let p4 = parent.join("../../desktop/bridge_server.py");
            if p4.is_file() {
                return Some((p4, None));
            }
        }
    }
    let candidates = [
        "desktop/bridge_server.py",
        "../desktop/bridge_server.py",
        "../../desktop/bridge_server.py",
        "bridge_server.py",
    ];
    for c in &candidates {
        let p = Path::new(c);
        if p.is_file() {
            return Some((normalize_script_path(p), None));
        }
    }
    for root in local_appdata_install_roots() {
        if let Some((script, from_slot)) = release_slots::resolve_bridge_script_from_root(&root) {
            let slot_dir = if from_slot {
                release_slots::resolve_active_release_dir(&root)
            } else {
                None
            };
            return Some((script, slot_dir));
        }
    }
    None
}

const BRIDGE_STARTUP_TIMEOUT: Duration = Duration::from_secs(15);

fn parse_bridge_ready_port(line: &str) -> Option<u16> {
    let idx = line.find("PAI_BRIDGE_READY")?;
    let rest = &line[idx + "PAI_BRIDGE_READY".len()..];
    let val = serde_json::from_str::<serde_json::Value>(rest.trim()).ok()?;
    let port = val.get("port")?.as_u64()?;
    let port_u16 = u16::try_from(port).ok()?;
    if port_u16 == 0 {
        return None;
    }
    Some(port_u16)
}

fn wait_for_bridge_ready_port<R: Read + Send + 'static>(
    stdout: R,
    timeout: Duration,
) -> Option<u16> {
    let (tx, rx) = std::sync::mpsc::channel();
    let deadline = Instant::now().checked_add(timeout);
    std::thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line_buf = Vec::new();
        let mut found_port = None;
        loop {
            if deadline.is_some_and(|d| Instant::now() >= d) {
                break;
            }
            line_buf.clear();
            match reader.read_until(b'\n', &mut line_buf) {
                Ok(0) => break,
                Ok(_) => {
                    if deadline.is_some_and(|d| Instant::now() >= d) {
                        break;
                    }
                    let line = String::from_utf8_lossy(&line_buf);
                    if let Some(port) = parse_bridge_ready_port(&line) {
                        found_port = Some(port);
                        break;
                    }
                }
                Err(_) => break,
            }
        }

        let _ = tx.send(found_port);

        let mut buf = [0u8; 1024];
        let mut r = reader.into_inner();
        while let Ok(n) = r.read(&mut buf) {
            if n == 0 {
                break;
            }
        }
    });

    rx.recv_timeout(timeout).ok().flatten()
}

fn build_bridge_pythonpath(
    resolved_script: &Path,
    active_release_dir: Option<&Path>,
    existing_pythonpath: Option<&std::ffi::OsStr>,
) -> Option<std::ffi::OsString> {
    let mut entries: Vec<PathBuf> = Vec::new();
    let mut push_unique = |candidate: PathBuf| {
        if candidate.as_os_str().is_empty() {
            return;
        }
        if !entries.iter().any(|existing| existing == &candidate) {
            entries.push(candidate);
        }
    };

    if let Some(rel_dir) = active_release_dir {
        push_unique(rel_dir.to_path_buf());
    }

    if let Some(script_dir) = script_working_dir(resolved_script) {
        push_unique(script_dir.to_path_buf());
        let is_desktop_dir = script_dir
            .file_name()
            .and_then(|name| name.to_str())
            .map(|name| name.eq_ignore_ascii_case("desktop"))
            .unwrap_or(false);
        if is_desktop_dir {
            if let Some(repo_root) = script_dir.parent().filter(|p| !p.as_os_str().is_empty()) {
                push_unique(repo_root.to_path_buf());
            }
        }
    }

    if let Some(existing) = existing_pythonpath {
        if !existing.is_empty() {
            for path in std::env::split_paths(existing) {
                push_unique(path);
            }
        }
    }

    if entries.is_empty() {
        return None;
    }
    std::env::join_paths(entries).ok()
}

// Pass package root and script path strictly via sys.argv (no code interpolation).
// Works identically on standard Python and Windows embeddable Python (where ._pth ignores PYTHONPATH).
const BRIDGE_BOOTSTRAP_CODE: &str = "import runpy, sys; root, script = sys.argv[1], sys.argv[2]; sys.argv = [script] + sys.argv[3:]; sys.path.insert(0, root); runpy.run_path(script, run_name='__main__')";

fn bridge_package_root(script: &Path) -> Option<PathBuf> {
    let script_dir = script_working_dir(script)?;
    if script_dir.file_name().and_then(|n| n.to_str()) == Some("desktop") {
        if let Some(parent) = script_dir.parent() {
            if !parent.as_os_str().is_empty() {
                return Some(parent.to_path_buf());
            }
        }
    }
    Some(script_dir.to_path_buf())
}

fn spawn_bridge_once(
    script: &Path,
    active_release_dir: Option<&Path>,
) -> (Option<Child>, Option<BridgeJobObject>, u16, String, bool) {
    let token = generate_token_or_panic();
    let py_bin = resolve_python_path();
    let host_pid = std::process::id().to_string();

    let resolved_script = if script.is_relative() {
        normalize_script_path(script)
    } else {
        script.to_path_buf()
    };

    let mut cmd = Command::new(&py_bin);
    if let Some(package_root) = bridge_package_root(&resolved_script) {
        cmd.arg("-c");
        cmd.arg(BRIDGE_BOOTSTRAP_CODE);
        cmd.arg(&package_root);
        cmd.arg(&resolved_script);
        cmd.current_dir(&package_root);
    } else {
        cmd.arg(&resolved_script);
        if let Some(script_dir) = script_working_dir(&resolved_script) {
            cmd.current_dir(script_dir);
        }
    }
    cmd.arg("--port");
    cmd.arg("0");
    cmd.arg("--parent-pid");
    cmd.arg(&host_pid);
    cmd.env("PAI_BRIDGE_TOKEN", &token);
    cmd.env("PYTHONDONTWRITEBYTECODE", "1");
    cmd.env("HUGUR_APP_PID", std::process::id().to_string());
    cmd.env("PAI_PARENT_PID", &host_pid);
    cmd.env("PAI_APP_PID", &host_pid);
    if let Ok(exe) = std::env::current_exe() {
        cmd.env("PAI_LAUNCH_EXE", &exe);
        cmd.env("HUGUR_APP_EXE", exe);
    }
    if let Some(rel_dir) = active_release_dir {
        cmd.env("PAI_ACTIVE_RELEASE_DIR", rel_dir);
    } else {
        cmd.env_remove("PAI_ACTIVE_RELEASE_DIR");
    }

    let existing_pythonpath = std::env::var_os("PYTHONPATH");
    if let Some(pythonpath) = build_bridge_pythonpath(
        &resolved_script,
        active_release_dir,
        existing_pythonpath.as_deref(),
    ) {
        cmd.env("PYTHONPATH", pythonpath);
    }
    #[cfg(windows)]
    cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    cmd.stdout(std::process::Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(_) => return (None, None, 8765, token, false),
    };

    let job_guard = attach_child_to_kill_on_close_job(&child);
    let ready_port = child
        .stdout
        .take()
        .and_then(|stdout| wait_for_bridge_ready_port(stdout, BRIDGE_STARTUP_TIMEOUT));

    let Some(actual_port) = ready_port else {
        terminate_bridge_child(&mut child);
        return (None, None, 8765, token, false);
    };

    (Some(child), job_guard, actual_port, token, true)
}

pub(crate) fn spawn_bridge_daemon() -> (Option<Child>, Option<BridgeJobObject>, u16, String) {
    let install_dir = resolve_install_dir();

    for attempt in 0..2 {
        let (script, active_rel) = match resolve_bridge_script() {
            Some(pair) => pair,
            None => return (None, None, 8765, generate_token_or_panic()),
        };

        let (child, job, port, token, ready) = spawn_bridge_once(&script, active_rel.as_deref());
        if ready {
            if let Some(ref root) = install_dir {
                let _ = release_slots::prune_old_releases(root);
            }
            return (child, job, port, token);
        }

        // Automatic rollback if a newly activated release slot failed readiness check
        if attempt == 0 && active_rel.is_some() {
            if let Some(ref root) = install_dir {
                if let Some(prev) = release_slots::rollback_current_release(root) {
                    eprintln!(
                        "[Tauri] Bridge readiness failed; rolled back active release to v{prev}."
                    );
                    continue;
                }
            }
        }
        break;
    }

    (None, None, 8765, generate_token_or_panic())
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[test]
    fn test_generate_token_format_and_uniqueness() {
        let tok1 = generate_token().expect("OS CSPRNG should produce a bridge token");
        let tok2 = generate_token().expect("OS CSPRNG should produce a second bridge token");

        assert_eq!(
            tok1.len(),
            64,
            "bridge token must be 64 hex characters (256 bits)"
        );
        assert_eq!(
            tok2.len(),
            64,
            "bridge token must be 64 hex characters (256 bits)"
        );
        assert!(
            tok1.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
            "bridge token must contain only lowercase hex characters"
        );
        assert!(
            tok2.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
            "bridge token must contain only lowercase hex characters"
        );
        assert!(
            !tok1.starts_with("pai_tok_"),
            "bridge token must never use the legacy predictable pai_tok_ prefix"
        );
        assert!(
            !tok2.starts_with("pai_tok_"),
            "bridge token must never use the legacy predictable pai_tok_ prefix"
        );
        assert_ne!(tok1, tok2, "consecutive bridge tokens must be distinct");
    }

    #[test]
    fn test_generate_token_fails_closed_on_rng_error() {
        let err = generate_token_with_rng(|_buf| Err::<(), _>("simulated CSPRNG failure"))
            .expect_err("generate_token must fail closed when the OS CSPRNG returns an error");

        assert!(
            err.contains("OS CSPRNG failed"),
            "error message should explain the CSPRNG failure: {err}"
        );
        assert!(
            err.contains("simulated CSPRNG failure"),
            "error message should preserve the underlying RNG error: {err}"
        );
    }

    #[test]
    fn test_generate_token_hex_encoding() {
        let tok = generate_token_with_rng(|buf| {
            for (i, byte) in buf.iter_mut().enumerate() {
                *byte = i as u8;
            }
            Ok::<(), std::convert::Infallible>(())
        })
        .expect("deterministic RNG fill should succeed");

        assert_eq!(
            tok,
            "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
        );
    }

    #[test]
    fn parse_bridge_ready_port_accepts_valid_payloads() {
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 8765}"#),
            Some(8765)
        );
        assert_eq!(
            parse_bridge_ready_port(r#"[info] PAI_BRIDGE_READY {"port": 49152, "ok": true}"#),
            Some(49152)
        );
    }

    #[test]
    fn parse_bridge_ready_port_rejects_invalid_and_out_of_range_payloads() {
        assert_eq!(parse_bridge_ready_port("unrelated log line"), None);
        assert_eq!(parse_bridge_ready_port("PAI_BRIDGE_READY not-json"), None);
        assert_eq!(parse_bridge_ready_port(r#"PAI_BRIDGE_READY {}"#), None);
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 0}"#),
            None
        );
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 70000}"#),
            None
        );
    }

    #[test]
    fn resolve_python_path_returns_executable_name() {
        let py = resolve_python_path();
        let file_name = py.file_name().and_then(|n| n.to_str()).unwrap_or_default();
        assert!(
            matches!(file_name, "pythonw.exe" | "python.exe" | "python3"),
            "unexpected python executable name: {file_name}"
        );
    }

    #[test]
    fn bridge_config_serializes_port_and_token() {
        let cfg = BridgeConfig {
            port: 9123,
            token: "test-token".to_string(),
        };
        let val = serde_json::to_value(&cfg).expect("serialize BridgeConfig");
        assert_eq!(val["port"], 9123);
        assert_eq!(val["token"], "test-token");
    }

    #[test]
    fn normalize_script_path_resolves_existing_and_fallback_relative_paths() {
        let existing_rel = Path::new("src/main.rs");
        assert!(
            existing_rel.is_file(),
            "expected src/main.rs to exist relative to crate manifest dir"
        );
        let resolved_existing = normalize_script_path(existing_rel);
        assert!(
            resolved_existing.is_absolute(),
            "existing relative script path must be normalized to an absolute path: {:?}",
            resolved_existing
        );
        assert!(resolved_existing.ends_with(existing_rel));
        assert!(script_working_dir(&resolved_existing).is_some());

        let missing_nested = Path::new("desktop/nonexistent_bridge_server.py");
        let resolved_nested = normalize_script_path(missing_nested);
        assert!(
            resolved_nested.is_absolute(),
            "fallback relative path must join with current_dir when canonicalize fails: {:?}",
            resolved_nested
        );
        assert!(resolved_nested.ends_with(missing_nested));
        assert!(script_working_dir(&resolved_nested).is_some());

        let bare_filename = Path::new("nonexistent_bridge_server.py");
        assert_eq!(
            script_working_dir(bare_filename),
            None,
            "bare relative filename must not produce an empty working directory"
        );
        let resolved_bare = normalize_script_path(bare_filename);
        assert!(resolved_bare.is_absolute());
        assert!(
            script_working_dir(&resolved_bare).is_some(),
            "normalized bare filename must have a non-empty parent directory"
        );

        let abs_missing = std::env::temp_dir().join("hugur_nonexistent_bridge_server.py");
        let resolved_abs = normalize_script_path(&abs_missing);
        assert_eq!(resolved_abs, abs_missing);
    }

    #[test]
    fn bridge_package_root_resolves_repo_and_flat_slot_layouts() {
        let repo_script = Path::new("/opt/hugur/desktop/bridge_server.py");
        assert_eq!(
            bridge_package_root(repo_script),
            Some(PathBuf::from("/opt/hugur"))
        );

        let flat_slot_script = Path::new("/opt/hugur/releases/1.5.4-beta.10/bridge_server.py");
        assert_eq!(
            bridge_package_root(flat_slot_script),
            Some(PathBuf::from("/opt/hugur/releases/1.5.4-beta.10"))
        );

        let bare_filename = Path::new("bridge_server.py");
        assert_eq!(bridge_package_root(bare_filename), None);

        assert!(
            !BRIDGE_BOOTSTRAP_CODE.contains('{') && !BRIDGE_BOOTSTRAP_CODE.contains('}'),
            "bootstrap snippet must remain a static constant without path interpolation"
        );
    }

    #[cfg(target_os = "linux")]
    pub(crate) fn is_linux_zombie(pid: u32) -> bool {
        let status_path = format!("/proc/{pid}/status");
        match std::fs::read_to_string(status_path) {
            Ok(content) => content
                .lines()
                .any(|line| line.starts_with("State:") && line.contains("Z (zombie)")),
            Err(_) => false,
        }
    }

    pub(crate) fn spawn_long_running_test_child() -> Child {
        #[cfg(unix)]
        {
            Command::new("sleep")
                .arg("60")
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn sleep child")
        }
        #[cfg(windows)]
        {
            Command::new("ping")
                .args(["-n", "60", "127.0.0.1"])
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn ping child")
        }
    }

    fn spawn_immediate_exit_test_child() -> Child {
        #[cfg(unix)]
        {
            Command::new("true")
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn true child")
        }
        #[cfg(windows)]
        {
            Command::new("cmd")
                .args(["/C", "exit", "0"])
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn cmd exit child")
        }
    }

    #[test]
    fn terminate_bridge_child_kills_and_reaps_running_process() {
        let mut child = spawn_long_running_test_child();
        let pid = child.id();

        terminate_bridge_child(&mut child);

        let status = child
            .try_wait()
            .expect("try_wait after terminate_bridge_child should succeed");
        assert!(
            status.is_some(),
            "killed child process must be reaped with an exit status"
        );
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "reaped child pid {pid} must not remain in zombie state"
        );
        let _ = pid;
    }

    struct ChannelReader {
        rx: std::sync::mpsc::Receiver<Vec<u8>>,
        buf: std::io::Cursor<Vec<u8>>,
        eof_tx: Option<std::sync::mpsc::Sender<()>>,
    }

    impl ChannelReader {
        fn new() -> (
            std::sync::mpsc::Sender<Vec<u8>>,
            Self,
            std::sync::mpsc::Receiver<()>,
        ) {
            let (tx, rx) = std::sync::mpsc::channel();
            let (eof_tx, eof_rx) = std::sync::mpsc::channel();
            (
                tx,
                Self {
                    rx,
                    buf: std::io::Cursor::new(Vec::new()),
                    eof_tx: Some(eof_tx),
                },
                eof_rx,
            )
        }
    }

    impl Read for ChannelReader {
        fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
            loop {
                let n = self.buf.read(out)?;
                if n > 0 {
                    return Ok(n);
                }
                match self.rx.recv() {
                    Ok(chunk) => {
                        self.buf = std::io::Cursor::new(chunk);
                    }
                    Err(_) => {
                        if let Some(eof_tx) = self.eof_tx.take() {
                            let _ = eof_tx.send(());
                        }
                        return Ok(0);
                    }
                }
            }
        }
    }

    #[test]
    fn wait_for_bridge_ready_port_returns_port_and_drains_stdout() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        tx.send(b"[boot] starting bridge\nPAI_BRIDGE_READY {\"port\": 9876}\n".to_vec())
            .expect("send ready line");

        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(2));
        assert_eq!(port, Some(9876));

        tx.send(b"[info] subsequent bridge output\n".to_vec())
            .expect("send post-ready output");
        drop(tx);

        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "background reader thread must continue draining stdout until EOF"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_returns_none_on_early_eof() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        tx.send(b"[boot] bridge crashed before ready\n".to_vec())
            .expect("send non-ready line");
        drop(tx);

        let start = std::time::Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(5));
        assert_eq!(port, None);
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "early EOF should return promptly without waiting for the startup timeout"
        );
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "reader thread should observe EOF and exit"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_times_out_on_stalled_pipe() {
        let (tx, reader, eof_rx) = ChannelReader::new();

        let start = std::time::Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_millis(60));
        assert_eq!(port, None);
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "stalled stdout pipe must unblock after timeout"
        );

        // Simulate child termination closing the write end of stdout.
        drop(tx);
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "closing the stalled pipe must allow the background reader thread to exit"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_times_out_on_mid_line_stall() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        // Send a partial line without a trailing newline and keep the pipe open.
        tx.send(b"PAI_BRIDGE_READY {\"port\": 9876}".to_vec())
            .expect("send partial line");

        let start = std::time::Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_millis(60));
        assert_eq!(port, None);
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "mid-line stall without newline must still unblock after timeout"
        );

        drop(tx);
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "closing the stalled pipe must allow the background reader thread to exit"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_handles_verbose_preamble_and_drains_stdout() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        let mut payload = Vec::new();
        for i in 0..45 {
            payload.extend_from_slice(format!("[boot] preamble line {i}\n").as_bytes());
        }
        payload.extend_from_slice(b"PAI_BRIDGE_READY {\"port\": 54321}\n");
        tx.send(payload)
            .expect("send verbose preamble and ready line");

        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(2));
        assert_eq!(port, Some(54321));

        tx.send(b"[info] post-ready output after verbose preamble\n".to_vec())
            .expect("send post-ready output");
        drop(tx);

        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "background reader thread must continue draining stdout until EOF"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_ignores_non_utf8_preamble_lines() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        let mut payload = Vec::new();
        for i in 0..35 {
            payload.extend_from_slice(format!("[boot] preamble line {i} ").as_bytes());
            payload.extend_from_slice(b"\xff\xfe non-utf8\n");
        }
        payload.extend_from_slice(b"PAI_BRIDGE_READY {\"port\": 54322}\n");
        tx.send(payload)
            .expect("send non-utf8 preamble and ready line");

        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(2));
        assert_eq!(port, Some(54322));

        drop(tx);
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "background reader thread must drain stdout until EOF after non-utf8 preamble"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_times_out_on_continuous_non_ready_output() {
        use std::sync::atomic::Ordering;

        let (tx, reader, eof_rx) = ChannelReader::new();
        let stop = std::sync::Arc::new(AtomicBool::new(false));
        let stop_producer = std::sync::Arc::clone(&stop);
        let producer = std::thread::spawn(move || {
            let mut i = 0usize;
            while !stop_producer.load(Ordering::Relaxed) {
                if tx
                    .send(format!("[boot] noisy startup line {i}\n").into_bytes())
                    .is_err()
                {
                    break;
                }
                i += 1;
                std::thread::sleep(Duration::from_millis(1));
            }
        });

        let start = Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_millis(80));
        let elapsed = start.elapsed();

        stop.store(true, Ordering::Relaxed);
        let _ = producer.join();

        assert_eq!(port, None);
        assert!(
            elapsed < Duration::from_secs(2),
            "continuous non-ready stdout output must unblock after timeout"
        );
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "closing the pipe after timeout must allow the background reader thread to exit"
        );
    }

    #[test]
    fn terminate_bridge_child_reaps_already_exited_process() {
        let mut child = spawn_immediate_exit_test_child();
        let pid = child.id();
        std::thread::sleep(Duration::from_millis(50));

        terminate_bridge_child(&mut child);

        let status = child
            .try_wait()
            .expect("try_wait after reaping already-exited child should succeed");
        assert!(
            status.is_some(),
            "already-exited child process must still be reaped"
        );
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "already-exited child pid {pid} must not remain in zombie state"
        );
        let _ = pid;
    }

    #[test]
    fn local_appdata_install_roots_from_skips_none_empty_and_whitespace() {
        assert!(local_appdata_install_roots_from(None).is_empty());
        assert!(local_appdata_install_roots_from(Some("")).is_empty());
        assert!(local_appdata_install_roots_from(Some("   ")).is_empty());
        assert!(local_appdata_install_roots_from(Some("\t\r\n ")).is_empty());
    }

    #[test]
    fn local_appdata_install_roots_from_returns_hugur_before_pai() {
        let roots = local_appdata_install_roots_from(Some("/mock/localappdata"));
        assert_eq!(
            roots,
            vec![
                PathBuf::from("/mock/localappdata")
                    .join("Programs")
                    .join("HUGUR"),
                PathBuf::from("/mock/localappdata")
                    .join("Programs")
                    .join("PAI"),
            ]
        );

        let trimmed_roots = local_appdata_install_roots_from(Some("  /mock/localappdata\t "));
        assert_eq!(trimmed_roots, roots);
    }

    pub(crate) fn make_test_app_state(bridge_child: Option<Child>) -> AppState {
        AppState {
            bridge_child: Mutex::new(bridge_child),
            bridge_job: Mutex::new(None),
            close_to_tray: Mutex::new(true),
            bridge_port: Mutex::new(0),
            bridge_token: Mutex::new(String::new()),
            main_revealed: AtomicBool::new(false),
        }
    }

    #[test]
    fn shutdown_bridge_child_kills_reaps_and_clears_stored_child() {
        let child = spawn_long_running_test_child();
        let pid = child.id();
        let state = make_test_app_state(Some(child));

        shutdown_bridge_child(&state);

        assert!(
            state
                .bridge_child
                .lock()
                .expect("lock bridge_child after shutdown")
                .is_none(),
            "shutdown_bridge_child must take and clear the stored child process"
        );
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "terminated child pid {pid} must not remain in zombie state"
        );
        let _ = pid;
    }

    #[test]
    fn shutdown_bridge_child_handles_empty_mutex_cleanly() {
        let state = make_test_app_state(None);

        shutdown_bridge_child(&state);

        assert!(
            state
                .bridge_child
                .lock()
                .expect("lock empty bridge_child after shutdown")
                .is_none(),
            "empty bridge_child mutex must remain None after shutdown_bridge_child"
        );
    }

    #[test]
    fn build_bridge_pythonpath_orders_repository_desktop_layout_ahead_of_existing() {
        let repo = PathBuf::from("/workspace/Project-HUGUR");
        let desktop_dir = repo.join("desktop");
        let script = desktop_dir.join("bridge_server.py");
        let existing = std::env::join_paths([
            PathBuf::from("/custom/site-packages"),
            repo.clone(),
            PathBuf::from("/extra/lib"),
        ])
        .expect("join existing paths");

        let built = build_bridge_pythonpath(&script, None, Some(existing.as_os_str()))
            .expect("PYTHONPATH should be built");
        let parts: Vec<PathBuf> = std::env::split_paths(&built).collect();

        assert_eq!(
            parts,
            vec![
                desktop_dir,
                repo,
                PathBuf::from("/custom/site-packages"),
                PathBuf::from("/extra/lib"),
            ]
        );
    }

    #[test]
    fn build_bridge_pythonpath_places_flat_release_slot_first_without_parent_leak() {
        let slot = PathBuf::from("/install/HUGUR/releases/1.5.4");
        let script = slot.join("bridge_server.py");
        let existing =
            std::env::join_paths([PathBuf::from("/install/HUGUR")]).expect("join existing paths");

        let built = build_bridge_pythonpath(&script, Some(&slot), Some(existing.as_os_str()))
            .expect("PYTHONPATH should be built");
        let parts: Vec<PathBuf> = std::env::split_paths(&built).collect();

        assert_eq!(parts, vec![slot, PathBuf::from("/install/HUGUR")]);
    }

    #[test]
    fn build_bridge_pythonpath_places_nested_desktop_release_slot_first() {
        let slot = PathBuf::from("/install/HUGUR/releases/1.5.4");
        let script_dir = slot.join("desktop");
        let script = script_dir.join("bridge_server.py");

        let built =
            build_bridge_pythonpath(&script, Some(&slot), None).expect("PYTHONPATH should build");
        let parts: Vec<PathBuf> = std::env::split_paths(&built).collect();

        assert_eq!(parts, vec![slot, script_dir]);
    }
}
