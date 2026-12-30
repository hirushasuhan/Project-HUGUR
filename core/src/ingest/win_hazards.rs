#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};

#[cfg(unix)]
pub(super) fn get_file_mode(m: &std::fs::Metadata) -> u32 {
    use std::os::unix::fs::MetadataExt;
    m.mode()
}

#[cfg(not(unix))]
pub(super) fn get_file_mode(m: &std::fs::Metadata) -> u32 {
    if m.is_dir() {
        0o040777
    } else {
        0o100666
    }
}

pub(super) fn strip_verbatim_prefix(p: PathBuf) -> PathBuf {
    #[cfg(windows)]
    {
        let s = p.to_string_lossy();
        if let Some(stripped) = s.strip_prefix(r"\\?\UNC\") {
            PathBuf::from(format!(r"\\{}", stripped))
        } else if let Some(stripped) = s.strip_prefix(r"\\?\") {
            PathBuf::from(stripped)
        } else {
            p
        }
    }
    #[cfg(not(windows))]
    {
        p
    }
}

pub(super) fn file_basename(p: &str) -> String {
    let norm = p.replace('\\', "/");
    let trimmed = norm.trim_end_matches('/');
    trimmed.rsplit('/').next().unwrap_or("").to_string()
}

pub const RESERVED_DEVICE_NAMES: &[&str] = &[
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
    "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

pub fn is_reserved_device_name(name: &str) -> bool {
    let stem = name.split('.').next().unwrap_or("").to_ascii_uppercase();
    RESERVED_DEVICE_NAMES.contains(&stem.as_str())
}

pub fn has_ads_colon(path: &str) -> bool {
    let mut p = path;
    if p.starts_with(r"\\?\") || p.starts_with("//?/") {
        p = &p[4..];
    }
    let remainder =
        if p.len() >= 2 && p.as_bytes()[0].is_ascii_alphabetic() && p.as_bytes()[1] == b':' {
            &p[2..]
        } else {
            p
        };
    remainder.contains(':')
}

pub fn is_symlink_or_reparse(meta: &std::fs::Metadata) -> bool {
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if (meta.file_attributes() & 0x400) != 0 {
            return true;
        }
    }
    false
}

pub(super) fn normalize_abs_path(p: &Path) -> PathBuf {
    let abs = if p.is_absolute() {
        p.to_path_buf()
    } else {
        match std::env::current_dir() {
            Ok(cwd) => cwd.join(p),
            Err(_) => p.to_path_buf(),
        }
    };
    let mut parts = Vec::new();
    for comp in abs.components() {
        match comp {
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                if let Some(std::path::Component::Normal(_)) = parts.last() {
                    parts.pop();
                } else {
                    parts.push(comp);
                }
            }
            _ => parts.push(comp),
        }
    }
    parts.iter().collect()
}

pub(super) fn is_same_or_descendant(child: &Path, parent: &Path) -> bool {
    let child_norm = strip_verbatim_prefix(child.to_path_buf());
    let parent_norm = strip_verbatim_prefix(parent.to_path_buf());

    #[cfg(windows)]
    {
        let c_str = child_norm.to_string_lossy().to_lowercase();
        let p_str = parent_norm.to_string_lossy().to_lowercase();
        if c_str == p_str {
            return true;
        }
        let p_with_sep = if p_str.ends_with('\\') || p_str.ends_with('/') {
            p_str
        } else {
            format!("{}\\", p_str)
        };
        c_str.starts_with(&p_with_sep)
    }
    #[cfg(not(windows))]
    {
        child_norm.starts_with(&parent_norm)
    }
}

