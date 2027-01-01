#![forbid(unsafe_code)]

use std::io::Read;
use std::path::{Path, PathBuf};

use super::limits::{
    is_junk_dir_with_patterns, is_secret_file_with_patterns, FolderIngestLimits,
    FolderIngestOptions, IngestedItem, IngestionRejection, IngestionReport,
    DEFAULT_JUNK_DIR_PATTERNS, DEFAULT_SECRET_DENY_PATTERNS,
};
use super::sanitize::sanitize_text_content;
use super::secret_scan::scan_secret_content;
use super::win_hazards::{
    compute_rel_path, file_basename, get_file_mode, has_ads_colon, is_reserved_device_name,
    is_same_or_descendant, is_symlink_or_reparse, normalize_abs_path, resolve_path_like_realpath,
    strip_verbatim_prefix,
};

/// Safely ingests a single file, verifying path boundaries, symlinks, device types,
/// secrets hygiene, content size caps, binary safety, text normalization, and secret scanning.
pub fn ingest_file(
    file_path: &str,
    root_path: Option<&str>,
    max_file_size: usize,
    max_line_length: usize,
    deny_patterns: Option<&[String]>,
) -> (Option<IngestedItem>, Option<IngestionRejection>) {
    let (canonical_root, abs_target) = match root_path {
        Some(rp) => {
            let abs_root = normalize_abs_path(Path::new(rp));
            let c_root =
                strip_verbatim_prefix(std::fs::canonicalize(&abs_root).unwrap_or(abs_root));
            let target_raw = if Path::new(file_path).is_absolute() {
                normalize_abs_path(Path::new(file_path))
            } else {
                let cwd_candidate = normalize_abs_path(Path::new(file_path));
                if is_same_or_descendant(&cwd_candidate, &c_root)
                    && std::fs::symlink_metadata(&cwd_candidate).is_ok()
                {
                    cwd_candidate
                } else {
                    normalize_abs_path(&c_root.join(file_path))
                }
            };
            let is_symlink = std::fs::symlink_metadata(&target_raw)
                .map(|m| is_symlink_or_reparse(&m))
                .unwrap_or(false);
            let target = if is_symlink {
                let parent = target_raw.parent().unwrap_or(&target_raw);
                let c_parent = strip_verbatim_prefix(
                    std::fs::canonicalize(parent).unwrap_or_else(|_| parent.to_path_buf()),
                );
                c_parent.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
            } else {
                strip_verbatim_prefix(std::fs::canonicalize(&target_raw).unwrap_or_else(|_| {
                    let parent = target_raw.parent().unwrap_or(&target_raw);
                    let c_parent = strip_verbatim_prefix(
                        std::fs::canonicalize(parent).unwrap_or_else(|_| parent.to_path_buf()),
                    );
                    c_parent.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
                }))
            };
            (c_root, target)
        }
        None => {
            let target_raw = normalize_abs_path(Path::new(file_path));
            let is_symlink = std::fs::symlink_metadata(&target_raw)
                .map(|m| is_symlink_or_reparse(&m))
                .unwrap_or(false);
            let parent_raw = target_raw.parent().unwrap_or(&target_raw);
            let c_root = strip_verbatim_prefix(
                std::fs::canonicalize(parent_raw).unwrap_or_else(|_| parent_raw.to_path_buf()),
            );
            let target = if is_symlink {
                c_root.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
            } else {
                strip_verbatim_prefix(std::fs::canonicalize(&target_raw).unwrap_or_else(|_| {
                    c_root.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
                }))
            };
            (c_root, target)
        }
    };

    let rel_path = compute_rel_path(&abs_target, &canonical_root, file_path);
    let fname_base = file_basename(file_path);

    // 0. Filename validity check (reject lone surrogates, unencodable UTF-8, or NTFS ADS colons)
    if file_path.contains('\u{FFFD}') || has_ads_colon(&fname_base) || has_ads_colon(&rel_path) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "INVALID_FILENAME".into(),
                message: "Filename contains invalid Unicode or non-decodable bytes".into(),
            }),
        );
    }

    // Reserved device name check (SPECIAL_FILE per platform-independent parity rule)
    if is_reserved_device_name(&fname_base) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!("Target is a reserved device name: {}", fname_base),
            }),
        );
    }

    // 1. Existence check
    let lst = match std::fs::symlink_metadata(&abs_target) {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "NOT_FOUND".into(),
                    message: format!("Target file does not exist: {}", fname_base),
                }),
            );
        }
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!(
                        "Failed to inspect file status: {}",
                        file_basename(file_path)
                    ),
                }),
            );
        }
    };

    // 2. Symlink / Junction escape check
    if is_symlink_or_reparse(&lst) {
        let target_dest = resolve_path_like_realpath(&abs_target);
        if !is_same_or_descendant(&target_dest, &canonical_root) {
            let dest_name = file_basename(&target_dest.to_string_lossy());
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "SYMLINK_ESCAPE".into(),
                    message: format!("Symlink points outside root boundary: {}", dest_name),
                }),
            );
        }
    }

    // 3. Path boundary check
    let real_target = resolve_path_like_realpath(&abs_target);
    if !is_same_or_descendant(&real_target, &canonical_root) {
        let real_name = file_basename(&real_target.to_string_lossy());
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "OUTSIDE_ROOT".into(),
                message: format!("Target path resolves outside root boundary: {}", real_name),
            }),
        );
    }

    // 4. Device / Special file check
    if !lst.file_type().is_file() && !is_symlink_or_reparse(&lst) {
        let mode = get_file_mode(&lst);
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!(
                    "Target is a special device file or FIFO (mode 0o{:o})",
                    mode
                ),
            }),
        );
    }

    let st = match std::fs::metadata(&real_target) {
        Ok(m) => m,
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    };
    if !st.file_type().is_file() {
        let mode = get_file_mode(&st);
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!("Target resolves to a non-regular file (mode 0o{:o})", mode),
            }),
        );
    }

    // 5. Secrets hygiene check
    let abs_target_str = abs_target.to_string_lossy();
    let real_target_str = real_target.to_string_lossy();
    if is_secret_file_with_patterns(file_path, deny_patterns)
        || is_secret_file_with_patterns(&abs_target_str, deny_patterns)
        || is_secret_file_with_patterns(&real_target_str, deny_patterns)
    {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SECRET_FILE".into(),
                message: format!("Access denied to secret file pattern: {}", fname_base),
            }),
        );
    }

    // 6. Read content with size capping (handle-verified open / TOCTOU defense)
    let file = match std::fs::File::open(&real_target) {
        Ok(f) => f,
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "READ_ERROR".into(),
                    message: format!("Failed to read file: {}", fname_base),
                }),
            );
        }
    };

    let st_handle = match file.metadata() {
        Ok(m) => m,
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    };

    if !st_handle.file_type().is_file() {
        let mode = get_file_mode(&st_handle);
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!("Target resolves to a non-regular file (mode 0o{:o})", mode),
            }),
        );
    }

    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if (st_handle.dev(), st_handle.ino()) != (st.dev(), st.ino()) {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
        if !lst.file_type().is_symlink()
            && (st_handle.dev(), st_handle.ino()) != (lst.dev(), lst.ino())
        {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    }

    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if let Ok(post_lst) = std::fs::symlink_metadata(&abs_target) {
            let is_reparse = (post_lst.file_attributes() & 0x400) != 0;
            if (!lst.file_type().is_symlink() && (post_lst.file_type().is_symlink() || is_reparse))
                || !st_handle.file_type().is_file()
            {
                return (
                    None,
                    Some(IngestionRejection {
                        path: rel_path,
                        reason_code: "STAT_ERROR".into(),
                        message: format!("Failed to inspect file status: {}", fname_base),
                    }),
                );
            }
        } else {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    }

    let mut raw_data = Vec::new();
    let mut take_reader = file.take((max_file_size as u64).saturating_add(1));
    if take_reader.read_to_end(&mut raw_data).is_err() {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "READ_ERROR".into(),
                message: format!("Failed to read file: {}", fname_base),
            }),
        );
    }

    let mut truncated = false;
    if raw_data.len() > max_file_size {
        truncated = true;
        raw_data.truncate(max_file_size);
    }

    // 7. Binary check (NUL byte presence)
    if raw_data.contains(&0u8) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "BINARY_CONTENT".into(),
                message: "Binary content detected (contains NUL bytes)".into(),
            }),
        );
    }

    // 8. Sanitize and normalize text
    let norm_text = sanitize_text_content(&String::from_utf8_lossy(&raw_data), max_line_length);

    // 9. Content-based secret scanning
    if let Some(secret_match) = scan_secret_content(&norm_text, Some(file_path)) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SECRET_CONTENT".into(),
                message: format!(
                    "Access denied: secret credential pattern ({}) detected in file content: {}",
                    secret_match,
                    file_basename(file_path)
                ),
            }),
        );
    }

    // 10. SHA-256 hash
    let mut hasher = crate::verify_loop::Sha256Hasher::new();
    hasher.update(&raw_data);
    let digest = hasher.finalize();
    let sha256_hash = crate::sha256::hex_encode(&digest);

    let bytes_read = raw_data.len();
    let item = IngestedItem {
        path: rel_path,
        kind: "file".into(),
        text: norm_text,
        truncated,
        sha256: sha256_hash,
        bytes_read,
    };
    (Some(item), None)
}

