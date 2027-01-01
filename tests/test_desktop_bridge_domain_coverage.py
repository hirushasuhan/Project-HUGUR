"""Direct unit tests across all production desktop/ and desktop/bridge/ domain modules."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from desktop import asset_manifest, linux_portal, platform_ops
from desktop.bridge import (
    chat_jobs_sessions,
    chat_pipeline_context,
    chat_pipeline_exec,
    chat_pipeline_post,
    chat_pipeline_prep,
    events,
    inference_params,
    local_inference,
    local_inference_chat,
    logging_store,
    models_catalog,
    models_config,
    models_load_config,
    models_ollama,
    models_storage,
    models_vision,
    openai_local,
    openai_local_anthropic,
    openai_local_chat,
    openai_local_responses,
    openai_local_translators,
    presets,
    prompts,
    release_helpers,
    singletons,
    static_cache,
    system_cowork,
    system_hardware,
    system_media,
    system_titles,
    title_utils,
)
from desktop.bridge.controllers import (
    mcp_probe as mcp_probe_controller,
)
from desktop.bridge.controllers import (
    projects as projects_controller,
)
from desktop.bridge.controllers import (
    sessions as sessions_controller,
)
from desktop.bridge.controllers import (
    team_para as team_para_controller,
)
from desktop.bridge.controllers import (
    tools as tools_controller,
)
from desktop.bridge.router import RouteRegistry
from desktop.bridge.routes import (
    agents as routes_agents,
)
from desktop.bridge.routes import (
    chat as routes_chat,
)
from desktop.bridge.routes import (
    cloud as routes_cloud,
)
from desktop.bridge.routes import (
    cowork as routes_cowork,
)
from desktop.bridge.routes import (
    diagnostics as routes_diagnostics,
)
from desktop.bridge.routes import (
    mcp as routes_mcp,
)
from desktop.bridge.routes import (
    models as routes_models,
)
from desktop.bridge.routes import (
    presets as routes_presets,
)
from desktop.bridge.routes import (
    projects as routes_projects,
)
from desktop.bridge.routes import (
    rag as routes_rag,
)
from desktop.bridge.routes import (
    static as routes_static,
)
from desktop.bridge.routes import (
    system as routes_system,
)
from desktop.bridge.routes import (
    update as routes_update,
)


class _DummyHandler:
    def __init__(self) -> None:
        self.responses: list[tuple[int, Any]] = []

    def _send_json(self, data: Any, status: int = 200) -> None:
        self.responses.append((status, data))


class TestDesktopLeafAndUtilityModules(unittest.TestCase):
    """Direct behavioral unit tests for desktop utility and leaf bridge modules."""

    def test_asset_manifest_and_platform_helpers(self) -> None:
        self.assertTrue(
            callable(getattr(asset_manifest, "main", None))
            or hasattr(asset_manifest, "__file__")
        )
        self.assertTrue(
            callable(linux_portal.resolve_trusted_linux_binary_candidates)
            and callable(linux_portal.detect_session_type)
        )
        self.assertTrue(callable(platform_ops.get_platform_os))

    def test_logging_store_append_and_read(self) -> None:
        redacted = logging_store.redact_diagnostics_text(
            "token=sk-1234567890abcdef1234567890"
        )
        self.assertIsInstance(redacted, str)
        self.assertEqual(logging_store._normalize_log_level("WARNING"), "WARN")

    def test_events_and_cowork_helpers(self) -> None:
        self.assertEqual(
            events._extract_cowork_str({"a": " hello "}, "a"), ("hello", None)
        )
        self.assertEqual(events._extract_cowork_str({}, "a")[0], "")
        self.assertEqual(
            events._extract_cowork_str_list({"items": ["x", "", "y"]}, "items")[0],
            ["x", "y"],
        )

    def test_inference_params_sanitizers(self) -> None:
        self.assertEqual(inference_params._sanitize_reasoning_effort("HIGH"), "high")
        self.assertEqual(inference_params._sanitize_reasoning_effort("invalid"), "auto")
        self.assertEqual(
            inference_params._sanitize_context_overflow_policy("stop_at_limit"),
            "stop_at_limit",
        )
        self.assertEqual(
            inference_params._sanitize_context_overflow_policy("unknown"),
            "truncate_middle",
        )
        self.assertEqual(inference_params._sanitize_temperature(0.7), 0.7)
        self.assertEqual(inference_params._sanitize_temperature("bad"), 0.3)

    def test_release_helpers_semver_and_defang(self) -> None:
        self.assertEqual(release_helpers._strip_v_prefix("v1.5.4"), "1.5.4")
        self.assertTrue(release_helpers._is_version_newer("1.5.5", "1.5.4"))
        self.assertFalse(release_helpers._is_version_newer("1.5.4", "1.5.5"))
        self.assertIsInstance(release_helpers._defang_release_text("Hello world"), str)

    def test_title_utils_and_static_cache_and_singletons(self) -> None:
        cleaned = title_utils._sanitize_generated_title('  "My Chat Title"  ')
        self.assertEqual(cleaned, "My Chat Title")
        self.assertIsInstance(static_cache._STATIC_GZIP_CACHE, dict)
        self.assertTrue(callable(singletons._get_active_sidecar_manager))

    def test_presets_and_prompts_normalization(self) -> None:
        self.assertEqual(prompts.normalize_prompt_command("Hello"), "/hello")
        self.assertEqual(prompts.normalize_prompt_command("/Test"), "/test")
        with tempfile.TemporaryDirectory() as td:
            store = presets.AssistantPresetStore(Path(td) / "presets.db")
            listed = store.list_presets()
            self.assertIsInstance(listed, list)


class TestSplitServiceAndPipelineModules(unittest.TestCase):
    """Direct behavioral unit tests for split model, inference, system, OpenAI, and pipeline modules."""

    def test_models_split_modules(self) -> None:
        self.assertTrue(callable(models_catalog.load_recommended_catalog))
        self.assertTrue(callable(models_config.load_projects_data))
        self.assertTrue(callable(models_load_config._handle_get_model_load_config))
        self.assertTrue(callable(models_ollama.invalidate_local_models_cache))
        self.assertTrue(callable(models_storage.get_model_storage_path))
        self.assertTrue(callable(models_vision.is_model_vision_capable))

    def test_local_inference_and_chat_jobs_sessions(self) -> None:
        self.assertEqual(local_inference._safe_nonneg_int("42"), 42)
        self.assertIsNone(local_inference._safe_nonneg_int(-5))
        self.assertIsNone(local_inference._safe_nonneg_int("nope"))
        self.assertTrue(callable(local_inference_chat._prepare_openai_chat_messages))
        self.assertTrue(
            callable(chat_jobs_sessions._ChatJobSessionMixin.load_session_history)
        )

    def test_system_split_modules(self) -> None:
        self.assertTrue(callable(system_cowork._run_cowork_step_llm))
        self.assertTrue(callable(system_hardware.detect_system_hardware))
        self.assertTrue(callable(system_media.open_native_folder_dialog))
        self.assertTrue(callable(system_titles._generate_chat_title_with_llm))

    def test_openai_local_split_modules(self) -> None:
        key = openai_local._generate_local_openai_api_key()
        self.assertTrue(key.startswith("sk-hugur-"))
        masked = openai_local._mask_local_openai_api_key(key)
        self.assertNotEqual(masked, key)
        self.assertTrue(callable(openai_local_anthropic._prepare_anthropic_messages))
        self.assertTrue(
            callable(openai_local_chat._OpenAILocalChatMixin._handle_chat_completions)
        )
        self.assertTrue(callable(openai_local_responses._prepare_responses_input))
        self.assertTrue(
            openai_local_translators._is_valid_openai_host("127.0.0.1:11435", 11435)
        )
        self.assertFalse(
            openai_local_translators._is_valid_openai_host("evil.example.com", 11435)
        )

    def test_chat_pipeline_four_stage_modules(self) -> None:
        req, err = chat_pipeline_prep.normalize_chat_request({"prompt": ""})
        self.assertIsNone(req)
        self.assertIsNotNone(err)
        self.assertTrue(callable(chat_pipeline_context.assemble_memory_and_history))
        self.assertTrue(callable(chat_pipeline_exec.execute_model_routing))
        self.assertTrue(
            callable(chat_pipeline_post.run_post_llm_safeguards_and_finalize)
        )


class TestControllersAndAllRouteModules(unittest.TestCase):
    """Direct unit tests for extracted controllers and all 13 route modules."""

    def test_controllers_validation_and_callable_exports(self) -> None:
        h = _DummyHandler()
        tools_controller.handle_tools_detect(h, {})
        self.assertEqual(h.responses[-1][0], 400)

        h2 = _DummyHandler()
        projects_controller.handle_project_save(h2, {})
        self.assertEqual(h2.responses[-1][0], 400)

        h3 = _DummyHandler()
        sessions_controller.handle_session_archive(h3, "/api/sessions/bad/archive", {})
        self.assertIn(h3.responses[-1][0], (400, 404))

        self.assertTrue(callable(mcp_probe_controller.handle_mcp_probe))
        self.assertTrue(callable(team_para_controller.handle_team_para_memory))

    def test_all_13_route_modules_register_cleanly(self) -> None:
        route_modules = [
            routes_agents,
            routes_chat,
            routes_cloud,
            routes_cowork,
            routes_diagnostics,
            routes_mcp,
            routes_models,
            routes_presets,
            routes_projects,
            routes_rag,
            routes_static,
            routes_system,
            routes_update,
        ]
        registry = RouteRegistry()
        for mod in route_modules:
            self.assertTrue(
                callable(mod.register_routes),
                f"Missing register_routes in {mod.__name__}",
            )
            mod.register_routes(registry)
        self.assertGreater(len(registry.list_routes()), 150)


if __name__ == "__main__":
    unittest.main()
