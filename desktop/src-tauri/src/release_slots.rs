use serde::Serialize;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CurrentRelease {
    pub version: String,
    pub previous: Option<String>,
}

/// Returns true only for canonical SemVer strings safe to use as a release slot directory name.
pub fn is_safe_release_version(version: &str) -> bool {
    let s = version.trim();
    if s.is_empty() || s.len() > 128 {
        return false;
    }
    if s.contains("..") || s.contains('/') || s.contains('\\') || s.contains('\0') {
        return false;
    }
    let (core, pre) = match s.split_once('-') {
        Some((c, p)) => (c, Some(p)),
        None => (s, None),
    };
    let parts: Vec<&str> = core.split('.').collect();
    if parts.len() != 3
        || parts
            .iter()
            .any(|p| p.is_empty() || !p.bytes().all(|b| b.is_ascii_digit()))
    {
        return false;
    }
    if let Some(p) = pre {
        if p.is_empty() {
            return false;
        }
        let first = p.as_bytes()[0];
        if !first.is_ascii_alphanumeric() {
            return false;
        }
        if !p
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-')
        {
            return false;
        }
    }
    true
}

pub fn parse_current_release_json(content: &str) -> Option<CurrentRelease> {
    let parsed = serde_json::from_str::<serde_json::Value>(content).ok()?;
    let obj = parsed.as_object()?;
    let version = obj.get("version")?.as_str()?.trim().to_string();
    if !is_safe_release_version(&version) {
        return None;
    }
    let previous = obj
        .get("previous")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| is_safe_release_version(s));
    Some(CurrentRelease { version, previous })
}

pub fn is_real_slot_dir(path: &Path) -> bool {
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            let ft = meta.file_type();
            ft.is_dir() && !ft.is_symlink()
        }
        Err(_) => false,
    }
}

pub fn read_current_release(pai_dir: &Path) -> Option<CurrentRelease> {
    let curr_path = pai_dir.join("releases").join("current.json");
    let content = fs::read_to_string(curr_path).ok()?;
    let rel = parse_current_release_json(&content)?;
    let slot_dir = pai_dir.join("releases").join(&rel.version);
    if is_real_slot_dir(&slot_dir) {
        Some(rel)
    } else {
        None
    }
}

pub fn resolve_active_release_dir(pai_dir: &Path) -> Option<PathBuf> {
    let rel = read_current_release(pai_dir)?;
    let slot_dir = pai_dir.join("releases").join(&rel.version);
    if is_real_slot_dir(&slot_dir) {
        Some(slot_dir)
    } else {
        None
    }
}

/// Resolves `bridge_server.py` from `releases/current.json` first, then legacy flat paths.
/// Returns `(script_path, from_release_slot)`.
pub fn resolve_bridge_script_from_root(pai_dir: &Path) -> Option<(PathBuf, bool)> {
    if let Some(slot_dir) = resolve_active_release_dir(pai_dir) {
        for cand in [
            slot_dir.join("bridge_server.py"),
            slot_dir.join("desktop/bridge_server.py"),
        ] {
            if cand.is_file() {
                return Some((cand, true));
            }
        }
    }
    for cand in [
        pai_dir.join("bridge_server.py"),
        pai_dir.join("desktop/bridge_server.py"),
    ] {
        if cand.is_file() {
            return Some((cand, false));
        }
    }
    None
}

/// Resolves active version from `releases/current.json` first, falling back to legacy `VERSION` files.
pub fn resolve_version_from_root(pai_dir: &Path) -> Option<String> {
    if let Some(rel) = read_current_release(pai_dir) {
        return Some(rel.version);
    }
    for cand in [pai_dir.join("ui/VERSION"), pai_dir.join("VERSION")] {
        if let Ok(v) = fs::read_to_string(cand) {
            let trimmed = v.trim().to_string();
            if !trimmed.is_empty() {
                return Some(trimmed);
            }
        }
    }
    None
}