struct FolderWalkState {
    canonical_root: PathBuf,
    items: Vec<IngestedItem>,
    rejections: Vec<IngestionRejection>,
    rejection_counts: std::collections::BTreeMap<String, usize>,
    rejections_capped: bool,
    total_bytes: usize,
    max_file_size: usize,
    max_total_bytes: usize,
    max_file_count: usize,
    max_depth: usize,
    max_line_length: usize,
    deny_patterns: Option<Vec<String>>,
    junk_patterns: Option<Vec<String>>,
    include_junk: bool,
    max_rejections_per_reason: usize,
    max_total_rejections: usize,
}

impl FolderWalkState {
    fn add_rejection(&mut self, rej: IngestionRejection) {
        let code = rej.reason_code.clone();
        let count = self.rejection_counts.entry(code).or_insert(0);
        *count += 1;
        if *count <= self.max_rejections_per_reason
            && self.rejections.len() < self.max_total_rejections
        {
            self.rejections.push(rej);
        } else {
            self.rejections_capped = true;
        }
    }

    fn walk_directory(&mut self, current_dir: &Path) {
        let rel_dir = compute_rel_path(current_dir, &self.canonical_root, ".");
        let depth = if rel_dir == "." {
            0
        } else {
            rel_dir.split(std::path::MAIN_SEPARATOR).count()
        };

        let effective_max_depth = std::cmp::min(self.max_depth, 64);
        if depth > effective_max_depth {
            self.add_rejection(IngestionRejection {
                path: rel_dir,
                reason_code: "MAX_DEPTH_EXCEEDED".into(),
                message: format!(
                    "Recursion depth {} exceeds max depth limit {}",
                    depth, self.max_depth
                ),
            });
            return;
        }

        let read_entries = match std::fs::read_dir(current_dir) {
            Ok(entries) => entries,
            Err(_) => return,
        };

        let mut dir_entries = Vec::new();
        let mut file_entries = Vec::new();

        for entry in read_entries.flatten() {
            let path = entry.path();
            let fname = entry.file_name().to_string_lossy().to_string();
            let file_type = match entry.file_type() {
                Ok(ft) => ft,
                Err(_) => continue,
            };

            let sym_meta = std::fs::symlink_metadata(&path).ok();
            let is_sym = sym_meta
                .as_ref()
                .map(is_symlink_or_reparse)
                .unwrap_or(file_type.is_symlink());

            if is_sym {
                let is_target_dir = std::fs::metadata(&path)
                    .map(|m| m.is_dir())
                    .unwrap_or(false);
                if is_target_dir {
                    dir_entries.push((fname, path, true));
                } else {
                    file_entries.push((fname, path));
                }
            } else if file_type.is_dir() {
                dir_entries.push((fname, path, false));
            } else {
                file_entries.push((fname, path));
            }
        }

        // Sort dir_entries and file_entries BEFORE pruning!
        dir_entries.sort_by(|a, b| a.0.cmp(&b.0));
        file_entries.sort_by(|a, b| a.0.cmp(&b.0));

        let mut valid_subdirs = Vec::new();
        for (d_name, d_path, is_symlink) in dir_entries {
            let rel_dpath = compute_rel_path(&d_path, &self.canonical_root, &d_name);
            if d_name.contains('\u{FFFD}') || has_ads_colon(&d_name) {
                self.add_rejection(IngestionRejection {
                    path: rel_dpath,
                    reason_code: "INVALID_FILENAME".into(),
                    message: "Filename contains invalid Unicode or non-decodable bytes".into(),
                });
                continue;
            }

            if is_reserved_device_name(&d_name) {
                self.add_rejection(IngestionRejection {
                    path: rel_dpath,
                    reason_code: "SPECIAL_FILE".into(),
                    message: format!("Target is a reserved device name: {}", d_name),
                });
                continue;
            }

            if is_symlink {
                let target_dest = resolve_path_like_realpath(&d_path);
                if !is_same_or_descendant(&target_dest, &self.canonical_root) {
                    let dest_name = file_basename(&target_dest.to_string_lossy());
                    self.add_rejection(IngestionRejection {
                        path: rel_dpath,
                        reason_code: "SYMLINK_ESCAPE".into(),
                        message: format!(
                            "Symlinked directory points outside root boundary: {}",
                            dest_name
                        ),
                    });
                } else {
                    self.add_rejection(IngestionRejection {
                        path: rel_dpath.clone(),
                        reason_code: "SYMLINK_DIRECTORY".into(),
                        message: format!("Skipped internal directory symlink: {}", rel_dpath),
                    });
                }
                continue;
            }

            if !self.include_junk
                && is_junk_dir_with_patterns(&d_name, self.junk_patterns.as_deref())
            {
                self.add_rejection(IngestionRejection {
                    path: rel_dpath,
                    reason_code: "JUNK_DIRECTORY".into(),
                    message: format!("Skipped junk directory: {}", d_name),
                });
                continue;
            }

            valid_subdirs.push((d_name, d_path));
        }

        valid_subdirs.sort_by(|a, b| a.0.cmp(&b.0));

        for (fname, fpath) in file_entries {
            let rel_fpath = compute_rel_path(&fpath, &self.canonical_root, &fname);
            if fname.contains('\u{FFFD}') || has_ads_colon(&fname) {
                self.add_rejection(IngestionRejection {
                    path: rel_fpath,
                    reason_code: "INVALID_FILENAME".into(),
                    message: "Filename contains invalid Unicode or non-decodable bytes".into(),
                });
                continue;
            }

            if self.items.len() >= self.max_file_count {
                self.add_rejection(IngestionRejection {
                    path: rel_fpath,
                    reason_code: "FILE_COUNT_EXCEEDED".into(),
                    message: format!("Max file count limit reached ({})", self.max_file_count),
                });
                continue;
            }

            if self.total_bytes >= self.max_total_bytes {
                self.add_rejection(IngestionRejection {
                    path: rel_fpath,
                    reason_code: "TOTAL_BYTES_EXCEEDED".into(),
                    message: format!(
                        "Total ingested byte budget reached ({} bytes)",
                        self.max_total_bytes
                    ),
                });
                continue;
            }

            let fpath_str = fpath.to_string_lossy();
            let canon_root_str = self.canonical_root.to_string_lossy();
            let (item, rej) = ingest_file(
                &fpath_str,
                Some(&canon_root_str),
                self.max_file_size,
                self.max_line_length,
                self.deny_patterns.as_deref(),
            );

            if let Some(r) = rej {
                self.add_rejection(r);
            } else if let Some(item) = item {
                if self.total_bytes + item.bytes_read > self.max_total_bytes {
                    self.add_rejection(IngestionRejection {
                        path: item.path,
                        reason_code: "TOTAL_BYTES_EXCEEDED".into(),
                        message: format!(
                            "Ingesting {} bytes would exceed total budget ({})",
                            item.bytes_read, self.max_total_bytes
                        ),
                    });
                } else {
                    self.total_bytes += item.bytes_read;
                    self.items.push(item);
                }
            }
        }

        for (_dname, dpath) in valid_subdirs {
            self.walk_directory(&dpath);
        }
    }
}

