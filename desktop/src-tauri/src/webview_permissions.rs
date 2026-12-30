/// Returns true only for trusted local HUGUR Studio origins permitted to request microphone capture.
pub(crate) fn is_allowed_local_media_origin(uri: &str) -> bool {
    let trimmed = uri.trim();
    if trimmed.is_empty() {
        return false;
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower == "tauri://localhost"
        || lower.starts_with("tauri://localhost/")
        || lower == "http://tauri.localhost"
        || lower.starts_with("http://tauri.localhost/")
        || lower == "https://tauri.localhost"
        || lower.starts_with("https://tauri.localhost/")
    {
        return true;
    }
    if let Some(rest) = lower.strip_prefix("http://127.0.0.1") {
        if rest.is_empty() || rest.starts_with('/') {
            return true;
        }
        if let Some(after_colon) = rest.strip_prefix(':') {
            let port_part = after_colon.split('/').next().unwrap_or("");
            return !port_part.is_empty()
                && port_part.len() <= 5
                && port_part.bytes().all(|b| b.is_ascii_digit())
                && port_part.parse::<u16>().map(|p| p > 0).unwrap_or(false);
        }
    }
    false
}

#[cfg(windows)]
pub(crate) fn configure_webview_microphone_permissions(window: &tauri::WebviewWindow) {
    crate::platform_win32::configure_webview_microphone_permissions(window);
}

#[cfg(target_os = "linux")]
pub(crate) fn configure_webview_microphone_permissions(window: &tauri::WebviewWindow) {
    use webkit2gtk::glib::object::Cast;
    use webkit2gtk::{
        PermissionRequestExt, UserMediaPermissionRequest, UserMediaPermissionRequestExt, WebViewExt,
    };

    let _ = window.with_webview(|platform_webview| {
        let webview = platform_webview.inner();
        webview.connect_permission_request(|wv, request| {
            if let Ok(media_req) = request.clone().downcast::<UserMediaPermissionRequest>() {
                let is_audio_only =
                    media_req.is_for_audio_device() && !media_req.is_for_video_device();
                let uri = wv.uri().map(|u| u.to_string()).unwrap_or_default();
                if is_audio_only && is_allowed_local_media_origin(&uri) {
                    request.allow();
                } else {
                    request.deny();
                }
                return true;
            }
            false
        });
    });
}

#[cfg(not(any(windows, target_os = "linux")))]
pub(crate) fn configure_webview_microphone_permissions(_window: &tauri::WebviewWindow) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_allowed_local_media_origin_accepts_only_local_studio_origins() {
        assert!(is_allowed_local_media_origin("tauri://localhost"));
        assert!(is_allowed_local_media_origin(
            "tauri://localhost/index.html"
        ));
        assert!(is_allowed_local_media_origin("http://tauri.localhost/"));
        assert!(is_allowed_local_media_origin(
            "https://tauri.localhost/index.html"
        ));
        assert!(is_allowed_local_media_origin("http://127.0.0.1:8765/"));
        assert!(is_allowed_local_media_origin("http://127.0.0.1/index.html"));

        // Negative controls: remote, evil-prefix, invalid port, or empty origins must be denied
        assert!(!is_allowed_local_media_origin(""));
        assert!(!is_allowed_local_media_origin("https://example.com"));
        assert!(!is_allowed_local_media_origin("http://127.0.0.1.evil.com/"));
        assert!(!is_allowed_local_media_origin("http://127.0.0.1:0/"));
        assert!(!is_allowed_local_media_origin("http://127.0.0.1:70000/"));
        assert!(!is_allowed_local_media_origin(
            "https://tauri.localhost.evil.com/"
        ));
        assert!(!is_allowed_local_media_origin("file:///etc/passwd"));
    }
}