fn atomic_write_file(target: &Path, content: &str) -> std::io::Result<()> {
    let parent = target.parent().unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp_name = format!(
        ".{}.{}.{}.tmp",
        target
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("current.json"),
        std::process::id(),
        nanos
    );
    let tmp_path = parent.join(tmp_name);
    {
        let mut f = fs::File::create(&tmp_path)?;
        f.write_all(content.as_bytes())?;
        f.sync_all()?;
    }
    if let Err(err) = fs::rename(&tmp_path, target) {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }
    Ok(())
}

#[derive(Serialize)]
struct RollbackPayload<'a> {
    version: &'a str,
    previous: Option<&'a str>,
    rolled_back_from: &'a str,
    updated_at: u64,
}

/// Atomically reverts `releases/current.json` to `previous` without modifying `state.json`.
pub fn rollback_current_release(pai_dir: &Path) -> Option<String> {
    let cur = read_current_release(pai_dir)?;
    let prev = cur.previous?;
    if !is_safe_release_version(&prev) {
        return None;
    }
    let prev_dir = pai_dir.join("releases").join(&prev);
    if !is_real_slot_dir(&prev_dir) {
        return None;
    }
    let now_secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let rollback = RollbackPayload {
        version: &prev,
        previous: None,
        rolled_back_from: &cur.version,
        updated_at: now_secs,
    };
    let mut payload = serde_json::to_string_pretty(&rollback).ok()?;
    payload.push('\n');
    let curr_path = pai_dir.join("releases").join("current.json");
    atomic_write_file(&curr_path, &payload).ok()?;
    Some(prev)
}