/// Recursively scans and safely ingests all text files within a folder boundary.
pub fn ingest_folder(folder_path: &str, options: &FolderIngestOptions<'_>) -> IngestionReport {
    let max_file_size = options.max_file_size;
    let max_total_bytes = options.max_total_bytes;
    let max_file_count = options.max_file_count;
    let max_depth = options.max_depth;
    let max_line_length = options.max_line_length;
    let deny_patterns = options.deny_patterns;
    let junk_patterns = options.junk_patterns;
    let include_junk = options.include_junk;
    let max_rejections_per_reason = options.max_rejections_per_reason;
    let max_total_rejections = options.max_total_rejections;

    let abs_root = normalize_abs_path(Path::new(folder_path));
    let canonical_root = strip_verbatim_prefix(
        std::fs::canonicalize(&abs_root).unwrap_or_else(|_| abs_root.clone()),
    );

    let limits = FolderIngestLimits {
        max_file_size_bytes: max_file_size,
        max_total_bytes,
        max_file_count,
        max_depth,
        max_line_length,
        include_junk,
        max_rejections_per_reason,
        max_total_rejections,
        secret_deny_patterns: deny_patterns.map(|p| p.to_vec()).unwrap_or_else(|| {
            DEFAULT_SECRET_DENY_PATTERNS
                .iter()
                .map(|s| (*s).to_string())
                .collect()
        }),
        junk_dir_patterns: junk_patterns.map(|p| p.to_vec()).unwrap_or_else(|| {
            DEFAULT_JUNK_DIR_PATTERNS
                .iter()
                .map(|s| (*s).to_string())
                .collect()
        }),
    };

    if !canonical_root.exists() || !canonical_root.is_dir() {
        let mut rejection_counts = std::collections::BTreeMap::new();
        rejection_counts.insert("NOT_FOUND".to_string(), 1);
        let rejections = vec![IngestionRejection {
            path: folder_path.to_string(),
            reason_code: "NOT_FOUND".into(),
            message: format!(
                "Root directory does not exist or is not a directory: {}",
                folder_path
            ),
        }];
        return IngestionReport {
            root: folder_path.to_string(),
            items: Vec::new(),
            rejections,
            rejection_counts,
            rejections_capped: false,
            total_bytes: 0,
            total_files: 0,
            limits,
        };
    }

    let mut state = FolderWalkState {
        canonical_root: canonical_root.clone(),
        items: Vec::new(),
        rejections: Vec::new(),
        rejection_counts: std::collections::BTreeMap::new(),
        rejections_capped: false,
        total_bytes: 0,
        max_file_size,
        max_total_bytes,
        max_file_count,
        max_depth,
        max_line_length,
        deny_patterns: deny_patterns.map(|p| p.to_vec()),
        junk_patterns: junk_patterns.map(|p| p.to_vec()),
        include_junk,
        max_rejections_per_reason,
        max_total_rejections,
    };

    state.walk_directory(&canonical_root);

    if state.rejections_capped {
        let entries: Vec<String> = state
            .rejection_counts
            .iter()
            .map(|(k, v)| format!("'{}': {}", k, v))
            .collect();
        state.rejections.push(IngestionRejection {
            path: "[REJECTIONS_SUMMARY]".into(),
            reason_code: "REJECTIONS_CAPPED".into(),
            message: format!(
                "Rejection list capped for memory bounds. Total rejections by reason: {{{}}}",
                entries.join(", ")
            ),
        });
    }

    let total_files = state.items.len();
    IngestionReport {
        root: canonical_root.to_string_lossy().to_string(),
        items: state.items,
        rejections: state.rejections,
        total_bytes: state.total_bytes,
        total_files,
        limits,
        rejection_counts: state.rejection_counts,
        rejections_capped: state.rejections_capped,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_ingest_file_regular_truncation_binary_and_secrets() {
        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_ingest_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&temp_dir).unwrap();

        // 1. Regular file
        let regular = temp_dir.join("hello.txt");
        std::fs::write(&regular, b"hello world\r\nline2").unwrap();
        let (item, rej) = ingest_file(
            regular.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(rej.is_none());
        let item = item.unwrap();
        assert_eq!(item.text, "hello world\nline2");
        assert!(!item.truncated);
        assert_eq!(item.bytes_read, 18);

        // 2. Truncated file
        let (trunc_item, trunc_rej) = ingest_file(
            regular.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            5,
            4096,
            None,
        );
        assert!(trunc_rej.is_none());
        let trunc_item = trunc_item.unwrap();
        assert!(trunc_item.truncated);
        assert_eq!(trunc_item.bytes_read, 5);
        assert_eq!(trunc_item.text, "hello");

        // 3. Binary file
        let bin_file = temp_dir.join("bin.dat");
        std::fs::write(&bin_file, b"data\x00corrupt").unwrap();
        let (b_item, b_rej) = ingest_file(
            bin_file.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(b_item.is_none());
        assert_eq!(b_rej.unwrap().reason_code, "BINARY_CONTENT");

        // 4. Secret file
        let env_file = temp_dir.join(".env");
        std::fs::write(&env_file, b"FOO=bar").unwrap();
        let (s_item, s_rej) = ingest_file(
            env_file.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(s_item.is_none());
        assert_eq!(s_rej.unwrap().reason_code, "SECRET_FILE");

        // 5. Secret content
        let secret_code = temp_dir.join("config.py");
        let aws_tok = ["AKIA", "IOSFODNN7EXAMPLE"].concat();
        let secret_file_body = format!("aws_key = '{}'\n", aws_tok);
        std::fs::write(&secret_code, secret_file_body.as_bytes()).unwrap();
        let (sc_item, sc_rej) = ingest_file(
            secret_code.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(sc_item.is_none());
        let sc_rej = sc_rej.unwrap();
        assert_eq!(sc_rej.reason_code, "SECRET_CONTENT");
        assert!(!sc_rej.message.contains(&aws_tok));

        // 6. Not found
        let (nf_item, nf_rej) = ingest_file(
            temp_dir.join("nonexistent.txt").to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(nf_item.is_none());
        assert_eq!(nf_rej.unwrap().reason_code, "NOT_FOUND");

        let _ = std::fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn test_ingest_folder_walk_pruning_and_quotas() {
        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_folder_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&temp_dir).unwrap();

        // Subdirectories: src, node_modules (junk), deep/d1/d2/d3
        let src_dir = temp_dir.join("src");
        let node_modules = temp_dir.join("node_modules");
        let deep_dir = temp_dir.join("d1").join("d2").join("d3");
        std::fs::create_dir_all(&src_dir).unwrap();
        std::fs::create_dir_all(&node_modules).unwrap();
        std::fs::create_dir_all(&deep_dir).unwrap();

        std::fs::write(src_dir.join("app.py"), b"print('hello')\n").unwrap();
        std::fs::write(src_dir.join("util.py"), b"def add(a, b): return a + b\n").unwrap();
        std::fs::write(node_modules.join("pkg.js"), b"console.log('junk')\n").unwrap();
        std::fs::write(deep_dir.join("leaf.txt"), b"deep content\n").unwrap();

        // Ingest with default junk pruning and max_depth=2
        let report = ingest_folder(
            temp_dir.to_str().unwrap(),
            &FolderIngestOptions {
                max_file_size: 1024,
                max_total_bytes: 10240,
                max_depth: 2,
                ..Default::default()
            },
        );
        assert_eq!(report.items.len(), 2); // app.py and util.py
        assert!(report.rejection_counts.contains_key("JUNK_DIRECTORY"));
        assert!(report.rejection_counts.contains_key("MAX_DEPTH_EXCEEDED"));

        // Ingest with include_junk=true
        let report_junk = ingest_folder(
            temp_dir.to_str().unwrap(),
            &FolderIngestOptions {
                max_file_size: 1024,
                max_total_bytes: 10240,
                max_depth: 2,
                include_junk: true,
                ..Default::default()
            },
        );
        assert!(!report_junk.rejection_counts.contains_key("JUNK_DIRECTORY"));
        assert_eq!(report_junk.items.len(), 3); // app.py, util.py, and pkg.js

        // Ingest with file count quota limit = 1
        let report_quota = ingest_folder(
            temp_dir.to_str().unwrap(),
            &FolderIngestOptions {
                max_file_size: 1024,
                max_total_bytes: 10240,
                max_file_count: 1,
                ..Default::default()
            },
        );
        assert_eq!(report_quota.items.len(), 1);
        assert!(report_quota
            .rejection_counts
            .contains_key("FILE_COUNT_EXCEEDED"));

        let _ = std::fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn test_windows_hazards_reserved_device_names_ads_and_reparse() {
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

        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_hazards_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&temp_dir).unwrap();

        // 1. Reserved name rejection in ingest_file
        let (item_con, rej_con) = ingest_file(
            "CON.txt",
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(item_con.is_none());
        let r_con = rej_con.unwrap();
        assert_eq!(r_con.reason_code, "SPECIAL_FILE");
        assert_eq!(r_con.message, "Target is a reserved device name: CON.txt");

        // 2. ADS colon rejection in ingest_file
        let (item_ads, rej_ads) = ingest_file(
            "file.txt:stream",
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(item_ads.is_none());
        let r_ads = rej_ads.unwrap();
        assert_eq!(r_ads.reason_code, "INVALID_FILENAME");
        assert_eq!(
            r_ads.message,
            "Filename contains invalid Unicode or non-decodable bytes"
        );

        // 2b. Non-ASCII ADS colon rejection
        let (item_ads2, rej_ads2) = ingest_file(
            "අ:stream",
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(item_ads2.is_none());
        assert_eq!(rej_ads2.unwrap().reason_code, "INVALID_FILENAME");

        // 2c. Relative path in subdirectory without root_path (root_path=None)
        let sub_dir = temp_dir.join("sub_mod");
        std::fs::create_dir_all(&sub_dir).unwrap();
        let sub_file = sub_dir.join("sample.rs");
        std::fs::write(&sub_file, b"fn main() {}").unwrap();
        let (item_rel, rej_rel) = ingest_file(sub_file.to_str().unwrap(), None, 1024, 4096, None);
        assert!(rej_rel.is_none());
        assert!(item_rel.is_some());
        assert_eq!(item_rel.unwrap().text, "fn main() {}");
        let _ = std::fs::remove_dir_all(&sub_dir);

        // 3. Reserved directory pruned in ingest_folder
        let reserved_dir = temp_dir.join("NUL.dir");
        std::fs::create_dir_all(&reserved_dir).unwrap();
        let regular_file = temp_dir.join("valid.txt");
        std::fs::write(&regular_file, b"valid content").unwrap();

        let report = ingest_folder(
            temp_dir.to_str().unwrap(),
            &FolderIngestOptions {
                max_file_size: 1024,
                max_total_bytes: 10240,
                ..Default::default()
            },
        );
        assert!(report.rejection_counts.contains_key("SPECIAL_FILE"));
        assert_eq!(report.items.len(), 1);

        let _ = std::fs::remove_dir_all(&temp_dir);
    }
}
