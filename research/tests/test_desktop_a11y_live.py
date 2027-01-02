"""
Automated tests for HUGUR Studio shared ARIA live-region announcer and
progressbar helper module (WCAG 2.2 SC 4.1.2 & SC 4.1.3).
"""

import re
import shutil
import subprocess
import unittest

try:
    from research.tests._desktop_sources import (
        read_desktop_bridge_py,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            read_desktop_bridge_py,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            read_desktop_bridge_py,
            read_desktop_ui_js,
        )
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"
NODE_TEST_SCRIPT = REPO_ROOT / "tests" / "ui" / "test_a11y_live_js.js"
VIRTUAL_OFFICE_NODE_TEST_SCRIPT = (
    REPO_ROOT / "tests" / "ui" / "test_virtual_office_a11y_js.js"
)
DICTATION_AUDIO_NODE_TEST_SCRIPT = (
    REPO_ROOT / "tests" / "ui" / "test_dictation_audio_a11y_js.js"
)


class TestDesktopA11yLiveStaticContracts(unittest.TestCase):
    """Verify static HTML, JS, and bridge wiring for shared ARIA helpers."""

    @classmethod
    def setUpClass(cls):
        cls.a11y_js = (UI_DIR / "a11y_live.js").read_text(encoding="utf-8")
        cls.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        cls.splash_html = (UI_DIR / "splash.html").read_text(encoding="utf-8")
        cls.splash_js = (UI_DIR / "splash.js").read_text(encoding="utf-8")
        cls.app_js = read_desktop_ui_js()
        cls.mcp_js = (UI_DIR / "mcp_app_host.js").read_text(encoding="utf-8")
        cls.openui_js = (UI_DIR / "openui_host.js").read_text(encoding="utf-8")
        cls.bridge_py = read_desktop_bridge_py()

    def test_a11y_module_exists_and_exposes_shared_api(self):
        self.assertIn("global.HugurA11y = HugurA11y", self.a11y_js)
        for symbol in (
            "announceStatus",
            "announceAlert",
            "setProgressBar",
            "setStatusBanner",
            "announceProgressMilestone",
        ):
            self.assertIn(symbol, self.a11y_js)
        # Negative control: textContent-only DOM updates (no innerHTML or native dialogs)
        self.assertNotIn("innerHTML", self.a11y_js)
        self.assertIsNone(
            re.search(r"\b(?:window\.)?(?:alert|confirm|prompt)\s*\(", self.a11y_js)
        )

    def test_script_load_order_in_index_html(self):
        a11y_pos = self.index_html.find('src="a11y_live.js')
        openui_pos = self.index_html.find('src="openui_host.js')
        mcp_pos = self.index_html.find('src="mcp_app_host.js')
        app_pos = self.index_html.find('src="modules/main.js')
        if app_pos < 0:
            app_pos = self.index_html.find('src="app.js')
        self.assertGreater(a11y_pos, 0, "a11y_live.js script tag missing in index.html")
        self.assertLess(
            a11y_pos, openui_pos, "a11y_live.js must load before openui_host.js"
        )
        self.assertLess(
            a11y_pos, mcp_pos, "a11y_live.js must load before mcp_app_host.js"
        )
        self.assertLess(a11y_pos, app_pos, "a11y_live.js must load before app.js")

    def test_bridge_server_serves_a11y_live_js(self):
        self.assertIn('"/a11y_live.js"', self.bridge_py)

    def test_toast_container_and_show_toast_roles(self):
        self.assertRegex(
            self.index_html,
            r'id="toast-container"[^>]*role="region"[^>]*aria-label="Notifications"',
        )
        self.assertIn(
            'toast.setAttribute("role", isAlert ? "alert" : "status")', self.app_js
        )
        self.assertIn("window.HugurA11y.announceAlert(announceText)", self.app_js)
        self.assertIn("window.HugurA11y.announceStatus(announceText)", self.app_js)

    def test_messages_list_log_and_busy_semantics(self):
        self.assertRegex(
            self.index_html,
            r'id="messages-list"[^>]*role="log"[^>]*aria-live="polite"[^>]*aria-relevant="additions"',
        )
        self.assertIn(
            'messagesList.setAttribute("aria-busy", state === "generating" ? "true" : "false")',
            self.app_js,
        )
        self.assertIn('botMsgEl.setAttribute("aria-busy", "true")', self.app_js)
        self.assertIn('botMsgEl.setAttribute("aria-busy", "false")', self.app_js)

    def test_five_inline_status_banners_have_live_region_semantics(self):
        for banner_id in (
            "ft-status-box",
            "save-model-status",
            "humanizer-status-tag",
            "humanizer-note-bar",
        ):
            match = re.search(
                rf'<[^>]+id="{re.escape(banner_id)}"[^>]*>', self.index_html
            )
            self.assertIsNotNone(match, f"Missing element #{banner_id}")
            tag = match.group(0)
            self.assertIn('role="status"', tag, f"#{banner_id} missing role=status")
            self.assertIn(
                'aria-live="polite"', tag, f"#{banner_id} missing aria-live=polite"
            )

    def test_all_progress_tracks_have_progressbar_semantics(self):
        for track_id in (
            "models-strip-progress-track",
            "pull-progress-track",
            "install-modal-progress-track",
            "floating-download-progress-track",
            "floating-update-progress-track",
            "update-progress-track",
            "modal-update-progress-track",
        ):
            match = re.search(
                rf'<[^>]+id="{re.escape(track_id)}"[^>]*>', self.index_html
            )
            self.assertIsNotNone(match, f"Missing progressbar track #{track_id}")
            tag = match.group(0)
            self.assertIn('role="progressbar"', tag)
            self.assertIn('aria-valuemin="0"', tag)
            self.assertIn('aria-valuemax="100"', tag)
            self.assertIn('aria-valuenow="0"', tag)
            self.assertIn("aria-label=", tag)

        self.assertIn("window.HugurA11y.setProgressBar", self.app_js)
        self.assertIn("announceProgressMilestone", self.app_js)

    def test_splash_html_progressbar_and_status_region(self):
        self.assertRegex(
            self.splash_html,
            r'id="splash-stage-text"[^>]*role="status"[^>]*aria-live="polite"',
        )
        self.assertRegex(
            self.splash_html,
            r'class="progress-track"[^>]*role="progressbar"[^>]*aria-valuemin="0"[^>]*aria-valuemax="100"[^>]*aria-valuenow="18"[^>]*aria-label="HUGUR Studio startup progress"',
        )
        self.assertIn('<script src="splash.js"></script>', self.splash_html)
        self.assertIn(
            'trackEl.setAttribute("aria-valuenow", String(pct))', self.splash_js
        )

    def test_mcp_app_host_live_busy_and_alert_semantics(self):
        self.assertIn('statusMsg.setAttribute("role", "status")', self.mcp_js)
        self.assertIn('statusMsg.setAttribute("aria-live", "polite")', self.mcp_js)
        self.assertIn('ctrlCard.setAttribute("aria-busy", "true")', self.mcp_js)
        self.assertIn('ctrlCard.setAttribute("aria-busy", "false")', self.mcp_js)
        self.assertIn(
            'statusMsg.setAttribute("role", isError ? "alert" : "status")', self.mcp_js
        )

    def test_openui_host_streaming_busy_and_fallback_alert(self):
        self.assertIn('"aria-live": "polite"', self.openui_js)
        self.assertIn('"aria-busy": !!isStreaming', self.openui_js)
        self.assertIn(
            'pre.className = "hugur-openui-source-pre a11y-scroll-region"',
            self.openui_js,
        )
        self.assertIn("announceAlert(", self.openui_js)
        self.assertIn(
            "window.HugurA11y"
            if "window.HugurA11y" in self.openui_js
            else "global.HugurA11y",
            self.openui_js,
        )

    def test_virtual_office_status_regions_and_progress_tracks(self):
        for status_id in (
            "office-overall-status",
            "office-budget-status",
            "office-insp-status",
        ):
            match = re.search(
                rf'<[^>]+id="{re.escape(status_id)}"[^>]*>', self.index_html
            )
            self.assertIsNotNone(match, f"Missing Virtual Office status #{status_id}")
            tag = match.group(0)
            self.assertIn('role="status"', tag)
            self.assertIn('aria-live="polite"', tag)
            self.assertIn('aria-atomic="true"', tag)

        # #office-baton-label must NOT carry inline aria-live to prevent double-speaking
        # when HugurA11y.announceStatus announces handoffs.
        baton_match = re.search(r'<[^>]+id="office-baton-label"[^>]*>', self.index_html)
        self.assertIsNotNone(baton_match, "Missing #office-baton-label")
        self.assertNotIn("aria-live", baton_match.group(0))

        for track_cls in ("office-progress-track", "office-budget-track"):
            match = re.search(
                rf'<[^>]+class="[^"]*\b{re.escape(track_cls)}\b[^"]*"[^>]*>',
                self.index_html,
            )
            self.assertIsNotNone(match, f"Missing Virtual Office track .{track_cls}")
            tag = match.group(0)
            self.assertIn('role="progressbar"', tag)
            self.assertIn('aria-valuemin="0"', tag)
            self.assertIn('aria-valuemax="100"', tag)
            self.assertIn('aria-valuenow="0"', tag)
            self.assertIn("aria-label=", tag)

        self.assertIn(
            '<div class="office-desk-bar" role="progressbar"',
            self.app_js,
        )
        self.assertIn("patchOfficeTicketRow(rowEl, tk)", self.app_js)
        self.assertIn("patchOfficeRoutineRow(rowEl, rt)", self.app_js)
        self.assertIn("patchAgencyDirectoryCard(card, ag)", self.app_js)
        self.assertNotIn("rowEl.replaceWith(nextEl)", self.app_js)

    def test_dictation_status_omits_aria_live_and_routes_audio_a11y(self):
        # #recording-status-text must NOT carry aria-live so 500ms timer ticks do not spam SRs
        rec_status_match = re.search(
            r'<[^>]+id="recording-status-text"[^>]*>', self.index_html
        )
        self.assertIsNotNone(rec_status_match, "Missing #recording-status-text")
        self.assertNotIn("aria-live", rec_status_match.group(0))

        # #composer-audio-notice is a region landmark without aria-live; announcements route through HugurA11y
        audio_notice_match = re.search(
            r'<[^>]+id="composer-audio-notice"[^>]*>', self.index_html
        )
        self.assertIsNotNone(audio_notice_match, "Missing #composer-audio-notice")
        self.assertIn('role="region"', audio_notice_match.group(0))
        self.assertIn('aria-label="Audio status notice"', audio_notice_match.group(0))
        self.assertNotIn("aria-live", audio_notice_match.group(0))
        self.assertNotIn('role="status"', audio_notice_match.group(0))

        # Dictation focus management and discrete HugurA11y status routing in app.js
        self.assertIn("function _announceComposerAudioStatus(", self.app_js)
        self.assertIn("function _isFocusInDictationOrLost(", self.app_js)
        self.assertIn("function _restoreDictationFocus(", self.app_js)
        self.assertIn('document.getElementById("btn-recording-confirm")', self.app_js)
        self.assertIn("btnConfirm.focus()", self.app_js)
        self.assertIn(
            '_announceComposerAudioStatus("Local voice recording started.")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Transcribing local recording...")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Recording canceled.")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Dictation inserted into message input.")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Synthesizing Read Aloud audio...")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Read Aloud playback started.")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Read Aloud playback finished.")',
            self.app_js,
        )
        self.assertIn(
            '_announceComposerAudioStatus("Read Aloud stopped.")',
            self.app_js,
        )