/// Deletes `releases/<ver>/` directories other than the active and previous slots.
pub fn prune_old_releases(pai_dir: &Path) -> Vec<String> {
    let mut pruned = Vec::new();
    let cur = match read_current_release(pai_dir) {
        Some(c) => c,
        None => return pruned,
    };
    let releases_dir = pai_dir.join("releases");
    let entries = match fs::read_dir(&releases_dir) {
        Ok(e) => e,
        Err(_) => return pruned,
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let file_type = match entry.file_type() {
            Ok(ft) => ft,
            Err(_) => continue,
        };
        if !file_type.is_dir() || file_type.is_symlink() {
            continue;
        }
        let name = match entry.file_name().into_string() {
            Ok(n) => n,
            Err(_) => continue,
        };
        if name.starts_with(".staging-") || name == cur.version {
            continue;
        }
        if let Some(ref prev) = cur.previous {
            if &name == prev {
                continue;
            }
        }
        if fs::remove_dir_all(&path).is_ok() {
            pruned.push(name);
        }
    }
    pruned
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "hugur_rel_test_{}_{}_{}",
            label,
            std::process::id(),
            nanos
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn test_safe_release_version_validation() {
        assert!(is_safe_release_version("1.5.4"));
        assert!(is_safe_release_version("1.5.4-beta.1"));
        assert!(!is_safe_release_version("../evil"));
        assert!(!is_safe_release_version("1.5.4/../../etc"));
        assert!(!is_safe_release_version("1.5.4\\bad"));
        assert!(!is_safe_release_version(""));
    }

    #[test]
    fn test_resolve_release_slot_and_legacy_fallback() {
        let root = make_temp_dir("resolve");
        fs::write(root.join("VERSION"), "1.5.1").unwrap();
        fs::write(root.join("bridge_server.py"), "# legacy").unwrap();

        // Legacy fallback when releases/current.json is absent
        assert_eq!(resolve_version_from_root(&root).as_deref(), Some("1.5.1"));
        let (script, from_slot) = resolve_bridge_script_from_root(&root).unwrap();
        assert_eq!(script, root.join("bridge_server.py"));
        assert!(!from_slot);

        // Active release slot takes precedence
        let slot_dir = root.join("releases").join("1.5.5");
        fs::create_dir_all(&slot_dir).unwrap();
        fs::write(slot_dir.join("bridge_server.py"), "# slot").unwrap();
        fs::write(
            root.join("releases").join("current.json"),
            r#"{"version": "1.5.5", "previous": null}"#,
        )
        .unwrap();

        assert_eq!(resolve_version_from_root(&root).as_deref(), Some("1.5.5"));
        let (script2, from_slot2) = resolve_bridge_script_from_root(&root).unwrap();
        assert_eq!(script2, slot_dir.join("bridge_server.py"));
        assert!(from_slot2);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_rollback_and_prune_preserve_highest_seen() {
        let root = make_temp_dir("rollback_prune");
        let releases = root.join("releases");
        for ver in ["1.5.1", "1.5.2", "1.5.3"] {
            let d = releases.join(ver);
            fs::create_dir_all(&d).unwrap();
            fs::write(d.join("bridge_server.py"), format!("# {}", ver)).unwrap();
        }
        fs::create_dir_all(releases.join(".staging-1.5.4-tmp")).unwrap();
        fs::write(root.join("state.json"), r#"{"highest_seen": "1.5.3"}"#).unwrap();
        fs::write(
            releases.join("current.json"),
            r#"{"version": "1.5.3", "previous": "1.5.2"}"#,
        )
        .unwrap();

        // Prune deletes 1.5.1 but keeps active (1.5.3), previous (1.5.2), and .staging-*
        let pruned = prune_old_releases(&root);
        assert_eq!(pruned, vec!["1.5.1".to_string()]);
        assert!(!releases.join("1.5.1").exists());
        assert!(releases.join("1.5.2").is_dir());
        assert!(releases.join("1.5.3").is_dir());
        assert!(releases.join(".staging-1.5.4-tmp").is_dir());

        // Rollback reverts current.json to 1.5.2 and preserves state.json highest_seen
        let restored = rollback_current_release(&root);
        assert_eq!(restored.as_deref(), Some("1.5.2"));
        let cur = read_current_release(&root).unwrap();
        assert_eq!(cur.version, "1.5.2");
        assert_eq!(cur.previous, None);
        let state = fs::read_to_string(root.join("state.json")).unwrap();
        assert!(state.contains("1.5.3"));

        let _ = fs::remove_dir_all(&root);
    }

    fn create_dir_symlink(target: &Path, link: &Path) -> std::io::Result<()> {
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(target, link)
        }
        #[cfg(windows)]
        {
            std::os::windows::fs::symlink_dir(target, link)
        }
    }

    #[test]
    fn test_symlinked_release_slots_rejected() {
        let root = make_temp_dir("symlink_reject");
        let outside = make_temp_dir("symlink_outside");
        fs::write(outside.join("bridge_server.py"), "# outside").unwrap();

        let releases = root.join("releases");
        fs::create_dir_all(&releases).unwrap();

        let symlink_slot = releases.join("1.6.0");
        if let Err(err) = create_dir_symlink(&outside, &symlink_slot) {
            // Windows environments without Developer Mode or symlink privileges cannot create directory symlinks
            if cfg!(windows) {
                let _ = fs::remove_dir_all(&root);
                let _ = fs::remove_dir_all(&outside);
                return;
            }
            panic!("failed to create symlink for test: {}", err);
        }

        // Active slot pointing to a symlinked directory must be rejected
        assert!(!is_real_slot_dir(&symlink_slot));
        fs::write(
            releases.join("current.json"),
            r#"{"version": "1.6.0", "previous": null}"#,
        )
        .unwrap();
        assert_eq!(read_current_release(&root), None);
        assert_eq!(resolve_active_release_dir(&root), None);
        assert_eq!(rollback_current_release(&root), None);

        // Real active slot with a symlinked previous slot must reject rollback
        let real_slot = releases.join("1.6.1");
        fs::create_dir_all(&real_slot).unwrap();
        assert!(is_real_slot_dir(&real_slot));
        fs::write(
            releases.join("current.json"),
            r#"{"version": "1.6.1", "previous": "1.6.0"}"#,
        )
        .unwrap();
        assert_eq!(
            read_current_release(&root),
            Some(CurrentRelease {
                version: "1.6.1".to_string(),
                previous: Some("1.6.0".to_string()),
            })
        );
        assert_eq!(resolve_active_release_dir(&root), Some(real_slot));
        assert_eq!(rollback_current_release(&root), None);
        // current.json must remain on 1.6.1 after rejected rollback
        assert_eq!(
            read_current_release(&root).map(|r| r.version).as_deref(),
            Some("1.6.1")
        );

        let _ = fs::remove_dir_all(&root);
        let _ = fs::remove_dir_all(&outside);
    }

    #[test]
    fn test_parse_current_release_json_ignores_unknown_fields_and_trims() {
        let content = r#"{
            "version": "  1.6.2-beta.1  ",
            "previous": " 1.6.1 ",
            "rolled_back_from": "1.6.3",
            "updated_at": 1700000000,
            "extra_nested": {"foo": "bar"}
        }"#;
        assert_eq!(
            parse_current_release_json(content),
            Some(CurrentRelease {
                version: "1.6.2-beta.1".to_string(),
                previous: Some("1.6.1".to_string()),
            })
        );
    }

    #[test]
    fn test_parse_current_release_json_previous_null_non_string_and_unsafe() {
        for content in [
            r#"{"version": "1.5.4"}"#,
            r#"{"version": "1.5.4", "previous": null}"#,
            r#"{"version": "1.5.4", "previous": 153}"#,
            r#"{"version": "1.5.4", "previous": true}"#,
            r#"{"version": "1.5.4", "previous": ["1.5.3"]}"#,
            r#"{"version": "1.5.4", "previous": {"version": "1.5.3"}}"#,
            r#"{"version": "1.5.4", "previous": "../1.5.3"}"#,
            r#"{"version": "1.5.4", "previous": ""}"#,
        ] {
            assert_eq!(
                parse_current_release_json(content),
                Some(CurrentRelease {
                    version: "1.5.4".to_string(),
                    previous: None,
                }),
                "unexpected result for input: {}",
                content
            );
        }
    }

    #[test]
    fn test_parse_current_release_json_ignores_nested_keys() {
        // Top-level version missing, only present inside nested object
        let nested_only = r#"{"meta": {"version": "1.5.4", "previous": "1.5.3"}}"#;
        assert_eq!(parse_current_release_json(nested_only), None);

        // Nested "previous" must not be picked up as top-level previous
        let nested_prev = r#"{
            "meta": {"version": "0.0.1", "previous": "1.5.2"},
            "version": "1.5.5"
        }"#;
        assert_eq!(
            parse_current_release_json(nested_prev),
            Some(CurrentRelease {
                version: "1.5.5".to_string(),
                previous: None,
            })
        );
    }

    #[test]
    fn test_parse_current_release_json_rejects_malformed_and_invalid_version() {
        for content in [
            "",
            "{",
            r#"{"version": "1.5.4",}"#,
            r#"["1.5.4"]"#,
            r#""1.5.4""#,
            r#"{"version": null}"#,
            r#"{"version": 154}"#,
            r#"{"version": "../evil", "previous": "1.5.3"}"#,
            r#"{"version": "not-a-semver"}"#,
        ] {
            assert_eq!(
                parse_current_release_json(content),
                None,
                "expected None for input: {}",
                content
            );
        }
    }

    #[test]
    fn test_rollback_writes_valid_pretty_json_with_trailing_newline() {
        let root = make_temp_dir("rollback_json");
        let releases = root.join("releases");
        for ver in ["1.7.0", "1.7.1"] {
            fs::create_dir_all(releases.join(ver)).unwrap();
        }
        fs::write(
            releases.join("current.json"),
            r#"{"version": "1.7.1", "previous": "1.7.0"}"#,
        )
        .unwrap();

        let restored = rollback_current_release(&root);
        assert_eq!(restored.as_deref(), Some("1.7.0"));

        let raw = fs::read_to_string(releases.join("current.json")).unwrap();
        assert!(raw.ends_with('\n'));

        let val: serde_json::Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(val["version"], serde_json::json!("1.7.0"));
        assert_eq!(val["previous"], serde_json::Value::Null);
        assert_eq!(val["rolled_back_from"], serde_json::json!("1.7.1"));
        assert!(val["updated_at"].is_u64());

        assert_eq!(
            parse_current_release_json(&raw),
            Some(CurrentRelease {
                version: "1.7.0".to_string(),
                previous: None,
            })
        );

        let _ = fs::remove_dir_all(&root);
    }
}