pub(super) fn compute_rel_path(target: &Path, base: &Path, fallback: &str) -> String {
    let t_norm = strip_verbatim_prefix(target.to_path_buf());
    let b_norm = strip_verbatim_prefix(base.to_path_buf());

    if let Ok(rel) = t_norm.strip_prefix(&b_norm) {
        let s = rel.to_string_lossy().to_string();
        if s.is_empty() {
            ".".to_string()
        } else {
            s
        }
    } else {
        let t_comps: Vec<_> = t_norm.components().collect();
        let b_comps: Vec<_> = b_norm.components().collect();

        if t_comps.is_empty() || b_comps.is_empty() || t_comps[0] != b_comps[0] {
            return fallback.to_string();
        }

        let mut common_len = 0;
        while common_len < t_comps.len()
            && common_len < b_comps.len()
            && t_comps[common_len] == b_comps[common_len]
        {
            common_len += 1;
        }

        let mut parts = Vec::new();
        for _ in common_len..b_comps.len() {
            parts.push("..".to_string());
        }
        for comp in &t_comps[common_len..] {
            parts.push(comp.as_os_str().to_string_lossy().to_string());
        }
        if parts.is_empty() {
            ".".to_string()
        } else {
            parts.join(std::path::MAIN_SEPARATOR_STR)
        }
    }
}

fn lexical_normalize(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in path.components() {
        match comp {
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                out.pop();
            }
            c => out.push(c.as_os_str()),
        }
    }
    out
}

pub fn resolve_path_like_realpath(path: &Path) -> PathBuf {
    if let Ok(c) = std::fs::canonicalize(path) {
        return strip_verbatim_prefix(c);
    }
    let mut current = path.to_path_buf();
    for _ in 0..32 {
        let meta = match std::fs::symlink_metadata(&current) {
            Ok(m) => m,
            Err(_) => break,
        };
        if meta.file_type().is_symlink() {
            match std::fs::read_link(&current) {
                Ok(target) => {
                    if target.is_relative() {
                        let parent = current.parent().unwrap_or(Path::new("."));
                        current = parent.join(target);
                    } else {
                        current = target;
                    }
                    if let Ok(c) = std::fs::canonicalize(&current) {
                        return strip_verbatim_prefix(c);
                    }
                }
                Err(_) => break,
            }
        } else {
            break;
        }
    }

    current = lexical_normalize(&normalize_abs_path(&current));

    let mut ancestors_stack = Vec::new();
    let mut curr = current.as_path();
    while let Some(parent) = curr.parent() {
        if let Some(name) = curr.file_name() {
            ancestors_stack.push(name);
        }
        if let Ok(canon_parent) = std::fs::canonicalize(parent) {
            let mut resolved = strip_verbatim_prefix(canon_parent);
            while let Some(tail) = ancestors_stack.pop() {
                resolved.push(tail);
            }
            return lexical_normalize(&resolved);
        }
        curr = parent;
    }

    current
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_reserved_device_names_and_ads_colon_boundaries() {
        assert!(is_reserved_device_name("CON"));
        assert!(is_reserved_device_name("con.py"));
        assert!(is_reserved_device_name("NUL.txt"));
        assert!(is_reserved_device_name("com1.log"));
        assert!(is_reserved_device_name("aux.tar.gz"));
        assert!(is_reserved_device_name("LPT9"));
        assert!(!is_reserved_device_name("contact.txt"));
        assert!(!is_reserved_device_name("null.txt"));
        assert!(!is_reserved_device_name("regular.rs"));

        assert!(has_ads_colon("notes.txt:secret"));
        assert!(has_ads_colon("C:\\path\\file.txt:stream"));
        assert!(has_ads_colon("test.py:$DATA"));
        assert!(!has_ads_colon("C:\\path\\file.txt"));
        assert!(!has_ads_colon("regular_file.txt"));
        assert!(!has_ads_colon("/home/user/file.txt"));
    }

    #[test]
    fn test_lexical_normalize_and_descendant_containment() {
        let base = lexical_normalize(&std::env::temp_dir().join("root_boundary"));
        let inside = lexical_normalize(&base.join("sub").join("..").join("file.txt"));
        let outside = lexical_normalize(&base.join("..").join("escape.txt"));
        assert!(is_same_or_descendant(&inside, &base));
        assert!(!is_same_or_descendant(&outside, &base));
    }
}