class TestDesktopA11yLiveBehavioral(unittest.TestCase):
    """Behavioral Node.js tests and failing negative controls for a11y_live.js."""

    def _run_node_case(self, case_name: str) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(
            node_bin, "Node.js is required to execute behavioral a11y_live.js tests"
        )
        self.assertTrue(
            NODE_TEST_SCRIPT.is_file(),
            f"Missing Node behavioral test script: {NODE_TEST_SCRIPT}",
        )
        proc = subprocess.run(
            [node_bin, str(NODE_TEST_SCRIPT), "--case", case_name],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node behavioral case '{case_name}' failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn(f"PASS {case_name}", proc.stdout)

    def test_eager_regions_and_no_focus_theft(self):
        self._run_node_case("eager_regions_and_no_focus_theft")

    def test_polite_throttle_and_dedupe(self):
        self._run_node_case("polite_throttle_and_dedupe")

    def test_assertive_alert_delivery(self):
        self._run_node_case("assertive_alert_delivery")

    def test_progress_clamping_and_milestone_frequency(self):
        self._run_node_case("progress_clamping_and_milestone_frequency")

    def test_textcontent_only_hostile_text(self):
        self._run_node_case("textcontent_only_hostile_text")

    def test_negative_control_throttling_failure(self):
        self._run_node_case("negative_control_throttling_failure")

    def test_negative_control_injection_failure(self):
        self._run_node_case("negative_control_injection_failure")


class TestVirtualOfficeAndAgencyA11yBehavioral(unittest.TestCase):
    """Behavioral Node.js tests for Virtual Office and Agency Directory focus & ARIA."""

    def _run_office_node_case(self, case_name: str) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(
            node_bin,
            "Node.js is required to execute behavioral Virtual Office a11y tests",
        )
        self.assertTrue(
            VIRTUAL_OFFICE_NODE_TEST_SCRIPT.is_file(),
            f"Missing Node behavioral test script: {VIRTUAL_OFFICE_NODE_TEST_SCRIPT}",
        )
        proc = subprocess.run(
            [node_bin, str(VIRTUAL_OFFICE_NODE_TEST_SCRIPT), "--case", case_name],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node behavioral case '{case_name}' failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn(f"PASS {case_name}", proc.stdout)

    def test_ticket_rows_patch_in_place_and_focus_fallback(self):
        self._run_office_node_case("ticket_rows_patch_in_place_and_focus_fallback")

    def test_routine_rows_reconcile_in_place_and_focus_fallback(self):
        self._run_office_node_case("routine_rows_reconcile_in_place_and_focus_fallback")

    def test_agency_directory_reconciles_and_moves_focus_on_hire(self):
        self._run_office_node_case(
            "agency_directory_reconciles_and_moves_focus_on_hire"
        )

    def test_virtual_office_aria_progressbars_and_live_announcements(self):
        self._run_office_node_case(
            "virtual_office_aria_progressbars_and_live_announcements"
        )

    def test_negative_control_destructive_dom_breaks_focus_and_hostile_text_safe(self):
        self._run_office_node_case(
            "negative_control_destructive_dom_breaks_focus_and_hostile_text_safe"
        )


class TestDictationAndReadAloudA11yBehavioral(unittest.TestCase):
    """Behavioral Node.js VM tests for dictation focus and Read Aloud live announcements."""

    def _run_dictation_audio_node_case(self, case_name: str) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(
            node_bin,
            "Node.js is required to execute behavioral dictation/audio a11y tests",
        )
        self.assertTrue(
            DICTATION_AUDIO_NODE_TEST_SCRIPT.is_file(),
            f"Missing Node behavioral test script: {DICTATION_AUDIO_NODE_TEST_SCRIPT}",
        )
        proc = subprocess.run(
            [node_bin, str(DICTATION_AUDIO_NODE_TEST_SCRIPT), "--case", case_name],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node behavioral case '{case_name}' failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn(f"PASS {case_name}", proc.stdout)

    def test_dictation_start_focuses_confirm_and_no_timer_spam(self):
        self._run_dictation_audio_node_case(
            "dictation_start_focuses_confirm_and_no_timer_spam"
        )

    def test_dictation_start_falls_back_to_cancel(self):
        self._run_dictation_audio_node_case("dictation_start_falls_back_to_cancel")

    def test_dictation_cancel_restores_focus_and_announces(self):
        self._run_dictation_audio_node_case(
            "dictation_cancel_restores_focus_and_announces"
        )

    def test_dictation_confirm_transcribing_and_insert(self):
        self._run_dictation_audio_node_case("dictation_confirm_transcribing_and_insert")

    def test_dictation_confirm_error_empty_cancel_focus_guard(self):
        self._run_dictation_audio_node_case(
            "dictation_confirm_error_empty_cancel_focus_guard"
        )

    def test_read_aloud_lifecycle_and_switch_dedupe(self):
        self._run_dictation_audio_node_case("read_aloud_lifecycle_and_switch_dedupe")

    def test_dictation_audio_negative_controls(self):
        self._run_dictation_audio_node_case("negative_controls")


if __name__ == "__main__":
    unittest.main()
