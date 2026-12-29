"""Tests & Negative Controls for Ternary Bonsai 2.5 Sidecar, Free Cloud FLUX, and Local stable-diffusion.cpp."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cloud_ai
import local_sidecars
import multi_agent
import sidecar_installer


class _FakeHTTPResp:
    def __init__(
        self, body: bytes, status: int = 200, headers: dict | None = None
    ) -> None:
        self._body = body
        self._offset = 0
        self.status = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        if self._offset >= len(self._body):
            return b""
        if n < 0:
            chunk = self._body[self._offset :]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset : self._offset + n]
        self._offset += len(chunk)
        return chunk

    def __enter__(self) -> _FakeHTTPResp:
        return self

    def __exit__(self, *args) -> None:
        return None


class TestTernaryBonsaiAndImageGeneration(unittest.TestCase):
    def test_sidecar_rejects_non_loopback_endpoints(self) -> None:
        with self.assertRaises(ValueError):
            local_sidecars.SidecarRuntimeManager(
                llama_endpoint="https://evil.example.com:11435"
            )
        with self.assertRaises(ValueError):
            local_sidecars._validate_loopback_url("http://169.254.169.254:11435")

    def test_hardware_fit_assessment_modes(self) -> None:
        fit = local_sidecars.assess_model_hardware_fit(
            "ternary-bonsai-2.5-27b-q2_0", 7.67
        )
        self.assertIn(
            fit.fit_mode,
            ("GPU_FULL", "HYBRID_GPU_RAM_OFFLOAD", "CPU_RAM_ONLY", "LOW_HEADROOM_WARN"),
        )
        self.assertTrue(len(fit.advisory) > 10)

    def test_linux_nvidia_vram_detection_and_cuda_backend_fit(self) -> None:
        import subprocess

        resolved_smi = Path("/usr/lib/nvidia/current/nvidia-smi")
        ok_proc = SimpleNamespace(
            returncode=0,
            stdout=(
                "0, NVIDIA RTX 3070, 8192, 512, 7680\n"
                "1, NVIDIA RTX 4090, 24576.5, 1024, 23552\n"
                "2, NVIDIA Unknown, [N/A], [N/A], [N/A]\n"
            ),
            stderr="",
        )
        hdp = local_sidecars.hardware_deep_probe

        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpus_via_nvml", return_value=None),
            patch.object(hdp, "_SMI_CACHE", None),
            patch.object(hdp, "_SMI_CACHE_TS", 0.0),
            patch.object(
                hdp,
                "_resolve_trusted_linux_path",
                side_effect=lambda p, **_kw: (
                    resolved_smi if str(p) == "/usr/bin/nvidia-smi" else None
                ),
            ),
            patch.object(hdp.subprocess, "run", return_value=ok_proc) as mock_run,
        ):
            vram = local_sidecars._detect_nvidia_vram_mb()
            self.assertEqual(vram, 24576)
            self.assertIsInstance(vram, int)
            args, kwargs = mock_run.call_args
            self.assertEqual(args[0][0], str(resolved_smi))
            self.assertIs(kwargs.get("shell"), False)
            self.assertEqual(kwargs.get("creationflags"), 0)

            backend = local_sidecars.detect_gpu_backend()
            self.assertEqual(backend["backend"], "cuda")
            self.assertEqual(backend["vram_mb"], 24576)
            self.assertIn("CUDA", backend["label"])

            fake_snap = {"avail_ram_mb": 16000.0}
            with patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=fake_snap,
            ):
                fit = local_sidecars.assess_model_hardware_fit(
                    "ternary-bonsai-2.5-27b-q2_0", 7.67
                )
                self.assertEqual(fit.fit_mode, "GPU_FULL")
                self.assertEqual(fit.vram_mb, 24576)
                self.assertEqual(fit.recommended_gpu_layers, 99)
            # All 3 calls within _SMI_CACHE_TTL_SEC reused the single cached nvidia-smi invocation
            self.assertEqual(mock_run.call_count, 1)

        # Edge cases: [N/A] rows, non-zero exit code, timeout, untrusted symlink, and macOS
        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpus_via_nvml", return_value=None),
            patch.object(hdp, "_resolve_trusted_linux_path", return_value=resolved_smi),
        ):
            with (
                patch.object(hdp, "_SMI_CACHE", None),
                patch.object(hdp, "_SMI_CACHE_TS", 0.0),
                patch.object(
                    hdp.subprocess,
                    "run",
                    return_value=SimpleNamespace(
                        returncode=0,
                        stdout="0, NVIDIA GPU, [N/A], [N/A], [N/A]\n1, NVIDIA GPU, [Not Supported], [N/A], [N/A]\n",
                        stderr="",
                    ),
                ),
            ):
                self.assertIsNone(local_sidecars._detect_nvidia_vram_mb())
            with (
                patch.object(hdp, "_SMI_CACHE", None),
                patch.object(hdp, "_SMI_CACHE_TS", 0.0),
                patch.object(
                    hdp.subprocess,
                    "run",
                    return_value=SimpleNamespace(
                        returncode=1, stdout="", stderr="failed"
                    ),
                ),
            ):
                self.assertIsNone(local_sidecars._detect_nvidia_vram_mb())
            with (
                patch.object(hdp, "_SMI_CACHE", None),
                patch.object(hdp, "_SMI_CACHE_TS", 0.0),
                patch.object(
                    hdp.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(
                        cmd=[str(resolved_smi)], timeout=2.5
                    ),
                ),
            ):
                self.assertIsNone(local_sidecars._detect_nvidia_vram_mb())

        with (
            patch.object(local_sidecars.sys, "platform", "darwin"),
            patch.object(hdp.subprocess, "run") as mock_darwin_run,
        ):
            self.assertIsNone(local_sidecars._detect_nvidia_vram_mb())
            mock_darwin_run.assert_not_called()

    def test_router_and_multi_agent_prefer_bonsai_when_available(self) -> None:
        installed = [
            "llama3.2:3b",
            "qwen2.5-coder:7b",
            "deepseek-r1:7b",
            "ternary-bonsai-2.5-27b-q2_0",
        ]
        chosen = cloud_ai.resolve_local_virtual_model("auto:smart", installed)
        self.assertEqual(chosen, "ternary-bonsai-2.5-27b-q2_0")

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(
                os.environ, {"PAI_TEAM_CONFIG": str(Path(td) / "team_config.json")}
            ),
            patch.object(
                multi_agent, "discover_available_models", return_value=installed
            ),
        ):
            reg = multi_agent.TeamRoleModelRegistry()
            self.assertEqual(
                reg.role_models["senior_developer"], "ternary-bonsai-2.5-27b-q2_0"
            )
            self.assertEqual(reg.role_models["debugger"], "ternary-bonsai-2.5-27b-q2_0")

    def test_generate_image_cloud_supports_free_pollinations_and_validates_magic_bytes(
        self,
    ) -> None:
        png_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 64)
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}),
            patch("pathlib.Path.home", return_value=Path(td)),
            patch("cloud_ai.get_provider_key", return_value=None),
            patch("cloud_ai.load_cloud_config", return_value={"configured_models": []}),
            patch("cloud_ai._guarded_urlopen", return_value=_FakeHTTPResp(png_bytes)),
        ):
            ok, uri, out_path, fname = cloud_ai.generate_image_cloud(
                "A serene Sri Lankan sunset", model="pollinations-flux"
            )
            self.assertTrue(ok)
            self.assertTrue(uri.startswith("data:image/png;base64,"))
            self.assertTrue(Path(out_path).is_file())
            self.assertTrue(fname.endswith(".png"))

        # Negative control: corrupt HTML instead of PNG/JPEG must fail closed
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}),
            patch("pathlib.Path.home", return_value=Path(td)),
            patch("cloud_ai.get_provider_key", return_value=None),
            patch("cloud_ai.load_cloud_config", return_value={"configured_models": []}),
            patch(
                "cloud_ai._guarded_urlopen",
                return_value=_FakeHTTPResp(b"<html>not an image</html>"),
            ),
        ):
            ok_bad, msg_bad, f_bad, _ = cloud_ai.generate_image_cloud(
                "A bridge", model="pollinations-flux"
            )
            self.assertFalse(ok_bad)
            self.assertIsNone(f_bad)
            self.assertTrue(len(msg_bad) > 10)

    def test_local_sdcpp_offline_image_generation_and_magic_validation(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            bin_dir = Path(td) / "bin" / "stable-diffusion.cpp"
            bin_dir.mkdir(parents=True)
            fake_exe = bin_dir / ("sd-cli.exe" if sys.platform == "win32" else "sd-cli")
            fake_exe.write_bytes(b"MZ")

            img_dir = Path(td) / "models" / "image"
            img_dir.mkdir(parents=True)
            (img_dir / "flux1-schnell-q4_k.gguf").write_bytes(b"GGUF")
            (img_dir / "ae.safetensors").write_bytes(b"AE")
            (img_dir / "clip_l.safetensors").write_bytes(b"CLIP")
            (img_dir / "t5xxl_fp8_e4m3fn.safetensors").write_bytes(b"T5")

            sc = local_sidecars.SidecarRuntimeManager()

            def _fake_run(cmd, **_kwargs):
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_bytes(b"\x89PNG\r\n\x1a\nTESTPNG")
                return SimpleNamespace(returncode=0, stderr="", stdout="done")

            with (
                patch.object(
                    local_sidecars,
                    "check_runtime_admission",
                    return_value={
                        "allowed": True,
                        "recommended_ctx_size": 4096,
                        "recommended_gpu_layers": 26,
                    },
                ),
                patch.object(local_sidecars.subprocess, "run", side_effect=_fake_run),
            ):
                ok, data_uri, out_f, fname = sc.generate_image_local_sdcpp(
                    "Mountain valley", model_tag="flux-1-schnell-q4"
                )
                self.assertTrue(ok)
                self.assertTrue(data_uri.startswith("data:image/png;base64,"))
                self.assertTrue(Path(out_f).is_file())

            # Negative control: non-PNG output from binary is deleted and rejected
            def _bad_run(cmd, **_kwargs):
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_bytes(b"NOT_AN_IMAGE")
                return SimpleNamespace(returncode=0, stderr="", stdout="")

            with (
                patch.object(
                    local_sidecars,
                    "check_runtime_admission",
                    return_value={
                        "allowed": True,
                        "recommended_ctx_size": 4096,
                        "recommended_gpu_layers": 26,
                    },
                ),
                patch.object(local_sidecars.subprocess, "run", side_effect=_bad_run),
            ):
                ok2, err2, out2, _ = sc.generate_image_local_sdcpp(
                    "Bad file test", model_tag="flux-1-schnell-q4"
                )
                self.assertFalse(ok2)
                self.assertIsNone(out2)
                self.assertIn("PNG/JPEG", err2)

    def test_gate1_readiness_storage_sync_and_installer_security(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            custom_root = Path(td) / "CustomModels"
            custom_root.mkdir()
            sc = local_sidecars.SidecarRuntimeManager(storage_root=custom_root)
            gguf_dir = local_sidecars.get_gguf_models_dir(custom_root)
            (gguf_dir / "Ternary-Bonsai-2.5-27B-Q2_0.gguf").write_bytes(b"GGUF_TEST")
            listed = sc.list_installed_gguf_models()
            self.assertEqual(
                [m["name"] for m in listed], ["ternary-bonsai-2.5-27b-q2_0"]
            )

            readiness = local_sidecars.assess_install_and_run_readiness(
                "ternary-bonsai-2.5-27b-q2_0", target_path=str(custom_root)
            )
            self.assertTrue(readiness["disk_free_gb"] >= 0.0)
            self.assertIn("required_disk_gb", readiness)
            self.assertIn("gpu_backend", readiness)

            adm = local_sidecars.check_runtime_admission(
                "ternary-bonsai-2.5-27b-q2_0", 7.67
            )
            self.assertIn("recommended_ctx_size", adm)

            # Negative control: installer blocks disallowed hosts, zip-slip archives, and offline air-gap
            with self.assertRaises(ValueError):
                sidecar_installer._validated_open(
                    "https://evil-host.example.com/model.gguf"
                )
            ok_off, msg_off = sidecar_installer.provision_runtime_and_model(
                "ternary-bonsai-2.5-27b-q2_0",
                storage_path=str(custom_root),
                offline_check_fn=lambda: False,
            )
            self.assertFalse(ok_off)
            self.assertIn("Offline", msg_off)

            import zipfile as _zf

            evil_zip = Path(td) / "evil_runtime.zip"
            with _zf.ZipFile(evil_zip, "w") as z:
                z.writestr("../escape.exe", b"MZ")
            with self.assertRaises(ValueError):
                sidecar_installer._safe_extract_zip(evil_zip, Path(td) / "extract")

            # Negative control: FLUX missing companion weights (ae/clip_l/t5xxl) fails closed clearly
            bin_dir = Path(td) / "bin" / "stable-diffusion.cpp"
            bin_dir.mkdir(parents=True)
            (
                bin_dir / ("sd-cli.exe" if sys.platform == "win32" else "sd-cli")
            ).write_bytes(b"MZ")
            img_dir = local_sidecars.get_image_models_dir(custom_root)
            (img_dir / "flux1-schnell-q4_k.gguf").write_bytes(b"GGUF")
            ok_flux, msg_flux, _, _ = sc.generate_image_local_sdcpp(
                "Cat", model_tag="flux-1-schnell-q4"
            )
            self.assertFalse(ok_flux)
            self.assertIn("ae.safetensors", msg_flux)

    def test_audit_fixes_zip_stream_limit_html_rejection_unc_path_abort_and_admission(
        self,
    ) -> None:
        import threading
        import zipfile as _zf

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            # 1. Negative control: spoofed info.file_size ZIP bomb caught via actual decompressed byte counter
            spoof_zip = Path(td) / "spoof_bomb.zip"
            with _zf.ZipFile(spoof_zip, "w", compression=_zf.ZIP_DEFLATED) as z:
                z.writestr("big.bin", b"A" * (600 * 1024))
            with patch.object(
                sidecar_installer, "MAX_RUNTIME_ARCHIVE_BYTES", 256 * 1024
            ):
                with self.assertRaises(ValueError) as ctx:
                    sidecar_installer._safe_extract_zip(
                        spoof_zip, Path(td) / "out_bomb"
                    )
                self.assertIn("extraction limit", str(ctx.exception).lower())

            # 2. Negative control: HTML gated response masquerading as binary GGUF weight rejected
            html_resp = _FakeHTTPResp(
                b"<!doctype html><html>Sign in</html>",
                headers={"Content-Type": "text/html"},
            )
            with patch.object(
                sidecar_installer, "_validated_open", return_value=html_resp
            ):
                with self.assertRaises(ValueError):
                    sidecar_installer._stream_download_resumable(
                        "https://huggingface.co/test/model.gguf",
                        Path(td) / "model.gguf",
                    )

            # 3. Negative control: pre-set abort_event halts download loop cleanly
            abort_ev = threading.Event()
            abort_ev.set()
            bin_resp = _FakeHTTPResp(
                b"GGUF" + b"\x00" * 4096,
                headers={"Content-Type": "application/octet-stream"},
            )
            with patch.object(
                sidecar_installer, "_validated_open", return_value=bin_resp
            ):
                with self.assertRaises(InterruptedError):
                    sidecar_installer._stream_download_resumable(
                        "https://huggingface.co/test/ok.gguf",
                        Path(td) / "ok.gguf",
                        abort_event=abort_ev,
                    )

            # 4. Negative control: UNC & ADS storage paths blocked in both installer and bridge_server
            with self.assertRaises(ValueError):
                sidecar_installer.validate_safe_storage_path(r"\\evil-smb\models")
            with self.assertRaises(ValueError):
                sidecar_installer.validate_safe_storage_path(r"C:\models:stream")
            self.assertFalse(bridge_server.set_model_storage_path(r"\\evil-smb\models"))

            # 5. Negative control: Gate 3 blocks admission under <1024 MB free RAM & infers 27B/70B sizes
            self.assertGreaterEqual(
                local_sidecars._estimate_model_size_gb("qwen2.5:32b"), 18.0
            )
            self.assertGreaterEqual(
                local_sidecars._estimate_model_size_gb("llama3.3:70b"), 40.0
            )
            low_snap = {
                "avail_ram_mb": 700.0,
                "budget": SimpleNamespace(compute_tier="COMPRESSED"),
            }
            with (
                patch.object(
                    local_sidecars.hardware_telemetry.HardwareTelemetry,
                    "get_system_snapshot",
                    return_value=low_snap,
                ),
                patch.object(
                    local_sidecars, "_detect_nvidia_vram_mb", return_value=8192
                ),
            ):
                adm_low = local_sidecars.check_runtime_admission("llama3.2:3b", 0.0)
                self.assertFalse(adm_low["allowed"])

            # 6. Parity: _get_active_sidecar_manager picks up configured custom models_path & set_model_storage_path accepts valid paths
            custom_p = str(Path(td) / "ActiveCustom")
            Path(custom_p).mkdir(parents=True, exist_ok=True)
            with patch.dict(
                os.environ, {"PAI_CONFIG_DIR": td, "PAI_DISABLE_WINREG": "1"}
            ):
                self.assertTrue(bridge_server.set_model_storage_path(custom_p))
            with patch.object(
                bridge_server, "get_model_storage_path", return_value=custom_p
            ):
                active_mgr = bridge_server._get_active_sidecar_manager()
                self.assertEqual(str(active_mgr.storage_root), custom_p)

    def test_release_list_skips_non_binary_latest_pairs_cudart_and_detects_missing_cuda_dlls(
        self,
    ) -> None:
        import json

        # 1. Simulate ggml-org/llama.cpp returning b12700 (no win zips) before b12780 (with cuda + cudart + vulkan)
        releases_payload = [
            {
                "tag_name": "b12700",
                "draft": False,
                "assets": [
                    {
                        "name": "llama-b12700.tar.gz",
                        "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12700/x.tar.gz",
                    }
                ],
            },
            {
                "tag_name": "b12780",
                "draft": False,
                "assets": [
                    {
                        "name": "cudart-llama-bin-win-cuda-12.4-x64.zip",
                        "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12780/cudart.zip",
                        "size": 373000000,
                    },
                    {
                        "name": "llama-b12780-bin-win-cuda-12.4-x64.zip",
                        "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12780/cuda.zip",
                        "size": 343000000,
                    },
                    {
                        "name": "llama-b12780-bin-win-vulkan-x64.zip",
                        "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12780/vulkan.zip",
                        "size": 37000000,
                    },
                ],
            },
        ]
        with patch.object(
            sidecar_installer,
            "_validated_open",
            return_value=_FakeHTTPResp(json.dumps(releases_payload).encode("utf-8")),
        ):
            rel, asset, err = sidecar_installer._find_latest_binary_release(
                "ggml-org/llama.cpp",
                gpu_backend="cuda",
                runtime="llama.cpp",
                min_build=sidecar_installer.MIN_LLAMA_CPP_BUILD,
            )
            self.assertIsNone(err)
            self.assertEqual(rel["tag_name"], "b12780")
            self.assertEqual(asset["name"], "llama-b12780-bin-win-cuda-12.4-x64.zip")
            cudart = sidecar_installer._select_cudart_asset(
                rel["assets"], asset["name"]
            )
            self.assertIsNotNone(cudart)
            self.assertEqual(cudart["name"], "cudart-llama-bin-win-cuda-12.4-x64.zip")

        # 2. Missing cudart64_12.dll alongside ggml-cuda.dll marks folder unhealthy on Windows
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            sd_dir = Path(td) / "bin" / "stable-diffusion.cpp"
            sd_dir.mkdir(parents=True)
            (sd_dir / "sd-cli.exe").write_bytes(b"MZ")
            (sd_dir / "ggml-cuda.dll").write_bytes(b"MZ")
            if sys.platform == "win32":
                self.assertTrue(local_sidecars._has_missing_cuda_runtime_dlls(sd_dir))
                with patch.object(
                    local_sidecars, "_has_missing_cuda_runtime_dlls", return_value=True
                ):
                    self.assertIsNone(local_sidecars.find_sd_cpp_binary())
            (sd_dir / "cudart64_12.dll").write_bytes(b"MZ")
            (sd_dir / "cublas64_12.dll").write_bytes(b"MZ")
            self.assertFalse(local_sidecars._has_missing_cuda_runtime_dlls(sd_dir))

        # 3. Verify FLUX VAE URL is no longer pointing to 401-gated black-forest-labs repo
        flux_spec = local_sidecars.get_model_spec("flux-1-schnell-q4")
        vae_urls = [
            f["url"] for f in flux_spec["files"] if f["filename"] == "ae.safetensors"
        ]
        self.assertTrue(
            vae_urls and "black-forest-labs/FLUX.1-schnell" not in vae_urls[0]
        )
        self.assertGreaterEqual(
            sidecar_installer.MAX_RUNTIME_ARCHIVE_BYTES, 2 * 1024 * 1024 * 1024
        )

    def test_hf_cdn_redirect_allowed_evil_blocked_and_transient_drop_resumes(
        self,
    ) -> None:
        import http.client
        import urllib.request

        # 1. us.aws.cdn.hf.co is accepted by provision host allowlist & Auth stripped cross-origin
        handler = sidecar_installer._SafeProvisionRedirectHandler()
        orig_req = urllib.request.Request(
            "https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/Ternary-Bonsai-2.5-27B-Q2_0.gguf",
            headers={"Authorization": "Bearer hf_secret_tok"},
        )
        cdn_url = "https://us.aws.cdn.hf.co/xet-bridge-us/blob123"
        next_req = handler.redirect_request(orig_req, None, 302, "Found", {}, cdn_url)
        self.assertIsNotNone(next_req)
        self.assertNotIn("Authorization", dict(next_req.header_items()))

        with self.assertRaises(Exception):
            handler.redirect_request(
                orig_req,
                None,
                302,
                "Found",
                {},
                "https://evil.example.com/payload.gguf",
            )
        with self.assertRaises(Exception):
            handler.redirect_request(
                orig_req, None, 302, "Found", {}, "http://127.0.0.1:8080/internal"
            )

        # 1b. Verify inheritance, max_redirections=5, all six sensitive headers stripped on CDN hop,
        #     credentials preserved on HTTPS huggingface.co hops, stripped on HTTP downgrade, and offline block.
        self.assertIsInstance(
            handler, sidecar_installer.net_guard.GuardedRedirectHandler
        )
        self.assertEqual(handler.max_redirections, 5)
        full_headers = {
            "Authorization": "Bearer hf_secret_tok",
            "Proxy-Authorization": "Basic proxy_secret",
            "Cookie": "hf_session=secret",
            "Mcp-Session-Id": "mcp-sess-999",
            "X-Goog-Api-Key": "AIza-fake-key",
            "X-Api-Key": "sk-fake-key",
            "User-Agent": "PAI-Provisioner/1.0",
        }
        hf_req = urllib.request.Request(
            "https://huggingface.co/org/model/resolve/main/weights.gguf",
            headers=full_headers,
        )
        with patch.object(
            sidecar_installer.net_guard,
            "validate_url",
            return_value=(None, ["93.184.216.34"]),
        ):
            cdn_req = handler.redirect_request(hf_req, None, 302, "Found", {}, cdn_url)
            self.assertIsNotNone(cdn_req)
            cdn_hdrs = {k.lower() for k, _ in cdn_req.header_items()}
            for hdr in sidecar_installer.net_guard.SENSITIVE_REDIRECT_HEADERS:
                self.assertNotIn(hdr, cdn_hdrs)
            self.assertIn("user-agent", cdn_hdrs)

            hf_sub_req = handler.redirect_request(
                hf_req,
                None,
                302,
                "Found",
                {},
                "https://cdn-lfs.huggingface.co/repos/blob123",
            )
            self.assertIsNotNone(hf_sub_req)
            hf_sub_hdrs = {k.lower() for k, _ in hf_sub_req.header_items()}
            self.assertIn("authorization", hf_sub_hdrs)
            self.assertIn("cookie", hf_sub_hdrs)

            hf_downgrade_req = handler.redirect_request(
                hf_req,
                None,
                302,
                "Found",
                {},
                "http://huggingface.co/org/model/resolve/main/weights.gguf",
            )
            self.assertIsNotNone(hf_downgrade_req)
            hf_downgrade_hdrs = {k.lower() for k, _ in hf_downgrade_req.header_items()}
            for hdr in sidecar_installer.net_guard.SENSITIVE_REDIRECT_HEADERS:
                self.assertNotIn(hdr, hf_downgrade_hdrs)

        with patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "0"}):
            with self.assertRaises(sidecar_installer.net_guard.OfflineModeRejected):
                handler.redirect_request(hf_req, None, 302, "Found", {}, cdn_url)

        # 2. Transient IncompleteRead mid-stream automatically resumes using Range: bytes=...
        full_blob = b"GGUF" + (b"X" * 4096)

        class _DroppingResp:
            def __init__(
                self, data: bytes, fail_after: int | None, status: int
            ) -> None:
                self._data = data
                self._pos = 0
                self._fail_after = fail_after
                self.status = status
                self.headers = {
                    "Content-Length": str(len(data)),
                    "Content-Type": "application/octet-stream",
                }

            def read(self, n: int = -1) -> bytes:
                if self._fail_after is not None and self._pos >= self._fail_after:
                    raise http.client.IncompleteRead(
                        self._data[: self._pos], len(full_blob) - self._pos
                    )
                end = len(self._data) if n < 0 else min(len(self._data), self._pos + n)
                if self._fail_after is not None:
                    end = min(end, self._fail_after)
                chunk = self._data[self._pos : end]
                self._pos = end
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

        calls = []

        def _fake_open(url, headers=None, timeout=60.0):
            rng = (headers or {}).get("Range")
            calls.append(rng)
            if rng is None:
                return _DroppingResp(full_blob, fail_after=1500, status=200)
            off = int(rng.split("=")[1].rstrip("-"))
            return _DroppingResp(full_blob[off:], fail_after=None, status=206)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(sidecar_installer, "_validated_open", side_effect=_fake_open),
            patch.object(sidecar_installer, "DOWNLOAD_CHUNK_BYTES", 512),
            patch.object(sidecar_installer.time, "sleep", return_value=None),
        ):
            out = sidecar_installer._stream_download_resumable(
                "https://huggingface.co/test/model.gguf",
                Path(td) / "model.gguf",
            )
            self.assertTrue(out.is_file())
            self.assertEqual(out.read_bytes(), full_blob)
            self.assertEqual(calls, [None, "bytes=1500-"])

    def test_bonsai_gpu_offload_503_500_retry_and_team_cowork_integration(self) -> None:
        import json
        import urllib.error

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        # 1. With 6141 MB VRAM and low free RAM, offload layers stay high (>= 16), never hardcoded 4
        low_snap = {
            "avail_ram_mb": 900.0,
            "budget": SimpleNamespace(compute_tier="COMPRESSED"),
        }
        with (
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=low_snap,
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=6141),
        ):
            fit = local_sidecars.assess_model_hardware_fit(
                "ternary-bonsai-2.5-27b-q2_0", 7.15
            )
            self.assertGreaterEqual(fit.recommended_gpu_layers, 16)

        # 2. query_llama_cpp retries 503 warming up and 500 oversized prompt cleanly
        sc = local_sidecars.SidecarRuntimeManager()
        attempt_prompts = []

        class _MockOpener:
            def open(self, req, timeout=60):
                body = json.loads(req.data.decode("utf-8"))
                attempt_prompts.append(len(body["messages"][0]["content"]))
                idx = len(attempt_prompts)
                if idx == 1:
                    raise urllib.error.HTTPError(
                        req.full_url, 503, "Loading model", {}, None
                    )
                if idx == 2:
                    raise urllib.error.HTTPError(
                        req.full_url, 500, "Context overflow", {}, None
                    )
                return _FakeHTTPResp(
                    json.dumps(
                        {
                            "choices": [
                                {"message": {"content": "def add(a, b): return a + b"}}
                            ]
                        }
                    ).encode("utf-8")
                )

        with (
            patch.object(sc, "_ensure_llama_server_for_model", return_value=(True, "")),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_MockOpener(),
            ),
            patch.object(local_sidecars.time, "sleep", return_value=None),
        ):
            ok_q, res_q = sc.query_llama_cpp(
                "x" * 14000, model_name="ternary-bonsai-2.5-27b-q2_0"
            )
            self.assertTrue(ok_q)
            self.assertIn("def add", res_q)
            self.assertLessEqual(attempt_prompts[0], 9250)
            self.assertLessEqual(attempt_prompts[-1], 4850)

        # 3. multi_agent TeamRoleModelRegistry sees Bonsai on disk even when server not yet started
        ls_mod = sys.modules.get("research.local_sidecars", local_sidecars)
        with (
            patch.object(
                ls_mod,
                "find_llama_server_binary",
                return_value=Path("llama-server.exe"),
            ),
            patch.object(
                ls_mod.SidecarRuntimeManager,
                "is_llama_server_running",
                return_value=False,
            ),
            patch.object(
                ls_mod.SidecarRuntimeManager,
                "list_installed_gguf_models",
                return_value=[{"name": "ternary-bonsai-2.5-27b-q2_0"}],
            ),
        ):
            with patch("urllib.request.build_opener", side_effect=OSError("offline")):
                found = multi_agent.discover_available_models()
                self.assertIn("ternary-bonsai-2.5-27b-q2_0", found)

        # 4. Cowork _run_cowork_step_llm resolves "auto" to installed ternary-bonsai instead of literal "auto"
        called_models = []
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "get_current_model", return_value="auto"),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=(
                    [{"name": "ternary-bonsai-2.5-27b-q2_0", "model_type": "text"}],
                    False,
                ),
            ),
            patch.object(
                bridge_server,
                "_execute_local_ollama_query",
                side_effect=lambda m, p, **kw: (
                    called_models.append(m) or (True, "CONFIRMED")
                ),
            ),
        ):
            ok_cw, rep_cw = bridge_server._run_cowork_step_llm(
                "Build step 1", "System prompt", 4096, 512
            )
            self.assertTrue(ok_cw)
            self.assertEqual(called_models, ["ternary-bonsai-2.5-27b-q2_0"])

    def test_memory_optimizer_mutual_exclusion_64_layer_and_sse_streaming(self) -> None:
        import memory_optimizer

        # 1. Mutual exclusion: prepare_memory_for_engine stops running llama-server & evicts idle Ollama before sd.cpp
        mgr = local_sidecars.SidecarRuntimeManager()
        stopped = []
        evicted_calls = []
        with (
            patch.object(mgr, "is_llama_server_running", return_value=True),
            patch.object(
                mgr, "stop_llama_server", side_effect=lambda: stopped.append(True)
            ),
            patch.object(
                memory_optimizer,
                "evict_ollama_loaded_models",
                side_effect=lambda except_model=None: (
                    evicted_calls.append(except_model) or ["qwen2.5-coder:7b"]
                ),
            ),
        ):
            res = memory_optimizer.prepare_memory_for_engine("sd.cpp", sidecar_mgr=mgr)
            self.assertEqual(stopped, [True])
            self.assertEqual(evicted_calls, [None])
            self.assertIn("Stopped idle llama.cpp sidecar server", res["actions"])

        # 2. 64-layer fit calculation & streaming FLUX peak calibration (~5.5 GB vs 11.5 GB)
        snap = {
            "avail_ram_mb": 2000.0,
            "budget": SimpleNamespace(compute_tier="BALANCED"),
        }
        flux_deep_snap = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 3000.0,
                "commit_total_mb": 10000.0,
                "commit_limit_mb": 24000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 6GB",
                        "vram_free_mb": 6141.0,
                        "vram_total_mb": 6141.0,
                    }
                ]
            },
        }
        with (
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=snap,
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=flux_deep_snap,
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=6141),
        ):
            fit_27b = local_sidecars.assess_model_hardware_fit(
                "ternary-bonsai-2.5-27b-q2_0", 7.15
            )
            self.assertGreaterEqual(fit_27b.recommended_gpu_layers, 40)
            adm_flux = local_sidecars.check_runtime_admission(
                "flux-1-schnell-q4", 11.5, streaming_image=True
            )
            self.assertTrue(adm_flux["allowed"])

        # 3. SSE streaming response assembly in query_llama_cpp
        sse_body = (
            b'data: {"choices":[{"delta":{"content":"```python\\n"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"print(42)"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"\\n```"}}]}\n\n'
            b"data: [DONE]\n\n"
        )

        class _StreamResp:
            def __init__(self, raw: bytes) -> None:
                self._lines = raw.splitlines(keepends=True)
                self._idx = 0
                self.headers = {"Content-Type": "text/event-stream"}

            def readline(self) -> bytes:
                if self._idx >= len(self._lines):
                    return b""
                ln = self._lines[self._idx]
                self._idx += 1
                return ln

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

        class _StreamOpener:
            def open(self, req, timeout=45):
                return _StreamResp(sse_body)

        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_StreamOpener(),
            ),
        ):
            ok_s, txt_s = mgr.query_llama_cpp(
                "Print 42", model_name="ternary-bonsai-2.5-27b-q2_0"
            )
            self.assertTrue(ok_s)
            self.assertIn("print(42)", txt_s)

        # 4. Negative control: FLUX with <1024 MB RAM still fails closed even in streaming mode
        low_snap = {
            "avail_ram_mb": 650.0,
            "budget": SimpleNamespace(compute_tier="COMPRESSED"),
        }
        with (
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=low_snap,
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=6141),
        ):
            adm_bad = local_sidecars.check_runtime_admission(
                "flux-1-schnell-q4", 11.5, streaming_image=True
            )
            self.assertFalse(adm_bad["allowed"])

    def test_free_keyless_cloud_flux_fallback_and_image_save_as(self) -> None:
        import base64
        import http.client
        import json
        import threading

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        # 1. Both cloudflare-flux-schnell and hf-flux-schnell fall back cleanly to Free Keyless Pollinations FLUX
        valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        seen_urls = []

        def _fake_urlopen(
            req_or_url, timeout=30.0, allow_private=False, allow_redirects=True
        ):
            u = (
                req_or_url.full_url
                if hasattr(req_or_url, "full_url")
                else str(req_or_url)
            )
            seen_urls.append(u)
            return _FakeHTTPResp(
                valid_png, status=200, headers={"Content-Type": "image/png"}
            )

        with (
            tempfile.TemporaryDirectory() as td,
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(cloud_ai, "get_provider_key", return_value=""),
            patch.object(cloud_ai, "_guarded_urlopen", side_effect=_fake_urlopen),
        ):
            for tag in ("cloudflare-flux-schnell", "hf-flux-schnell"):
                ok_g, data_uri, fpath, fname = cloud_ai.generate_image_cloud(
                    "blue tree", model=tag
                )
                self.assertTrue(ok_g)
                self.assertTrue(data_uri.startswith("data:image/png;base64,"))
                self.assertTrue(Path(fpath).is_file())
            self.assertEqual(len(seen_urls), 2)
            self.assertTrue(all("image.pollinations.ai" in u for u in seen_urls))

        # 2. /api/models/pull enables both presets without requiring HF/CF keys; /api/image/save_as validates & saves
        srv = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            b64_png = base64.b64encode(valid_png).decode("ascii")
            hdrs = {
                "Content-Type": "application/json",
                "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
            }

            def _req(path: str, payload: dict):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", path, body=json.dumps(payload), headers=hdrs)
                r = c.getresponse()
                raw = r.read().decode("utf-8", errors="replace")
                st_code = r.status
                c.close()
                return st_code, raw

            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(
                    os.environ, {"PAI_CONFIG_DIR": td, "PAI_DISABLE_WINREG": "1"}
                ),
                patch("pathlib.Path.home", return_value=Path(td)),
                patch.object(bridge_server, "is_internet_enabled", return_value=True),
                patch.object(bridge_server, "get_provider_key", return_value=""),
                patch.object(bridge_server, "create_physical_model_folder"),
                patch.object(bridge_server, "set_installed_image_model") as mock_reg,
            ):
                for tag in ("cloudflare-flux-schnell", "hf-flux-schnell"):
                    st_p, body_p = _req("/api/models/pull", {"model": tag, "path": td})
                    self.assertEqual(st_p, 200)
                    self.assertIn('"status": "success"', body_p)
                    mock_reg.assert_any_call(tag, is_installed=True)

                # Valid PNG + path traversal filename sanitized -> writes inside picked folder
                save_dir = Path(td) / "Desktop"
                save_dir.mkdir(parents=True, exist_ok=True)
                with patch.object(
                    bridge_server,
                    "open_native_folder_dialog",
                    return_value=str(save_dir),
                ):
                    st_s, body_s = _req(
                        "/api/image/save_as",
                        {
                            "data_url": f"data:image/png;base64,{b64_png}",
                            "filename": "../../evil/my art.png",
                        },
                    )
                    self.assertEqual(st_s, 200)
                    res_s = json.loads(body_s)
                    self.assertTrue(res_s["success"])
                    saved = Path(res_s["saved_path"])
                    self.assertEqual(saved.parent.resolve(), save_dir.resolve())
                    self.assertEqual(saved.name, "my_art.png")
                    self.assertEqual(saved.read_bytes(), valid_png)

                # Negative control: cancel folder picker returns cancelled cleanly
                with patch.object(
                    bridge_server, "open_native_folder_dialog", return_value=None
                ):
                    st_c, body_c = _req(
                        "/api/image/save_as",
                        {
                            "data_url": f"data:image/png;base64,{b64_png}",
                            "filename": "cancel.png",
                        },
                    )
                    self.assertEqual(st_c, 200)
                    self.assertTrue(json.loads(body_c).get("cancelled"))

                # Negative control: non-image payload disguised as PNG base64 rejected with 400
                evil_b64 = base64.b64encode(b"<html>not a png</html>").decode("ascii")
                st_bad, body_bad = _req(
                    "/api/image/save_as",
                    {
                        "data_url": f"data:image/png;base64,{evil_b64}",
                        "filename": "bad.png",
                    },
                )
                self.assertEqual(st_bad, 400)
                self.assertFalse(json.loads(body_bad).get("success"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_keyless_horde_fallback_image_prompt_guard_and_friendly_errors(
        self,
    ) -> None:
        import io
        import json
        import urllib.error

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        # 1. AI Horde anonymous cluster fallback triggers when Pollinations returns HTTP 402 cooldown
        valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        called_urls = []

        def _fake_urlopen(
            req_or_url, timeout=30.0, allow_private=False, allow_redirects=True
        ):
            u = (
                req_or_url.full_url
                if hasattr(req_or_url, "full_url")
                else str(req_or_url)
            )
            called_urls.append(u)
            if "image.pollinations.ai" in u:
                raise urllib.error.HTTPError(
                    u,
                    402,
                    "Payment Required",
                    {"Retry-After": "43"},
                    io.BytesIO(b"rate limit"),
                )
            if "stablehorde.net/api/v2/generate/async" in u:
                return _FakeHTTPResp(json.dumps({"id": "job-12345678"}).encode("utf-8"))
            if "stablehorde.net/api/v2/generate/check/" in u:
                return _FakeHTTPResp(json.dumps({"done": True}).encode("utf-8"))
            if "stablehorde.net/api/v2/generate/status/" in u:
                return _FakeHTTPResp(
                    json.dumps(
                        {"generations": [{"img": "https://cdn.example.net/out.png"}]}
                    ).encode("utf-8")
                )
            return _FakeHTTPResp(valid_png, headers={"Content-Type": "image/png"})

        with (
            tempfile.TemporaryDirectory() as td,
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(cloud_ai, "get_provider_key", return_value=""),
            patch.object(cloud_ai.time, "sleep", return_value=None),
            patch.object(cloud_ai, "_guarded_urlopen", side_effect=_fake_urlopen),
        ):
            ok_h, data_uri, fpath, _ = cloud_ai.generate_image_cloud(
                "dog painting", model="pollinations-flux"
            )
            self.assertTrue(ok_h)
            self.assertTrue(data_uri.startswith("data:image/png;base64,"))
            self.assertTrue(
                any("stablehorde.net/api/v2/generate/async" in u for u in called_urls)
            )

        # 2. Image-model prompt guard rejects Q&A/code questions while keeping real image prompts
        self.assertFalse(
            bridge_server._looks_like_image_generation_request(
                "who is the president of us?"
            )
        )
        self.assertFalse(
            bridge_server._looks_like_image_generation_request(
                "can you write python code"
            )
        )
        self.assertTrue(
            bridge_server._looks_like_image_generation_request("/image dog painting")
        )
        self.assertTrue(
            bridge_server._looks_like_image_generation_request(
                "draw a golden retriever in a forest"
            )
        )

        # 3. _format_sdcpp_friendly_error strips CUDA/DLL/local paths and surfaces actionable RAM guidance
        raw_sd_log = (
            "ggml_cuda_init: found 1 CUDA devices\n"
            "load_backend: loaded CUDA backend from C:\\Users\\alice\\.pai\\bin\\ggml-cuda.dll\n"
            "[E] RAM graph capacity exceeded. Requested 21417680 bytes, 0 bytes available --- model_manager.cpp:1359\n"
        )
        friendly = local_sidecars._format_sdcpp_friendly_error(
            raw_sd_log, "flux-1-schnell-q4"
        )
        self.assertIn("Not enough free memory", friendly)
        self.assertNotIn("ggml_cuda_init", friendly)
        self.assertNotIn("alice", friendly)

    def test_storage_root_recovery_and_extra_roots_preserve_installed_models(
        self,
    ) -> None:
        import json

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td, "PAI_DISABLE_WINREG": "1"}),
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(bridge_server, "_is_ephemeral_temp_path", return_value=False),
        ):
            saved_dir = Path(td) / "SavedAI"
            gguf_dir = saved_dir / "pai_gguf"
            img_dir = saved_dir / "pai_image"
            gguf_dir.mkdir(parents=True)
            img_dir.mkdir(parents=True)
            (gguf_dir / "Ternary-Bonsai-2.5-27B-Q2_0.gguf").write_bytes(b"GGUF")
            (gguf_dir / "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf").write_bytes(b"GGUF")
            (img_dir / "sd_xl_turbo_1.0_fp16.safetensors").write_bytes(b"SAFETENSORS")
            (img_dir / "sd_turbo.safetensors").write_bytes(b"SAFETENSORS")

            # Seed desktop_config.json with a broken/deleted models_path + valid known_storage_roots
            cfg_p = bridge_server.get_pai_config_path()
            cfg_p.write_text(
                json.dumps(
                    {
                        "models_path": str(Path(td) / "DeletedDriveOrTemp"),
                        "known_storage_roots": [str(saved_dir)],
                    }
                ),
                encoding="utf-8",
            )

            # 1. Self-heals to saved_dir automatically
            self.assertEqual(
                Path(bridge_server.get_model_storage_path()).resolve(),
                saved_dir.resolve(),
            )

            # 2. Recommended catalog marks all installed GGUF + local image models as is_installed=True
            with (
                patch("urllib.request.build_opener", side_effect=OSError("offline")),
                patch.object(
                    local_sidecars,
                    "assess_model_hardware_fit",
                    return_value=SimpleNamespace(
                        to_dict=lambda: {"fit_mode": "OK", "advisory": "ok"}
                    ),
                ),
            ):
                recs = bridge_server.load_recommended_catalog()
            by_tag = {r["tag"].lower(): r for r in recs}
            for tag in (
                "ternary-bonsai-2.5-27b-q2_0",
                "ternary-bonsai-2.5-27b-ptq1_0",
                "sdxl-turbo",
                "sd-turbo",
            ):
                self.assertTrue(
                    by_tag[tag]["is_installed"], f"Expected {tag} to show installed"
                )

    def test_generate_image_cloud_reencodes_base64_and_rejects_injected_payloads(
        self,
    ) -> None:
        import base64
        import json

        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
            b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        png_1x1_b64 = base64.b64encode(png_1x1).decode("ascii")
        inert_b64_json = png_1x1_b64 + '" data-canary="1'
        jpeg_bytes = b"\xff\xd8\xff\xe0" + (b"\x00" * 16)
        jpeg_b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        webp_bytes = b"RIFF\x10\x00\x00\x00WEBP" + (b"\x00" * 8)
        webp_b64 = base64.b64encode(webp_bytes).decode("ascii")
        svg_b64 = base64.b64encode(b"<svg onload=alert(1)></svg>").decode("ascii")

        def _make_urlopen(url_substring: str, payload: dict):
            def _fake(
                req_or_url, timeout=30.0, allow_private=False, allow_redirects=True
            ):
                u = (
                    req_or_url.full_url
                    if hasattr(req_or_url, "full_url")
                    else str(req_or_url)
                )
                if url_substring in u:
                    return _FakeHTTPResp(json.dumps(payload).encode("utf-8"))
                raise OSError(f"Simulated failure for fallback endpoint {u}")

            return _fake

        # 1. OpenAI DALL-E: injected non-base64 attribute payload fails closed
        with (
            tempfile.TemporaryDirectory() as td,
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(
                cloud_ai, "load_cloud_config", return_value={"configured_models": []}
            ),
            patch.object(
                cloud_ai,
                "get_provider_key",
                side_effect=lambda p: "sk-test-key" if p == "openai" else None,
            ),
            patch.object(
                cloud_ai,
                "_validate_cloud_endpoint_url",
                side_effect=lambda u, allow_private=False: u,
            ),
            patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    "/images/generations", {"data": [{"b64_json": inert_b64_json}]}
                ),
            ),
        ):
            ok, uri_or_err, out_path, _ = cloud_ai.generate_image_cloud(
                "a cat", model="dall-e-3"
            )
            self.assertFalse(ok)
            self.assertIsNone(out_path)
            self.assertNotIn("data-canary", uri_or_err)
            self.assertNotIn('"', uri_or_err)

        # 2. OpenAI DALL-E: valid line-wrapped base64 is stripped, decoded, and canonically re-encoded
        wrapped_png_b64 = (
            png_1x1_b64[:16] + "\r\n" + png_1x1_b64[16:32] + "\n" + png_1x1_b64[32:]
        )
        with (
            tempfile.TemporaryDirectory() as td,
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(
                cloud_ai, "load_cloud_config", return_value={"configured_models": []}
            ),
            patch.object(
                cloud_ai,
                "get_provider_key",
                side_effect=lambda p: "sk-test-key" if p == "openai" else None,
            ),
            patch.object(
                cloud_ai,
                "_validate_cloud_endpoint_url",
                side_effect=lambda u, allow_private=False: u,
            ),
            patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    "/images/generations", {"data": [{"b64_json": wrapped_png_b64}]}
                ),
            ),
        ):
            ok, data_uri, out_path, _ = cloud_ai.generate_image_cloud(
                "a cat", model="dall-e-3"
            )
            self.assertTrue(ok)
            self.assertEqual(data_uri, f"data:image/png;base64,{png_1x1_b64}")
            self.assertEqual(Path(out_path).read_bytes(), png_1x1)

        # 3. Gemini Imagen: rejects injected base64 & non-image SVG, accepts valid JPEG
        with (
            tempfile.TemporaryDirectory() as td,
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(
                cloud_ai, "load_cloud_config", return_value={"configured_models": []}
            ),
            patch.object(
                cloud_ai,
                "get_provider_key",
                side_effect=lambda p: "gem-test-key" if p == "gemini" else None,
            ),
        ):
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    ":predict",
                    {"predictions": [{"bytesBase64Encoded": inert_b64_json}]},
                ),
            ):
                ok_bad, _, out_bad, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="imagen-3.0-generate-002"
                )
                self.assertFalse(ok_bad)
                self.assertIsNone(out_bad)
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    ":predict", {"predictions": [{"bytesBase64Encoded": svg_b64}]}
                ),
            ):
                ok_svg, _, out_svg, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="imagen-3.0-generate-002"
                )
                self.assertFalse(ok_svg)
                self.assertIsNone(out_svg)
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    ":predict", {"predictions": [{"bytesBase64Encoded": jpeg_b64}]}
                ),
            ):
                ok_jpg, uri_jpg, _, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="imagen-3.0-generate-002"
                )
                self.assertTrue(ok_jpg)
                self.assertEqual(uri_jpg, f"data:image/jpeg;base64,{jpeg_b64}")

        # 4. Cloudflare Workers AI: rejects injected base64, accepts valid WebP
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "abcdef12345678"}),
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(
                cloud_ai, "load_cloud_config", return_value={"configured_models": []}
            ),
            patch.object(
                cloud_ai,
                "get_provider_key",
                side_effect=lambda p: "cf-test-key" if p == "cloudflare" else None,
            ),
            patch.object(
                cloud_ai,
                "_validate_cloud_endpoint_url",
                side_effect=lambda u, allow_private=False: u,
            ),
        ):
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    "api.cloudflare.com", {"result": {"image": inert_b64_json}}
                ),
            ):
                ok_cf_bad, _, _, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="cloudflare-flux-schnell"
                )
                self.assertFalse(ok_cf_bad)
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    "api.cloudflare.com", {"result": {"image": webp_b64}}
                ),
            ):
                ok_cf_ok, uri_cf, _, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="cloudflare-flux-schnell"
                )
                self.assertTrue(ok_cf_ok)
                self.assertEqual(uri_cf, f"data:image/webp;base64,{webp_b64}")

        # 5. Local loopback diffusion fallback: rejects injected base64, accepts valid PNG
        with (
            tempfile.TemporaryDirectory() as td,
            patch("pathlib.Path.home", return_value=Path(td)),
            patch.object(cloud_ai, "is_internet_enabled", return_value=True),
            patch.object(
                cloud_ai, "load_cloud_config", return_value={"configured_models": []}
            ),
            patch.object(cloud_ai, "get_provider_key", return_value=None),
        ):
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    "/sdapi/v1/txt2img", {"images": [inert_b64_json]}
                ),
            ):
                ok_sd_bad, _, _, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="sd-local"
                )
                self.assertFalse(ok_sd_bad)
            with patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=_make_urlopen(
                    "/sdapi/v1/txt2img", {"images": [png_1x1_b64]}
                ),
            ):
                ok_sd_ok, uri_sd, _, _ = cloud_ai.generate_image_cloud(
                    "a cat", model="sd-local"
                )
                self.assertTrue(ok_sd_ok)
                self.assertEqual(uri_sd, f"data:image/png;base64,{png_1x1_b64}")

    def test_runtime_admission_fails_closed_on_probe_and_solver_exceptions(
        self,
    ) -> None:
        required_keys = (
            "allowed",
            "tier",
            "fit_mode",
            "recommended_gpu_layers",
            "recommended_ctx_size",
            "avail_ram_mb",
            "vram_mb",
            "reason",
        )
        plenty_snap = {
            "avail_ram_mb": 16384.0,
            "budget": SimpleNamespace(compute_tier="HIGH"),
        }

        # 1. Probe exception must fail closed, log a warning, and never invoke the coarse legacy fallback
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=plenty_snap,
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                side_effect=RuntimeError("probe boom"),
            ),
            patch.object(
                local_sidecars, "assess_model_hardware_fit"
            ) as mock_legacy_fit,
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=8192),
            self.assertLogs(local_sidecars._log, level="WARNING") as cm,
        ):
            adm = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertFalse(adm["allowed"])
            self.assertEqual(adm["fit_mode"], "LOW_HEADROOM_WARN")
            self.assertEqual(adm["tier"], "HIGH")
            for k in required_keys:
                self.assertIn(k, adm)
            self.assertIn("probe boom", adm["reason"])
            mock_legacy_fit.assert_not_called()
            self.assertTrue(any("probe boom" in msg for msg in cm.output))

        # 2. Solver exception must also fail closed, log a warning, and skip the coarse fallback
        valid_deep = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16384.0,
                "commit_total_mb": 4000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU",
                        "vram_free_mb": 8192.0,
                        "vram_total_mb": 8192.0,
                    }
                ]
            },
        }
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=plenty_snap,
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=valid_deep,
            ),
            patch.object(
                local_sidecars.model_resource_manager,
                "solve_optimal_runtime_profile",
                side_effect=ValueError("solver boom"),
            ),
            patch.object(
                local_sidecars, "assess_model_hardware_fit"
            ) as mock_legacy_fit,
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=8192),
            self.assertLogs(local_sidecars._log, level="WARNING") as cm,
        ):
            adm = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertFalse(adm["allowed"])
            self.assertEqual(adm["fit_mode"], "LOW_HEADROOM_WARN")
            for k in required_keys:
                self.assertIn(k, adm)
            self.assertIn("solver boom", adm["reason"])
            mock_legacy_fit.assert_not_called()
            self.assertTrue(any("solver boom" in msg for msg in cm.output))

        # 3. Explicit legacy opt-out (HUGUR_KV_PHYSICS_ADMISSION="0") preserves 0.0 MB RAM without falsy fallback
        zero_snap = {
            "avail_ram_mb": 0.0,
            "budget": SimpleNamespace(compute_tier="COMPRESSED"),
        }
        fake_fit = SimpleNamespace(
            fit_mode="CPU_RAM_ONLY",
            recommended_gpu_layers=0,
            avail_ram_mb=8192.0,
            vram_mb=0,
            advisory="fake",
        )
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "0"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=zero_snap,
            ),
            patch.object(
                local_sidecars, "assess_model_hardware_fit", return_value=fake_fit
            ),
        ):
            adm_legacy = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertFalse(adm_legacy["allowed"])
            self.assertEqual(adm_legacy["avail_ram_mb"], 0.0)

    def test_admission_preserves_kv_on_gpu_and_llama_server_passes_no_kv_offload(
        self,
    ) -> None:
        # 1. Primary path preserves kv_on_gpu=False from solve_optimal_runtime_profile
        cpu_only_deep = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 8000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {"gpus": []},
        }
        fake_sys_snap = {
            "avail_ram_mb": 16000.0,
            "budget": SimpleNamespace(compute_tier="HIGH"),
        }
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=fake_sys_snap,
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=cpu_only_deep,
            ),
        ):
            adm_cpu = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertTrue(adm_cpu["allowed"])
            self.assertIn("kv_on_gpu", adm_cpu)
            self.assertFalse(adm_cpu["kv_on_gpu"])

        # 2. Primary path preserves kv_on_gpu=True when GPU VRAM is ample
        gpu_deep = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 8000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 12GB",
                        "vram_free_mb": 10500.0,
                        "vram_total_mb": 12288.0,
                    }
                ]
            },
        }
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=fake_sys_snap,
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=gpu_deep,
            ),
        ):
            adm_gpu = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertTrue(adm_gpu["allowed"])
            self.assertTrue(adm_gpu["kv_on_gpu"])

        # 3. Fallback path sets kv_on_gpu accurately when KV physics admission is disabled
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "0"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=fake_sys_snap,
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=None),
        ):
            adm_fb_cpu = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertIn("kv_on_gpu", adm_fb_cpu)
            self.assertFalse(adm_fb_cpu["kv_on_gpu"])

        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "0"}),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=fake_sys_snap,
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=12288),
        ):
            adm_fb_gpu = local_sidecars.check_runtime_admission("qwen3-8b", 4.8)
            self.assertTrue(adm_fb_gpu["kv_on_gpu"])

        # 4. ensure_llama_server appends --no-kv-offload iff kv_on_gpu is False
        with tempfile.TemporaryDirectory() as td:
            gguf_file = Path(td) / "test-model.gguf"
            gguf_file.write_bytes(b"GGUF" + b"\x00" * 64)
            fake_bin = Path(td) / "llama-server"
            fake_bin.write_bytes(b"BIN")

            captured_cmds: list[list[str]] = []

            class _FakeProc:
                def poll(self):
                    return None

            def _fake_popen(cmd, **_kwargs):
                captured_cmds.append(list(cmd))
                return _FakeProc()

            base_adm = {
                "allowed": True,
                "fit_mode": "HYBRID_GPU_RAM_OFFLOAD",
                "recommended_gpu_layers": 12,
                "recommended_ctx_size": 4096,
                "kv_dtype": "q8_0",
                "n_threads": 4,
                "cache_ram_mb": 512,
                "fit_target_mb": 512,
                "reason": "ok",
            }

            sc_no_kv = local_sidecars.SidecarRuntimeManager()
            with (
                patch.object(
                    sc_no_kv, "is_llama_server_running", side_effect=[False, True]
                ),
                patch.object(sc_no_kv, "_start_idle_reaper"),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars,
                    "check_runtime_admission",
                    return_value={**base_adm, "kv_on_gpu": False},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                ),
            ):
                ok, _ = sc_no_kv.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                self.assertTrue(ok)
                self.assertIn("--no-kv-offload", captured_cmds[-1])

            sc_with_kv = local_sidecars.SidecarRuntimeManager()
            with (
                patch.object(
                    sc_with_kv, "is_llama_server_running", side_effect=[False, True]
                ),
                patch.object(sc_with_kv, "_start_idle_reaper"),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars,
                    "check_runtime_admission",
                    return_value={**base_adm, "kv_on_gpu": True},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                ),
            ):
                ok2, _ = sc_with_kv.ensure_llama_server(
                    model_path=gguf_file, timeout=5.0
                )
                self.assertTrue(ok2)
                self.assertNotIn("--no-kv-offload", captured_cmds[-1])

    def test_gguf_fail_closed_runtime_admission_and_unmocked_llama_server_rejection(
        self,
    ) -> None:
        import struct

        def _wstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return struct.pack("<Q", len(b)) + b

        ample_sys_snap = {
            "avail_ram_mb": 16384.0,
            "budget": SimpleNamespace(compute_tier="HIGH"),
        }
        ample_deep_snap = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16384.0,
                "commit_total_mb": 4000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 12GB",
                        "vram_free_mb": 10500.0,
                        "vram_total_mb": 12288.0,
                    }
                ]
            },
        }

        with tempfile.TemporaryDirectory() as td:
            kv_bomb = Path(td) / "kv_bomb.gguf"
            kv_bomb.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 0xFFFFFFFF))

            bad_magic = Path(td) / "bad_magic.gguf"
            bad_magic.write_bytes(b"NOPE" + b"\x00" * 64)

            nested_1200 = Path(td) / "nested_1200.gguf"
            nbuf = bytearray(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.nested")
                + struct.pack("<I", 9)
            )
            for _ in range(1199):
                nbuf += struct.pack("<IQ", 9, 1)
            nbuf += struct.pack("<IQ", 4, 1) + struct.pack("<I", 1)
            nested_1200.write_bytes(bytes(nbuf))

            fake_bin = Path(td) / "llama-server"
            fake_bin.write_bytes(b"BIN")

            for bad_gguf in (kv_bomb, bad_magic, nested_1200):
                for mode in ("1", "0"):
                    # 1. check_runtime_admission rejects invalid GGUF in both KV-physics and legacy modes
                    with (
                        patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": mode}),
                        patch.object(
                            local_sidecars.hardware_telemetry.HardwareTelemetry,
                            "get_system_snapshot",
                            return_value=ample_sys_snap,
                        ),
                        patch.object(
                            local_sidecars.hardware_deep_probe,
                            "get_deep_hardware_snapshot",
                            return_value=ample_deep_snap,
                        ),
                        patch.object(
                            local_sidecars, "_detect_nvidia_vram_mb", return_value=12288
                        ),
                    ):
                        adm = local_sidecars.check_runtime_admission(
                            "qwen3-8b", 4.8, gguf_path=bad_gguf
                        )
                        self.assertFalse(
                            adm["allowed"],
                            f"Expected rejection for {bad_gguf.name} in mode={mode}",
                        )
                        self.assertEqual(adm["fit_mode"], "INVALID_GGUF")
                        self.assertEqual(adm["recommended_gpu_layers"], 0)
                        self.assertIn("T52", adm["reason"])

                    # 2. Unmocked ensure_llama_server rejects invalid GGUF without calling subprocess.Popen
                    sc = local_sidecars.SidecarRuntimeManager()
                    with (
                        patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": mode}),
                        patch.object(sc, "is_llama_server_running", return_value=False),
                        patch.object(
                            local_sidecars,
                            "find_llama_server_binary",
                            return_value=fake_bin,
                        ),
                        patch.object(
                            local_sidecars.hardware_telemetry.HardwareTelemetry,
                            "get_system_snapshot",
                            return_value=ample_sys_snap,
                        ),
                        patch.object(
                            local_sidecars.hardware_deep_probe,
                            "get_deep_hardware_snapshot",
                            return_value=ample_deep_snap,
                        ),
                        patch.object(
                            local_sidecars, "_detect_nvidia_vram_mb", return_value=12288
                        ),
                        patch.object(local_sidecars.subprocess, "Popen") as mock_popen,
                    ):
                        ok, reason = sc.ensure_llama_server(
                            model_path=bad_gguf, timeout=5.0
                        )
                        self.assertFalse(
                            ok,
                            f"Expected launch rejection for {bad_gguf.name} in mode={mode}",
                        )
                        self.assertIn("T52", reason)
                        self.assertFalse(
                            any(
                                str(fake_bin) in str(c)
                                for c in mock_popen.call_args_list
                            ),
                            f"llama-server must not be spawned on invalid GGUF: {mock_popen.call_args_list}",
                        )

    def test_assess_model_hardware_fit_hoisted_vs_direct_parity_all_modes(self) -> None:
        cases = [
            # (expected_mode, model_name, size_gb, avail_ram_mb, vram_mb)
            ("GPU_FULL", "ternary-bonsai-2.5-27b-q2_0", 7.15, 16000.0, 12288),
            (
                "HYBRID_GPU_RAM_OFFLOAD",
                "ternary-bonsai-2.5-27b-q2_0",
                7.15,
                8000.0,
                6144,
            ),
            ("CPU_RAM_ONLY", "ternary-bonsai-2.5-27b-q2_0", 7.15, 12000.0, None),
            ("LOW_HEADROOM_WARN", "ternary-bonsai-2.5-27b-q2_0", 7.15, 900.0, 4096),
            ("LOW_HEADROOM_WARN", "ternary-bonsai-2.5-27b-q2_0", 7.15, 900.0, None),
        ]
        for expected_mode, model_name, size_gb, avail_ram_mb, vram_mb in cases:
            snap = {"avail_ram_mb": avail_ram_mb}
            with (
                patch.object(
                    local_sidecars.hardware_telemetry.HardwareTelemetry,
                    "get_system_snapshot",
                    return_value=snap,
                ) as snap_mock,
                patch.object(
                    local_sidecars, "_detect_nvidia_vram_mb", return_value=vram_mb
                ) as vram_mock,
            ):
                direct = local_sidecars.assess_model_hardware_fit(model_name, size_gb)
                self.assertEqual(snap_mock.call_count, 1)
                self.assertEqual(vram_mock.call_count, 1)

            with (
                patch.object(
                    local_sidecars.hardware_telemetry.HardwareTelemetry,
                    "get_system_snapshot",
                    side_effect=AssertionError("should not probe RAM"),
                ),
                patch.object(
                    local_sidecars,
                    "_detect_nvidia_vram_mb",
                    side_effect=AssertionError("should not probe VRAM"),
                ),
            ):
                hoisted = local_sidecars.assess_model_hardware_fit(
                    model_name,
                    size_gb,
                    avail_ram_mb=avail_ram_mb,
                    vram_mb=vram_mb,
                )

            self.assertEqual(direct.fit_mode, expected_mode)
            self.assertEqual(hoisted, direct)
            self.assertEqual(hoisted.to_dict(), direct.to_dict())

    def test_load_recommended_catalog_hoists_hardware_probe_once_or_zero(self) -> None:
        import json

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        ls_mod = bridge_server._local_sidecars_mod
        snap = {"avail_ram_mb": 12288.0}

        with tempfile.TemporaryDirectory() as td:
            # 1. With 6 matching sidecar models, probes execute exactly once
            cfg_many = Path(td) / "catalog_many.json"
            many_items = [
                {
                    "name": "Llama 3.2 3B",
                    "tag": "llama3.2:3b",
                    "runtime": "ollama",
                    "size_gb": 2.0,
                },
            ] + [
                {
                    "name": f"ternary-bonsai-2.5-27b-q2_0-{i}",
                    "tag": f"ternary-bonsai-2.5-27b-q2_0-{i}",
                    "runtime": "llama.cpp-ternary"
                    if i % 2 == 0
                    else "stable-diffusion.cpp",
                    "size_gb": 7.15 if i % 2 == 0 else 6.8,
                }
                for i in range(6)
            ]
            cfg_many.write_text(json.dumps(many_items), encoding="utf-8")

            with (
                patch.object(
                    bridge_server, "get_recommended_catalog_path", return_value=cfg_many
                ),
                patch.object(bridge_server, "DEFAULT_RECOMMENDED_MODELS", []),
                patch.object(
                    ls_mod.hardware_telemetry.HardwareTelemetry,
                    "get_system_snapshot",
                    return_value=snap,
                ) as snap_mock,
                patch.object(
                    ls_mod, "_detect_nvidia_vram_mb", return_value=6144
                ) as vram_mock,
            ):
                recs = bridge_server.load_recommended_catalog(installed_names=set())

            self.assertEqual(snap_mock.call_count, 1)
            self.assertEqual(vram_mock.call_count, 1)
            self.assertEqual(len(recs), 7)
            self.assertNotIn("vram_fit", recs[0])
            for rec in recs[1:]:
                self.assertIn("vram_fit", rec)
                self.assertEqual(rec["vram_fit"]["fit_mode"], "HYBRID_GPU_RAM_OFFLOAD")

            # 2. With zero matching sidecar models, probes execute zero times
            cfg_none = Path(td) / "catalog_none.json"
            none_items = [
                {
                    "name": "Llama 3.2 3B",
                    "tag": "llama3.2:3b",
                    "runtime": "ollama",
                    "size_gb": 2.0,
                },
                {
                    "name": "No Size Sidecar",
                    "tag": "nosize",
                    "runtime": "llama.cpp",
                    "size_gb": 0,
                },
            ]
            cfg_none.write_text(json.dumps(none_items), encoding="utf-8")

            with (
                patch.object(
                    bridge_server, "get_recommended_catalog_path", return_value=cfg_none
                ),
                patch.object(bridge_server, "DEFAULT_RECOMMENDED_MODELS", []),
                patch.object(
                    ls_mod.hardware_telemetry.HardwareTelemetry,
                    "get_system_snapshot",
                    return_value=snap,
                ) as snap_mock_zero,
                patch.object(
                    ls_mod, "_detect_nvidia_vram_mb", return_value=6144
                ) as vram_mock_zero,
            ):
                recs_none = bridge_server.load_recommended_catalog(
                    installed_names=set()
                )

            self.assertEqual(snap_mock_zero.call_count, 0)
            self.assertEqual(vram_mock_zero.call_count, 0)
            self.assertEqual(len(recs_none), 2)
            for rec in recs_none:
                self.assertNotIn("vram_fit", rec)

    def test_sidecar_status_summary_hoists_hardware_probe(self) -> None:
        mgr = local_sidecars.SidecarRuntimeManager()
        snap = {"avail_ram_mb": 16384.0}
        with (
            patch.object(local_sidecars, "find_llama_server_binary", return_value=None),
            patch.object(local_sidecars, "find_sd_cpp_binary", return_value=None),
            patch.object(mgr, "list_installed_gguf_models", return_value=[]),
            patch.object(mgr, "list_installed_local_image_models", return_value=[]),
            patch.object(mgr, "is_llama_server_running", return_value=False),
            patch.object(
                local_sidecars.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=snap,
            ) as snap_mock,
            patch.object(
                local_sidecars, "_detect_nvidia_vram_mb", return_value=8192
            ) as vram_mock,
        ):
            summary = mgr.sidecar_status_summary()

        self.assertEqual(snap_mock.call_count, 1)
        self.assertEqual(vram_mock.call_count, 1)
        self.assertIn("ternary_bonsai_2_5", summary["hardware_fit"])
        self.assertIn("flux_1_schnell_q4", summary["hardware_fit"])
        self.assertEqual(
            summary["hardware_fit"]["flux_1_schnell_q4"]["fit_mode"], "GPU_FULL"
        )

    def test_sidecar_status_summary_bound_and_returns_expected_keys(self) -> None:
        mgr = local_sidecars.SidecarRuntimeManager()
        self.assertTrue(hasattr(mgr, "sidecar_status_summary"))
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            with patch.object(mgr, "is_llama_server_running", return_value=False):
                summary = mgr.sidecar_status_summary()
            expected_keys = {
                "llama_cpp_available",
                "llama_cpp_running",
                "sd_cpp_available",
                "installed_gguf",
                "installed_local_image",
                "hardware_fit",
            }
            self.assertTrue(expected_keys.issubset(summary.keys()))
            self.assertIn("ternary_bonsai_2_5", summary["hardware_fit"])
            self.assertIn("flux_1_schnell_q4", summary["hardware_fit"])

    def test_ensure_llama_server_stops_process_on_readiness_timeout_and_clears_handle(
        self,
    ) -> None:
        from unittest.mock import MagicMock

        import memory_optimizer

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "Ternary-Bonsai-2.5-27B-Q2_0.gguf"
            gguf_file.write_bytes(b"GGUF_MOCK")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            mock_proc = MagicMock()
            mock_proc.poll.return_value = None

            # Simulate readiness timeout with a strictly advancing clock
            tick_val = [100.0]

            def _advancing_time() -> float:
                tick_val[0] += 10.0
                return tick_val[0]

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }
            with (
                patch.object(mgr, "is_llama_server_running", return_value=False),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars, "check_runtime_admission", return_value=fake_adm
                ),
                patch.object(
                    memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"actions": []},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", return_value=mock_proc
                ),
                patch.object(mgr, "_start_idle_reaper", return_value=None),
                patch.object(
                    mgr, "stop_llama_server", wraps=mgr.stop_llama_server
                ) as mock_stop,
                patch.object(local_sidecars.time, "time", side_effect=_advancing_time),
                patch.object(local_sidecars.time, "sleep", return_value=None),
            ):
                ok, msg = mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                self.assertFalse(ok)
                self.assertIn("Timed out", msg)
                mock_stop.assert_called_once()
                mock_proc.terminate.assert_called_once()
                self.assertIsNone(mgr._llama_proc)

            # Early exit during startup must also clear _llama_proc
            exited_proc = MagicMock()
            exited_proc.poll.return_value = 1
            exit_ticks = [100.0]

            def _exit_time() -> float:
                exit_ticks[0] += 1.0
                return exit_ticks[0]

            with (
                patch.object(mgr, "is_llama_server_running", return_value=False),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars, "check_runtime_admission", return_value=fake_adm
                ),
                patch.object(
                    memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"actions": []},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", return_value=exited_proc
                ),
                patch.object(mgr, "_start_idle_reaper", return_value=None),
                patch.object(local_sidecars.time, "time", side_effect=_exit_time),
                patch.object(local_sidecars.time, "sleep", return_value=None),
            ):
                ok_e, msg_e = mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                self.assertFalse(ok_e)
                self.assertIn("exited during startup", msg_e)
                self.assertIsNone(mgr._llama_proc)

            # Warm-up timeout stops the stale warming process before respawning
            stale_proc = MagicMock()
            stale_proc.poll.return_value = None
            mgr._llama_proc = stale_proc
            fresh_proc = MagicMock()
            fresh_proc.poll.return_value = None
            warmup_ticks = [100.0]

            def _warmup_time() -> float:
                warmup_ticks[0] += 10.0
                return warmup_ticks[0]

            with (
                patch.object(
                    mgr, "is_llama_server_running", side_effect=[False, False, True]
                ),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars, "check_runtime_admission", return_value=fake_adm
                ),
                patch.object(
                    memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"actions": []},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", return_value=fresh_proc
                ),
                patch.object(mgr, "_start_idle_reaper", return_value=None),
                patch.object(local_sidecars.time, "time", side_effect=_warmup_time),
                patch.object(local_sidecars.time, "sleep", return_value=None),
            ):
                # Warm-up loop times out -> stops stale_proc -> respawns fresh_proc
                # Use a clock that allows fresh_proc loop to check readiness once
                ok_w, msg_w = mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                stale_proc.terminate.assert_called_once()
                self.assertFalse(ok_w)
                self.assertIsNone(mgr._llama_proc)

    def test_query_llama_cpp_handles_empty_choices_streaming_and_non_streaming(
        self,
    ) -> None:
        import json

        mgr = local_sidecars.SidecarRuntimeManager()

        # 1. Non-streaming JSON response with empty choices
        class _JsonOpener:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload

            def open(self, req, timeout=45):
                return _FakeHTTPResp(
                    self._payload, headers={"Content-Type": "application/json"}
                )

        for bad_payload in (
            json.dumps({"choices": []}).encode("utf-8"),
            json.dumps({"choices": None}).encode("utf-8"),
            json.dumps({"choices": [None]}).encode("utf-8"),
        ):
            with (
                patch.object(
                    mgr, "_ensure_llama_server_for_model", return_value=(True, "")
                ),
                patch.object(
                    local_sidecars.urllib.request,
                    "build_opener",
                    return_value=_JsonOpener(bad_payload),
                ),
            ):
                ok, msg = mgr.query_llama_cpp("Hello")
                self.assertFalse(ok)
                self.assertIn("Empty response", msg)

        # 2. Streaming SSE response with empty choices and single JSON line with empty choices
        class _StreamResp:
            def __init__(self, raw: bytes) -> None:
                self._lines = raw.splitlines(keepends=True)
                self._idx = 0
                self.headers = {"Content-Type": "text/event-stream"}

            def readline(self) -> bytes:
                if self._idx >= len(self._lines):
                    return b""
                ln = self._lines[self._idx]
                self._idx += 1
                return ln

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

        class _StreamOpener:
            def __init__(self, raw: bytes) -> None:
                self._raw = raw

            def open(self, req, timeout=45):
                return _StreamResp(self._raw)

        sse_empty = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_StreamOpener(sse_empty),
            ),
        ):
            ok_se, msg_se = mgr.query_llama_cpp("Hello")
            self.assertFalse(ok_se)
            self.assertIn("Empty response", msg_se)

        sse_json_line_empty = b'{"choices":[]}\n'
        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_StreamOpener(sse_json_line_empty),
            ),
        ):
            ok_jl, msg_jl = mgr.query_llama_cpp("Hello")
            self.assertFalse(ok_jl)
            self.assertIn("Empty response", msg_jl)

        # 3. Buffered SSE response (no readline) with empty choices
        buffered_sse_empty = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "")
            ),
            patch.object(
                local_sidecars.urllib.request,
                "build_opener",
                return_value=_JsonOpener(buffered_sse_empty),
            ),
        ):
            ok_bs, msg_bs = mgr.query_llama_cpp("Hello")
            self.assertFalse(ok_bs)
            self.assertIn("Empty response", msg_bs)

    def test_verify_binary_runnable_fails_closed_and_cuda_to_vulkan_fallback_overwrites(
        self,
    ) -> None:
        import subprocess
        import zipfile as _zf

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            # 1. Negative control: corrupt/unlaunchable binary fails closed (returns False)
            corrupt_bin = Path(td) / "corrupt_llama.bin"
            corrupt_bin.write_bytes(b"\x00\xffNOT_AN_EXECUTABLE")
            self.assertFalse(sidecar_installer._verify_binary_runnable(corrupt_bin))

            with patch.object(
                sidecar_installer.subprocess,
                "run",
                side_effect=OSError("Exec format error"),
            ):
                self.assertFalse(sidecar_installer._verify_binary_runnable(corrupt_bin))
            with patch.object(
                sidecar_installer.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd=["x"], timeout=5),
            ):
                self.assertFalse(sidecar_installer._verify_binary_runnable(corrupt_bin))

            # 2. _safe_extract_zip(overwrite=True) replaces existing flattened .exe and .dll files
            extract_dir = Path(td) / "extract_overwrite"
            extract_dir.mkdir(parents=True)
            (extract_dir / "llama-server.exe").write_bytes(b"OLD_CUDA_EXE")
            (extract_dir / "ggml.dll").write_bytes(b"OLD_CUDA_DLL")
            vk_nested_zip = Path(td) / "vk_nested.zip"
            with _zf.ZipFile(vk_nested_zip, "w") as z:
                z.writestr("build/bin/llama-server.exe", b"NEW_VULKAN_EXE")
                z.writestr("build/bin/ggml.dll", b"NEW_VULKAN_DLL")
            sidecar_installer._safe_extract_zip(
                vk_nested_zip, extract_dir, overwrite=True
            )
            self.assertEqual(
                (extract_dir / "llama-server.exe").read_bytes(), b"NEW_VULKAN_EXE"
            )
            self.assertEqual((extract_dir / "ggml.dll").read_bytes(), b"NEW_VULKAN_DLL")

            # 3. End-to-end CUDA-to-Vulkan fallback in ensure_sidecar_binary() overwrites broken CUDA binary
            exe_name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
            cuda_zip_bytes_path = Path(td) / "cuda_src.zip"
            with _zf.ZipFile(cuda_zip_bytes_path, "w") as z:
                z.writestr(exe_name, b"BROKEN_CUDA_BIN")
                z.writestr("ggml-cuda.dll", b"BROKEN_CUDA_DLL")
                z.writestr("cublas64_12.dll", b"STALE_CUBLAS")
            vk_zip_bytes_path = Path(td) / "vk_src.zip"
            with _zf.ZipFile(vk_zip_bytes_path, "w") as z:
                z.writestr(exe_name, b"GOOD_VULKAN_BIN")
                z.writestr("ggml-vulkan.dll", b"GOOD_VULKAN_DLL")

            rel_data = {
                "tag_name": "b12780",
                "assets": [
                    {
                        "name": "llama-b12780-bin-win-cuda-12.4-x64.zip",
                        "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12780/cuda.zip",
                        "size": 1000,
                    },
                    {
                        "name": "llama-b12780-bin-win-vulkan-x64.zip",
                        "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12780/vulkan.zip",
                        "size": 1000,
                    },
                ],
            }
            cuda_asset = {
                "name": "llama-b12780-bin-win-cuda-12.4-x64.zip",
                "url": "https://github.com/ggml-org/llama.cpp/releases/download/b12780/cuda.zip",
                "size": 1000,
                "sha256": "",
            }

            def _fake_download(url, dest_file, **_kw):
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                src = cuda_zip_bytes_path if "cuda.zip" in url else vk_zip_bytes_path
                dest_file.write_bytes(src.read_bytes())
                return dest_file

            def _fake_verify(p: Path) -> bool:
                return p.is_file() and p.read_bytes() == b"GOOD_VULKAN_BIN"

            with (
                patch.object(
                    sidecar_installer.local_sidecars,
                    "detect_gpu_backend",
                    return_value={"backend": "cuda"},
                ),
                patch.object(
                    sidecar_installer,
                    "_find_latest_binary_release",
                    return_value=(rel_data, cuda_asset, None),
                ),
                patch.object(
                    sidecar_installer,
                    "_stream_download_resumable",
                    side_effect=_fake_download,
                ),
                patch.object(
                    sidecar_installer,
                    "_verify_binary_runnable",
                    side_effect=_fake_verify,
                ),
            ):
                ok_fb, msg_fb = sidecar_installer.ensure_sidecar_binary("llama.cpp")
                self.assertTrue(ok_fb, msg_fb)
                self.assertIn("VULKAN", msg_fb)
                dest_dir = Path(td) / "bin" / "llama.cpp"
                self.assertEqual((dest_dir / exe_name).read_bytes(), b"GOOD_VULKAN_BIN")
                self.assertFalse((dest_dir / "ggml-cuda.dll").exists())
                self.assertFalse((dest_dir / "cublas64_12.dll").exists())
                self.assertTrue((dest_dir / "ggml-vulkan.dll").is_file())

    def test_detect_nvidia_vram_prefers_nvml_zero_subprocess_and_caches_smi_monotonic(
        self,
    ) -> None:
        hdp = local_sidecars.hardware_deep_probe

        # 1. NVML-capable host: returns max NVIDIA int VRAM with 0 subprocess.run invocations
        nvml_payload = {
            "available": True,
            "source": "linux-nvml",
            "gpus": [
                {"index": 0, "vendor": "amd", "vram_total_mb": 65536.0},
                {"index": 1, "vendor": "nvidia", "vram_total_mb": 8192.2},
                {"index": 2, "vendor": "nvidia", "vram_total_mb": 16384.9},
                {"index": 3, "vendor": "nvidia", "vram_total_mb": float("nan")},
                {"index": 4, "vendor": "nvidia", "vram_total_mb": -512.0},
            ],
        }
        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(
                hdp, "_query_gpus_via_nvml", return_value=nvml_payload
            ) as mock_nvml,
            patch.object(hdp.subprocess, "run") as mock_subproc,
        ):
            vram = local_sidecars._detect_nvidia_vram_mb()
            self.assertEqual(vram, 16384)
            self.assertIsInstance(vram, int)
            mock_nvml.assert_called_once()
            mock_subproc.assert_not_called()

        # 2. Fallback when NVML unavailable: caches nvidia-smi via time.monotonic(), immune to time.time() jumps
        resolved_smi = Path("/usr/lib/nvidia/current/nvidia-smi")
        ok_proc = SimpleNamespace(
            returncode=0,
            stdout="0, NVIDIA RTX 4080, 16384, 1024, 15360\n",
            stderr="",
        )
        mono_clock = [100.0]
        wall_clock = [1_700_000_000.0]

        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpus_via_nvml", return_value=None),
            patch.object(hdp, "_SMI_CACHE", None),
            patch.object(hdp, "_SMI_CACHE_TS", 0.0),
            patch.object(hdp.time, "monotonic", side_effect=lambda: mono_clock[0]),
            patch.object(hdp.time, "time", side_effect=lambda: wall_clock[0]),
            patch.object(
                hdp,
                "_resolve_trusted_linux_path",
                side_effect=lambda p, **_kw: (
                    resolved_smi if str(p) == "/usr/bin/nvidia-smi" else None
                ),
            ),
            patch.object(hdp.subprocess, "run", return_value=ok_proc) as mock_run,
        ):
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 16384)
            self.assertEqual(mock_run.call_count, 1)

            # Wall-clock jumps backwards by 1 hour; monotonic advances only 0.5s (< 1.5s TTL) -> cache hit
            wall_clock[0] -= 3600.0
            mono_clock[0] += 0.5
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 16384)
            self.assertEqual(mock_run.call_count, 1)

            # Monotonic advances past _SMI_CACHE_TTL_SEC -> cache expires and refreshes
            mono_clock[0] += hdp._SMI_CACHE_TTL_SEC + 0.1
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 16384)
            self.assertEqual(mock_run.call_count, 2)

    def test_assess_install_and_run_readiness_probes_vram_once_with_payload_parity(
        self,
    ) -> None:
        fake_snap = {"avail_ram_mb": 16384.0}
        with tempfile.TemporaryDirectory() as td:
            for vram_val, expected_backend, expected_fit_mode in (
                (12288, "cuda", "GPU_FULL"),
                (None, "cpu", "CPU_RAM_ONLY"),
            ):
                with (
                    patch.object(local_sidecars.sys, "platform", "linux"),
                    patch.object(local_sidecars, "get_disk_free_gb", return_value=50.0),
                    patch.object(
                        local_sidecars,
                        "find_llama_server_binary",
                        return_value=Path("/tmp/llama-server"),
                    ),
                    patch.object(
                        local_sidecars.hardware_telemetry.HardwareTelemetry,
                        "get_system_snapshot",
                        return_value=fake_snap,
                    ),
                    patch.object(
                        local_sidecars, "_detect_nvidia_vram_mb", return_value=vram_val
                    ) as vram_mock,
                ):
                    readiness = local_sidecars.assess_install_and_run_readiness(
                        "ternary-bonsai-2.5-27b-q2_0",
                        target_path=td,
                    )
                    self.assertEqual(
                        vram_mock.call_count,
                        1,
                        f"assess_install_and_run_readiness must probe VRAM once, got {vram_mock.call_count}",
                    )
                self.assertEqual(readiness["model"], "ternary-bonsai-2.5-27b-q2_0")
                self.assertEqual(readiness["runtime"], "llama.cpp")
                self.assertEqual(readiness["gpu_backend"], expected_backend)
                self.assertEqual(readiness["vram_mb"], vram_val)
                self.assertEqual(readiness["fit_mode"], expected_fit_mode)
                self.assertTrue(readiness["disk_ok"])
                self.assertTrue(readiness["install_ready"])
                self.assertTrue(readiness["run_ready"])
                self.assertEqual(readiness["avail_ram_mb"], 16384.0)

    def test_get_memory_optimizer_status_parallel_probes_benchmark_and_failsafe(
        self,
    ) -> None:
        import time as _time

        import memory_optimizer

        mgr = local_sidecars.SidecarRuntimeManager()
        fake_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 8192.0,
            "memory_load_pct": 50.0,
            "page_avail_mb": 4096.0,
        }
        fake_apps = [{"name": "chrome", "ram_mb": 2048.0}]

        def _slow_vram() -> int:
            _time.sleep(0.20)
            return 8192

        def _slow_llama(timeout: float = 0.35) -> bool:
            _time.sleep(0.35)
            return True

        def _slow_ollama(timeout: float = 0.5) -> list[str]:
            _time.sleep(0.50)
            return ["qwen2.5-coder:7b"]

        def _slow_apps(limit: int = 5) -> list[dict]:
            _time.sleep(0.60)
            return fake_apps

        # 1. Modal open (include_top_apps=True): sequential sum = 1.65s; parallel must finish near 0.60s
        with (
            patch.object(memory_optimizer, "get_host_ram_stats", return_value=fake_ram),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_stats",
                return_value=None,
            ),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_mb",
                side_effect=_slow_vram,
            ),
            patch.object(mgr, "is_llama_server_running", side_effect=_slow_llama),
            patch.object(
                memory_optimizer, "list_loaded_ollama_models", side_effect=_slow_ollama
            ),
            patch.object(
                memory_optimizer,
                "get_top_external_memory_consumers",
                side_effect=_slow_apps,
            ) as apps_mock,
        ):
            t0 = _time.monotonic()
            st_full = memory_optimizer.get_memory_optimizer_status(
                sidecar_mgr=mgr, include_top_apps=True
            )
            elapsed_full = _time.monotonic() - t0

        self.assertLess(
            elapsed_full,
            1.15,
            f"Expected parallel execution near 0.60s (<1.15s vs 1.65s sequential sum), took {elapsed_full:.3f}s",
        )
        apps_mock.assert_called_once_with(limit=4)
        self.assertEqual(st_full["total_ram_mb"], 16384.0)
        self.assertEqual(st_full["avail_ram_mb"], 8192.0)
        self.assertEqual(st_full["vram_mb"], 8192)
        self.assertIs(st_full["llama_running"], True)
        self.assertEqual(st_full["ollama_loaded_models"], ["qwen2.5-coder:7b"])
        self.assertEqual(
            st_full["active_engines"],
            ["llama.cpp (Ternary Bonsai 2.5)", "Ollama (qwen2.5-coder:7b)"],
        )
        self.assertEqual(st_full["top_external_apps"], fake_apps)

        # 2. Pill poll (include_top_apps=False): sequential sum = 1.05s; parallel must finish near 0.50s
        with (
            patch.object(memory_optimizer, "get_host_ram_stats", return_value=fake_ram),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_stats",
                return_value=None,
            ),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_mb",
                side_effect=_slow_vram,
            ),
            patch.object(mgr, "is_llama_server_running", side_effect=_slow_llama),
            patch.object(
                memory_optimizer, "list_loaded_ollama_models", side_effect=_slow_ollama
            ),
            patch.object(
                memory_optimizer,
                "get_top_external_memory_consumers",
                side_effect=AssertionError("should not run"),
            ),
        ):
            t1 = _time.monotonic()
            st_poll = memory_optimizer.get_memory_optimizer_status(
                sidecar_mgr=mgr, include_top_apps=False
            )
            elapsed_poll = _time.monotonic() - t1

        self.assertLess(
            elapsed_poll,
            0.85,
            f"Expected parallel pill poll near 0.50s (<0.85s vs 1.05s sequential sum), took {elapsed_poll:.3f}s",
        )
        self.assertEqual(st_poll["top_external_apps"], [])
        self.assertEqual(st_poll["vram_mb"], 8192)
        self.assertIs(st_poll["llama_running"], True)

        # 3. Negative control: exceptions in every probe degrade cleanly to fail-safe defaults
        with (
            patch.object(memory_optimizer, "get_host_ram_stats", return_value=fake_ram),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_stats",
                return_value=None,
            ),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_mb",
                side_effect=RuntimeError("nvml err"),
            ),
            patch.object(
                mgr, "is_llama_server_running", side_effect=OSError("llama err")
            ),
            patch.object(
                memory_optimizer,
                "list_loaded_ollama_models",
                side_effect=RuntimeError("ollama err"),
            ),
            patch.object(
                memory_optimizer,
                "get_top_external_memory_consumers",
                side_effect=RuntimeError("ps err"),
            ),
        ):
            st_err = memory_optimizer.get_memory_optimizer_status(
                sidecar_mgr=mgr, include_top_apps=True
            )

        self.assertIsNone(st_err["vram_mb"])
        self.assertIs(st_err["llama_running"], False)
        self.assertEqual(st_err["ollama_loaded_models"], [])
        self.assertEqual(st_err["active_engines"], [])
        self.assertEqual(st_err["top_external_apps"], [])

    def test_get_llama_runtime_telemetry_parallel_and_bounded_timeout(self) -> None:
        import http.server
        import socketserver
        import threading
        import time as _time

        events_lock = threading.Lock()
        events: list[tuple[str, str, float]] = []
        delay_cfg = {"sec": 0.05}

        class _MockLlamaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                t_start = _time.monotonic()
                with events_lock:
                    events.append(("start", self.path, t_start))
                _time.sleep(delay_cfg["sec"])
                t_end = _time.monotonic()
                with events_lock:
                    events.append(("end", self.path, t_end))
                if self.path == "/health":
                    body = b'{"status":"ok"}'
                elif self.path == "/slots":
                    body = b'[{"id":0,"is_processing":false,"n_ctx":4096}]'
                elif self.path == "/metrics":
                    body = (
                        b"llamacpp:kv_cache_usage_ratio 0.42\n"
                        b"llamacpp:requests_processing 1\n"
                    )
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    return

        class _ThreadedSrv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        class _AliveProc:
            def poll(self):
                return None

        srv = _ThreadedSrv(("127.0.0.1", 0), _MockLlamaHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            # 1. Managed alive sidecar: /health, /slots, /metrics run in ONE parallel batch (< 140 ms)
            mgr = local_sidecars.SidecarRuntimeManager(
                llama_endpoint=f"http://127.0.0.1:{port}"
            )
            mgr._llama_proc = _AliveProc()
            events.clear()
            t0 = _time.monotonic()
            tel = mgr.get_llama_runtime_telemetry(timeout=0.5)
            elapsed = _time.monotonic() - t0

            self.assertTrue(tel["running"])
            self.assertEqual(len(tel["slots"]), 1)
            self.assertAlmostEqual(
                tel["metrics_excerpt"].get("llamacpp:kv_cache_usage_ratio"), 0.42
            )
            self.assertLess(
                elapsed,
                0.14,
                f"Managed parallel sidecar telemetry took {elapsed * 1000:.1f}ms (expected < 140ms)",
            )
            starts = {p: ts for kind, p, ts in events if kind == "start"}
            ends = {p: ts for kind, p, ts in events if kind == "end"}
            self.assertLess(
                starts["/slots"],
                ends["/metrics"],
                "/slots and /metrics must overlap in parallel",
            )
            self.assertLess(
                starts["/metrics"],
                ends["/slots"],
                "/slots and /metrics must overlap in parallel",
            )

            # 2. External sidecar (_llama_proc is None): loopback detection still works and /slots + /metrics run in parallel
            mgr_ext = local_sidecars.SidecarRuntimeManager(
                llama_endpoint=f"http://127.0.0.1:{port}"
            )
            events.clear()
            t0 = _time.monotonic()
            tel_ext = mgr_ext.get_llama_runtime_telemetry(timeout=0.5)
            elapsed_ext = _time.monotonic() - t0

            self.assertTrue(tel_ext["running"])
            self.assertEqual(len(tel_ext["slots"]), 1)
            self.assertLess(
                elapsed_ext,
                0.35,
                f"External sidecar telemetry took {elapsed_ext * 1000:.1f}ms",
            )
            ext_starts = {p: ts for kind, p, ts in events if kind == "start"}
            ext_ends = {p: ts for kind, p, ts in events if kind == "end"}
            self.assertLess(
                ext_starts["/slots"],
                ext_ends["/metrics"],
                "External sidecar /slots and /metrics must overlap in parallel",
            )
            self.assertLess(
                ext_starts["/metrics"],
                ext_ends["/slots"],
                "External sidecar /slots and /metrics must overlap in parallel",
            )

            # 3. Stalled sidecar: total elapsed time stays bounded by a single timeout window
            delay_cfg["sec"] = 1.2
            t0 = _time.monotonic()
            tel_stall = mgr.get_llama_runtime_telemetry(timeout=0.25)
            elapsed_stall = _time.monotonic() - t0
            self.assertFalse(tel_stall["running"])
            self.assertLess(
                elapsed_stall,
                0.55,
                f"Stalled sidecar blocked for {elapsed_stall * 1000:.1f}ms (exceeds single timeout budget)",
            )
        finally:
            srv.shutdown()
            srv.server_close()

    def test_get_llama_runtime_telemetry_rejects_non_loopback_endpoint(self) -> None:
        from unittest.mock import patch

        with self.assertRaises(ValueError):
            local_sidecars.SidecarRuntimeManager(
                llama_endpoint="http://169.254.169.254:8080"
            )

        mgr = local_sidecars.SidecarRuntimeManager()
        mgr.llama_endpoint = "http://169.254.169.254:8080"
        with patch.object(
            local_sidecars.http.client,
            "HTTPConnection",
            side_effect=AssertionError(
                "Non-loopback telemetry must fail closed before HTTPConnection"
            ),
        ):
            with self.assertRaises(ValueError):
                mgr.get_llama_runtime_telemetry(timeout=0.2)

    def test_concurrent_stop_during_ensure_readiness_poll_no_attribute_error_or_orphan(
        self,
    ) -> None:
        import threading
        from unittest.mock import MagicMock

        import memory_optimizer

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "model_a.gguf"
            gguf_file.write_bytes(b"GGUF_A")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            proc = MagicMock()
            proc.poll.return_value = None
            polling_entered = threading.Event()
            stop_finished = threading.Event()

            def _fake_sleep(_sec: float) -> None:
                polling_entered.set()
                stop_finished.wait(timeout=5.0)

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }
            errors: list[Exception] = []
            results: list[tuple[bool, str]] = []

            def _run_ensure() -> None:
                try:
                    results.append(
                        mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                    )
                except Exception as exc:
                    errors.append(exc)

            def _run_stop() -> None:
                try:
                    self.assertTrue(polling_entered.wait(timeout=5.0))
                    mgr.stop_llama_server()
                    # Second concurrent stop must also be a clean no-op
                    mgr.stop_llama_server()
                except Exception as exc:
                    errors.append(exc)
                finally:
                    stop_finished.set()

            with (
                patch.object(mgr, "is_llama_server_running", return_value=False),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars, "check_runtime_admission", return_value=fake_adm
                ),
                patch.object(
                    memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"actions": []},
                ),
                patch.object(local_sidecars.subprocess, "Popen", return_value=proc),
                patch.object(mgr, "_start_idle_reaper", return_value=None),
                patch.object(local_sidecars.time, "sleep", side_effect=_fake_sleep),
            ):
                t_ensure = threading.Thread(target=_run_ensure)
                t_stop = threading.Thread(target=_run_stop)
                t_ensure.start()
                t_stop.start()
                t_ensure.join(timeout=10.0)
                t_stop.join(timeout=10.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0][0])
            self.assertIn("stopped during startup", results[0][1].lower())
            proc.terminate.assert_called_once()
            self.assertIsNone(mgr._llama_proc)
            self.assertIsNone(mgr._loaded_model_path)
            self.assertEqual(mgr._starting_count, 0)

    def test_concurrent_ensure_llama_server_spawns_at_most_one_process(self) -> None:
        import threading
        from unittest.mock import MagicMock

        import memory_optimizer

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "model_a.gguf"
            gguf_file.write_bytes(b"GGUF_A")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            spawned: list[MagicMock] = []
            server_ready = threading.Event()
            worker_count = 6
            barrier = threading.Barrier(worker_count)

            def _fake_popen(cmd, **_kwargs):
                p = MagicMock()
                p.poll.return_value = None
                p.cmd = list(cmd)
                spawned.append(p)
                # Delay slightly inside Popen to maximize contention window
                threading.Timer(0.05, server_ready.set).start()
                return p

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }
            results: list[tuple[bool, str]] = []
            res_lock = threading.Lock()

            def _worker() -> None:
                barrier.wait(timeout=5.0)
                res = mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                with res_lock:
                    results.append(res)

            with (
                patch.object(
                    mgr,
                    "is_llama_server_running",
                    side_effect=lambda timeout=0.8: server_ready.is_set(),
                ),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars, "check_runtime_admission", return_value=fake_adm
                ),
                patch.object(
                    memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"actions": []},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                ),
                patch.object(mgr, "_start_idle_reaper", return_value=None),
                patch.object(local_sidecars.time, "sleep", return_value=None),
            ):
                threads = [
                    threading.Thread(target=_worker) for _ in range(worker_count)
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10.0)

            self.assertEqual(len(spawned), 1)
            self.assertEqual(len(results), worker_count)
            self.assertTrue(all(ok for ok, _ in results))
            self.assertIs(mgr._llama_proc, spawned[0])
            self.assertEqual(
                mgr._loaded_model_path, mgr._canonical_model_path(gguf_file)
            )
            self.assertEqual(mgr._starting_count, 0)

    def test_model_switch_restarts_server_same_model_reuses_and_all_queries_route(
        self,
    ) -> None:
        import json
        from unittest.mock import MagicMock

        import memory_optimizer

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_dir = local_sidecars.get_gguf_models_dir(Path(td))
            model_a = gguf_dir / "model_a.gguf"
            model_b = gguf_dir / "model_b.gguf"
            model_a.write_bytes(b"GGUF_A")
            model_b.write_bytes(b"GGUF_B")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager(storage_root=Path(td))
            launched_cmds: list[list[str]] = []
            procs: list[MagicMock] = []
            running_flag = [False]

            def _fake_popen(cmd, **_kwargs):
                p = MagicMock()
                alive = [True]
                p.poll.side_effect = lambda: None if alive[0] else 0

                def _term():
                    alive[0] = False
                    running_flag[0] = False

                p.terminate.side_effect = _term
                p.wait.return_value = 0
                launched_cmds.append(list(cmd))
                procs.append(p)
                running_flag[0] = True
                return p

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }

            class _RoutingOpener:
                def open(self, req, timeout=45):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    if url.endswith("/v1/embeddings"):
                        return _FakeHTTPResp(
                            json.dumps(
                                {
                                    "data": [{"index": 0, "embedding": [0.1, 0.2]}],
                                    "usage": {"prompt_tokens": 2, "total_tokens": 2},
                                }
                            ).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                        )
                    return _FakeHTTPResp(
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "message": {"content": "ok"},
                                        "finish_reason": "stop",
                                    }
                                ],
                                "usage": {
                                    "prompt_tokens": 2,
                                    "completion_tokens": 1,
                                    "total_tokens": 3,
                                },
                            }
                        ).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )

            with (
                patch.object(
                    mgr,
                    "is_llama_server_running",
                    side_effect=lambda timeout=0.8: running_flag[0],
                ),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars, "check_runtime_admission", return_value=fake_adm
                ),
                patch.object(
                    memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"actions": []},
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                ),
                patch.object(mgr, "_start_idle_reaper", return_value=None),
                patch.object(
                    local_sidecars.urllib.request,
                    "build_opener",
                    return_value=_RoutingOpener(),
                ),
            ):
                # 1. query_llama_cpp starts model_a
                ok1, out1 = mgr.query_llama_cpp("hi", model_name="model_a")
                self.assertTrue(ok1)
                self.assertEqual(out1, "ok")
                self.assertEqual(len(launched_cmds), 1)
                self.assertIn(str(model_a), launched_cmds[0])

                # 2. Repeated request for model_a (via non-canonical path too) reuses running server
                ok_reuse, _ = mgr.ensure_llama_server(
                    model_path=model_a.parent / "." / model_a.name, timeout=5.0
                )
                self.assertTrue(ok_reuse)
                self.assertEqual(len(launched_cmds), 1)
                procs[0].terminate.assert_not_called()

                # 3. query_llama_cpp_openai_chat switches to model_b -> stops model_a, starts model_b
                ok2, res2 = mgr.query_llama_cpp_openai_chat(
                    {"messages": [{"role": "user", "content": "hi"}]},
                    model_name="model_b",
                )
                self.assertTrue(ok2)
                self.assertEqual(res2["content"], "ok")
                procs[0].terminate.assert_called_once()
                self.assertEqual(len(launched_cmds), 2)
                self.assertIn(str(model_b), launched_cmds[1])

                # 4. query_llama_cpp_embeddings switches back to model_a -> stops model_b, starts model_a
                ok3, res3 = mgr.query_llama_cpp_embeddings(
                    model_name="model_a", inputs=["hello"]
                )
                self.assertTrue(ok3)
                self.assertEqual(res3["embeddings"], [[0.1, 0.2]])
                procs[1].terminate.assert_called_once()
                self.assertEqual(len(launched_cmds), 3)
                self.assertIn(str(model_a), launched_cmds[2])
                self.assertEqual(mgr._active_requests, 0)

    def test_idle_reaper_skips_active_or_starting_and_external_server_fails_closed(
        self,
    ) -> None:
        from unittest.mock import MagicMock

        with tempfile.TemporaryDirectory() as td:
            model_a = Path(td) / "model_a.gguf"
            model_a.write_bytes(b"GGUF_A")

            # 1. Idle reaper must not terminate while request is active or startup is in progress
            mgr = local_sidecars.SidecarRuntimeManager()
            proc = MagicMock()
            proc.poll.return_value = None
            mgr._llama_proc = proc
            mgr._loaded_model_path = mgr._canonical_model_path(model_a)
            mgr._last_llama_used_ts = local_sidecars.time.time() - 600.0

            with mgr._active_llama_request():
                # Simulate elapsed idle time during a long stream
                mgr._last_llama_used_ts = local_sidecars.time.time() - 600.0
                self.assertFalse(mgr._reap_idle_llama_once(idle_timeout_sec=300.0))
                proc.terminate.assert_not_called()

            mgr._last_llama_used_ts = local_sidecars.time.time() - 600.0
            mgr._starting_count = 1
            self.assertFalse(mgr._reap_idle_llama_once(idle_timeout_sec=300.0))
            proc.terminate.assert_not_called()

            # Once neither starting nor active, reaper stops the idle server
            mgr._starting_count = 0
            self.assertTrue(mgr._reap_idle_llama_once(idle_timeout_sec=300.0))
            proc.terminate.assert_called_once()
            self.assertIsNone(mgr._llama_proc)
            self.assertIsNone(mgr._loaded_model_path)

            # 2. Negative control: externally started llama-server with unknown model fails closed
            ext_mgr = local_sidecars.SidecarRuntimeManager()
            with patch.object(ext_mgr, "is_llama_server_running", return_value=True):
                ok_ext, msg_ext = ext_mgr.ensure_llama_server(
                    model_path=model_a, timeout=5.0
                )
            self.assertFalse(ok_ext)
            self.assertIn("unknown loaded model", msg_ext.lower())

    def test_list_installed_gguf_models_skips_fit_matrix_and_hardware_probe(
        self,
    ) -> None:
        import struct

        import model_hub

        def _make_gguf(name: str) -> bytes:
            def _wstr(s: str) -> bytes:
                b = s.encode("utf-8")
                return struct.pack("<Q", len(b)) + b

            kvs = [
                ("general.architecture", 8, _wstr("qwen2")),
                ("general.name", 8, _wstr(name)),
                ("qwen2.block_count", 4, struct.pack("<I", 32)),
                ("qwen2.context_length", 4, struct.pack("<I", 32768)),
                ("qwen2.attention.head_count", 4, struct.pack("<I", 32)),
                ("qwen2.attention.head_count_kv", 4, struct.pack("<I", 8)),
                ("qwen2.embedding_length", 4, struct.pack("<I", 4096)),
            ]
            buf = bytearray(b"GGUF")
            buf.extend(struct.pack("<IQQ", 3, 0, len(kvs)))
            for k, vt, vbytes in kvs:
                buf.extend(_wstr(k))
                buf.extend(struct.pack("<I", vt))
                buf.extend(vbytes)
            return bytes(buf)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            storage_root = Path(td) / "storage"
            ext_root = Path(td) / "external_ggufs"
            watch_root = Path(td) / "indexed_watch"
            storage_root.mkdir()
            ext_root.mkdir()
            watch_root.mkdir()

            (ext_root / "ext-model-Q4_K_M.gguf").write_bytes(_make_gguf("ExtModel"))
            (watch_root / "idx-model-Q4_K_M.gguf").write_bytes(_make_gguf("IdxModel"))

            indexer = model_hub.LocalGGUFIndexer()
            add_res = indexer.add_watch_folder(str(watch_root), scan_now=True)
            self.assertTrue(add_res["success"])

            mgr = local_sidecars.SidecarRuntimeManager(
                storage_root=storage_root,
                external_gguf_roots=[ext_root],
            )

            with (
                patch.object(
                    local_sidecars.model_resource_manager,
                    "build_model_fit_matrix",
                    side_effect=AssertionError("Must not call build_model_fit_matrix"),
                ),
                patch.object(
                    local_sidecars.hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=AssertionError(
                        "Must not call get_deep_hardware_snapshot"
                    ),
                ),
            ):
                models = mgr.list_installed_gguf_models()

            names = {m["name"].lower() for m in models}
            self.assertIn("ext-model-q4_k_m", names)
            self.assertIn("idx-model-q4_k_m", names)

    def test_multishard_gguf_discovery_mmproj_pairing_and_deduplication(self) -> None:
        import struct

        import model_hub

        def _make_gguf(name: str) -> bytes:
            def _wstr(s: str) -> bytes:
                b = s.encode("utf-8")
                return struct.pack("<Q", len(b)) + b

            kvs = [
                ("general.architecture", 8, _wstr("qwen2")),
                ("general.name", 8, _wstr(name)),
                ("qwen2.block_count", 4, struct.pack("<I", 64)),
                ("qwen2.context_length", 4, struct.pack("<I", 32768)),
                ("qwen2.attention.head_count", 4, struct.pack("<I", 40)),
                ("qwen2.attention.head_count_kv", 4, struct.pack("<I", 8)),
                ("qwen2.embedding_length", 4, struct.pack("<I", 5120)),
            ]
            buf = bytearray(b"GGUF")
            buf.extend(struct.pack("<IQQ", 3, 0, len(kvs)))
            for k, vt, vbytes in kvs:
                buf.extend(_wstr(k))
                buf.extend(struct.pack("<I", vt))
                buf.extend(vbytes)
            return bytes(buf)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            storage_root = Path(td) / "storage"
            storage_root.mkdir()
            managed_gguf = local_sidecars.get_gguf_models_dir(storage_root)

            shard1 = managed_gguf / "Qwen2.5-VL-32B-Q4_K_M-00001-of-00003.gguf"
            shard2 = managed_gguf / "Qwen2.5-VL-32B-Q4_K_M-00002-of-00003.gguf"
            shard3 = managed_gguf / "Qwen2.5-VL-32B-Q4_K_M-00003-of-00003.gguf"
            mmproj = managed_gguf / "mmproj-Qwen2.5-VL-32B-f16.gguf"
            catalog_file = managed_gguf / "Ternary-Bonsai-2.5-27B-Q2_0.gguf"

            raw_gguf = _make_gguf("Qwen2.5-VL-32B")
            for p in (shard1, shard2, shard3, mmproj):
                p.write_bytes(raw_gguf)
            catalog_file.write_bytes(_make_gguf("Ternary-Bonsai-2.5-27B"))

            four_gib = 4 * (1024**3)
            half_gib = 512 * (1024**2)
            fake_sizes = {
                shard1.name: four_gib,
                shard2.name: four_gib,
                shard3.name: four_gib,
                mmproj.name: half_gib,
            }
            orig_stat = Path.stat

            class _StatSizeProxy:
                def __init__(self, real_st: os.stat_result, size: int) -> None:
                    self._real = real_st
                    self.st_size = size

                def __getattr__(self, item: str):
                    return getattr(self._real, item)

            def _fake_stat(self_path: Path, *args: object, **kwargs: object):
                st = orig_stat(self_path, *args, **kwargs)
                override = fake_sizes.get(self_path.name)
                if override is None:
                    return st
                return _StatSizeProxy(st, override)

            with (
                patch.object(Path, "stat", _fake_stat),
                patch.object(
                    local_sidecars.model_resource_manager,
                    "build_model_fit_matrix",
                    side_effect=AssertionError("Must not call build_model_fit_matrix"),
                ),
                patch.object(
                    local_sidecars.hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=AssertionError(
                        "Must not call get_deep_hardware_snapshot"
                    ),
                ),
            ):
                mgr = local_sidecars.SidecarRuntimeManager(storage_root=storage_root)
                listed = mgr.list_installed_gguf_models()

            # Must emit exactly 2 entries: 1 grouped multi-shard model + 1 catalog model (no standalone mmproj or raw shards)
            self.assertEqual(len(listed), 2, listed)
            by_name = {m["name"]: m for m in listed}
            self.assertIn("Qwen2.5-VL-32B-Q4_K_M", by_name)
            self.assertIn("ternary-bonsai-2.5-27b-q2_0", by_name)

            vl_entry = by_name["Qwen2.5-VL-32B-Q4_K_M"]
            self.assertEqual(vl_entry["size_gb"], 12.0)
            self.assertEqual(vl_entry["size_bytes"], 3 * four_gib)
            self.assertEqual(vl_entry["shard_count"], 3)
            self.assertEqual(Path(vl_entry["path"]).resolve(), shard1.resolve())
            self.assertEqual(Path(vl_entry["mmproj_path"]).resolve(), mmproj.resolve())

            cat_entry = by_name["ternary-bonsai-2.5-27b-q2_0"]
            self.assertEqual(
                cat_entry["category"], "Coding & Agentic Reasoning (Ternary 27B)"
            )

            # Parity & deduplication with LocalGGUFIndexer and external_gguf_roots
            with patch.object(Path, "stat", _fake_stat):
                indexer = model_hub.LocalGGUFIndexer()
                add_res = indexer.add_watch_folder(str(managed_gguf), scan_now=True)
                self.assertTrue(add_res["success"])
                indexed_models = indexer.list_indexed_models(include_fit=False)
                idx_vl = next(
                    m for m in indexed_models if m["name"] == "Qwen2.5-VL-32B-Q4_K_M"
                )
                self.assertEqual(idx_vl["name"], vl_entry["name"])
                self.assertEqual(
                    Path(idx_vl["path"]).resolve(), Path(vl_entry["path"]).resolve()
                )
                self.assertEqual(idx_vl["shard_count"], vl_entry["shard_count"])
                self.assertEqual(idx_vl["size_bytes"], vl_entry["size_bytes"])
                self.assertEqual(
                    Path(idx_vl["mmproj_path"]).resolve(),
                    Path(vl_entry["mmproj_path"]).resolve(),
                )

                mgr_dup = local_sidecars.SidecarRuntimeManager(
                    storage_root=storage_root,
                    external_gguf_roots=[managed_gguf],
                )
                deduped = mgr_dup.list_installed_gguf_models()
                vl_matches = [
                    m for m in deduped if m["name"] == "Qwen2.5-VL-32B-Q4_K_M"
                ]
                self.assertEqual(len(vl_matches), 1)

    def test_ensure_llama_server_multishard_admission_sizing_and_negative_controls(
        self,
    ) -> None:
        import struct

        def _make_gguf(name: str) -> bytes:
            def _wstr(s: str) -> bytes:
                b = s.encode("utf-8")
                return struct.pack("<Q", len(b)) + b

            kvs = [
                ("general.architecture", 8, _wstr("qwen2")),
                ("general.name", 8, _wstr(name)),
                ("qwen2.block_count", 4, struct.pack("<I", 64)),
                ("qwen2.context_length", 4, struct.pack("<I", 32768)),
                ("qwen2.attention.head_count", 4, struct.pack("<I", 40)),
                ("qwen2.attention.head_count_kv", 4, struct.pack("<I", 8)),
                ("qwen2.embedding_length", 4, struct.pack("<I", 5120)),
            ]
            buf = bytearray(b"GGUF")
            buf.extend(struct.pack("<IQQ", 3, 0, len(kvs)))
            for k, vt, vbytes in kvs:
                buf.extend(_wstr(k))
                buf.extend(struct.pack("<I", vt))
                buf.extend(vbytes)
            return bytes(buf)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            ext_dir = Path(td) / "ext_bundle"
            ext_dir.mkdir()
            shard1 = ext_dir / "BigModel-Q4_K_M-00001-of-00003.gguf"
            shard2 = ext_dir / "BigModel-Q4_K_M-00002-of-00003.gguf"
            shard3 = ext_dir / "BigModel-Q4_K_M-00003-of-00003.gguf"
            mmproj = ext_dir / "mmproj-BigModel-f16.gguf"

            raw_gguf = _make_gguf("BigModel")
            for p in (shard1, shard2, shard3, mmproj):
                p.write_bytes(raw_gguf)

            fake_bin = Path(td) / "llama-server"
            fake_bin.write_bytes(b"ELF")

            four_gib = 4 * (1024**3)
            half_gib = 512 * (1024**2)
            fake_sizes = {
                shard1.name: four_gib,
                shard2.name: four_gib,
                shard3.name: four_gib,
                mmproj.name: half_gib,
            }
            orig_stat = Path.stat

            class _StatSizeProxy:
                def __init__(self, real_st: os.stat_result, size: int) -> None:
                    self._real = real_st
                    self.st_size = size

                def __getattr__(self, item: str):
                    return getattr(self._real, item)

            def _fake_stat(self_path: Path, *args: object, **kwargs: object):
                st = orig_stat(self_path, *args, **kwargs)
                override = fake_sizes.get(self_path.name)
                if override is None:
                    return st
                return _StatSizeProxy(st, override)

            class _FakeProc:
                def __init__(self) -> None:
                    self.terminated = False

                def poll(self):
                    return 0 if self.terminated else None

                def terminate(self) -> None:
                    self.terminated = True

                def wait(self, timeout: float = 3.0) -> int:
                    return 0

            admitted_sizes: list[float] = []
            launched_cmds: list[list[str]] = []

            def _fake_admission(model_name, size_gb=0.0, **_kwargs):
                admitted_sizes.append(float(size_gb))
                return {
                    "allowed": True,
                    "fit_mode": "GPU_FULL",
                    "recommended_ctx_size": 8192,
                    "recommended_gpu_layers": 64,
                    "kv_dtype": "q8_0",
                    "n_threads": 4,
                }

            def _fake_popen(cmd, **_kwargs):
                launched_cmds.append(list(cmd))
                return _FakeProc()

            sc = local_sidecars.SidecarRuntimeManager(
                storage_root=Path(td) / "empty_storage",
                external_gguf_roots=[ext_dir],
            )

            with (
                patch.object(Path, "stat", _fake_stat),
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars,
                    "check_runtime_admission",
                    side_effect=_fake_admission,
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                ),
                patch.object(sc, "_start_idle_reaper", return_value=None),
            ):
                # 1. With active mmproj: 12.0 + 0.5 = 12.5 GB, -m points only to shard 1
                health_seq = [False, True]
                with patch.object(
                    sc,
                    "is_llama_server_running",
                    side_effect=lambda timeout=0.8: (
                        health_seq.pop(0) if health_seq else True
                    ),
                ):
                    ok_mm, msg_mm = sc.ensure_llama_server(
                        model_path=shard1, mmproj_path=mmproj, timeout=5.0
                    )
                self.assertTrue(ok_mm, msg_mm)
                self.assertAlmostEqual(admitted_sizes[-1], 12.5, places=4)
                self.assertIn(str(shard1), launched_cmds[-1])
                self.assertNotIn(str(shard2), launched_cmds[-1])
                self.assertIn("--mmproj", launched_cmds[-1])
                self.assertIn(str(mmproj), launched_cmds[-1])

                # 2. Without active mmproj: 12.0 GB
                sc.stop_llama_server()
                health_seq2 = [False, True]
                with patch.object(
                    sc,
                    "is_llama_server_running",
                    side_effect=lambda timeout=0.8: (
                        health_seq2.pop(0) if health_seq2 else True
                    ),
                ):
                    ok_no_mm, msg_no_mm = sc.ensure_llama_server(
                        model_path=shard1, timeout=5.0
                    )
                self.assertTrue(ok_no_mm, msg_no_mm)
                self.assertAlmostEqual(admitted_sizes[-1], 12.0, places=4)
                self.assertNotIn("--mmproj", launched_cmds[-1])

                # 3. Negative control: symlinked sibling shard 2 rejected fail-closed
                sc.stop_llama_server()
                orig_sym = local_sidecars.ingest._is_symlink_or_reparse
                with (
                    patch.object(sc, "is_llama_server_running", return_value=False),
                    patch.object(
                        local_sidecars.ingest,
                        "_is_symlink_or_reparse",
                        side_effect=lambda p: (
                            os.path.normcase(str(p)) == os.path.normcase(str(shard2))
                            or orig_sym(p)
                        ),
                    ),
                ):
                    self.assertEqual(sc.list_installed_gguf_models(), [])
                    ok_sym_sib, msg_sym_sib = sc.ensure_llama_server(
                        model_path=shard1, timeout=5.0
                    )
                self.assertFalse(ok_sym_sib)
                self.assertIn("symlink", msg_sym_sib.lower())

                # 4. Negative control: symlinked mmproj not attached on discovery & rejected on load
                with (
                    patch.object(sc, "is_llama_server_running", return_value=False),
                    patch.object(
                        local_sidecars.ingest,
                        "_is_symlink_or_reparse",
                        side_effect=lambda p: (
                            os.path.normcase(str(p)) == os.path.normcase(str(mmproj))
                            or orig_sym(p)
                        ),
                    ),
                ):
                    listed_no_mm = sc.list_installed_gguf_models()
                    self.assertEqual(len(listed_no_mm), 1)
                    self.assertEqual(listed_no_mm[0]["mmproj_path"], "")
                    ok_sym_mm, msg_sym_mm = sc.ensure_llama_server(
                        model_path=shard1, mmproj_path=mmproj, timeout=5.0
                    )
                self.assertFalse(ok_sym_mm)
                self.assertIn("symlink", msg_sym_mm.lower())

                # 5. Negative control: missing sibling shard 2 skipped in discovery & rejected on load
                shard2.unlink()
                prev_popen_count = len(launched_cmds)
                with patch.object(sc, "is_llama_server_running", return_value=False):
                    self.assertEqual(sc.list_installed_gguf_models(), [])
                    ok_inc, msg_inc = sc.ensure_llama_server(
                        model_path=shard1, timeout=5.0
                    )
                self.assertFalse(ok_inc)
                self.assertIn("incomplete", msg_inc.lower())
                self.assertIn("2", msg_inc)
                self.assertEqual(len(launched_cmds), prev_popen_count)

    @staticmethod
    def _patch_prepare_memory_for_engine(stack, **patch_kwargs) -> None:
        import memory_optimizer

        stack.enter_context(
            patch.object(memory_optimizer, "prepare_memory_for_engine", **patch_kwargs)
        )
        try:
            from research import memory_optimizer as pkg_memory_optimizer
        except ModuleNotFoundError:
            pkg_memory_optimizer = None
        if (
            pkg_memory_optimizer is not None
            and pkg_memory_optimizer is not memory_optimizer
        ):
            stack.enter_context(
                patch.object(
                    pkg_memory_optimizer,
                    "prepare_memory_for_engine",
                    **patch_kwargs,
                )
            )

    def test_telemetry_and_active_request_do_not_block_during_eviction(self) -> None:
        import contextlib
        import threading
        from unittest.mock import MagicMock

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "model_a.gguf"
            gguf_file.write_bytes(b"GGUF_A")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            proc = MagicMock()
            proc.poll.return_value = None
            evict_entered = threading.Event()
            evict_release = threading.Event()
            server_ready = threading.Event()
            telemetry_done = threading.Event()
            active_req_done = threading.Event()
            telemetry_out: list[dict] = []
            ensure_results: list[tuple[bool, str]] = []
            errors: list[Exception] = []

            def _stalled_evict(*_args, **_kwargs):
                evict_entered.set()
                evict_release.wait(timeout=5.0)
                return {"actions": []}

            def _fake_popen(*_args, **_kwargs):
                server_ready.set()
                return proc

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }

            def _run_ensure() -> None:
                try:
                    ensure_results.append(
                        mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                    )
                except Exception as exc:
                    errors.append(exc)

            def _run_telemetry() -> None:
                try:
                    telemetry_out.append(mgr.get_llama_runtime_telemetry(timeout=0.2))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    telemetry_done.set()

            def _run_active_req() -> None:
                try:
                    with mgr._active_llama_request():
                        pass
                except Exception as exc:
                    errors.append(exc)
                finally:
                    active_req_done.set()

            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    patch.object(
                        mgr,
                        "is_llama_server_running",
                        side_effect=lambda timeout=0.8: server_ready.is_set(),
                    )
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "find_llama_server_binary",
                        return_value=fake_bin,
                    )
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "check_runtime_admission",
                        return_value=fake_adm,
                    )
                )
                self._patch_prepare_memory_for_engine(stack, side_effect=_stalled_evict)
                stack.enter_context(
                    patch.object(
                        local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                    )
                )
                stack.enter_context(
                    patch.object(mgr, "_start_idle_reaper", return_value=None)
                )

                t_ensure = threading.Thread(target=_run_ensure)
                t_telemetry = threading.Thread(target=_run_telemetry)
                t_active = threading.Thread(target=_run_active_req)
                t_ensure.start()
                try:
                    self.assertTrue(
                        evict_entered.wait(timeout=5.0),
                        "ensure_llama_server did not enter prepare_memory_for_engine",
                    )
                    t_telemetry.start()
                    t_active.start()
                    self.assertTrue(
                        telemetry_done.wait(timeout=2.0),
                        "get_llama_runtime_telemetry blocked on _llama_lock during eviction",
                    )
                    self.assertTrue(
                        active_req_done.wait(timeout=2.0),
                        "_active_llama_request blocked on _llama_lock during eviction",
                    )
                    self.assertFalse(evict_release.is_set())
                finally:
                    evict_release.set()
                    if t_telemetry.is_alive():
                        t_telemetry.join(timeout=5.0)
                    if t_active.is_alive():
                        t_active.join(timeout=5.0)
                    t_ensure.join(timeout=10.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(telemetry_out), 1)
            self.assertFalse(telemetry_out[0]["running"])
            self.assertEqual(len(ensure_results), 1)
            self.assertTrue(ensure_results[0][0])
            self.assertEqual(mgr._starting_count, 0)

    def test_stop_llama_server_during_eviction_returns_immediately_and_aborts_before_popen(
        self,
    ) -> None:
        import contextlib
        import threading
        from unittest.mock import MagicMock

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "model_a.gguf"
            gguf_file.write_bytes(b"GGUF_A")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            evict_entered = threading.Event()
            evict_release = threading.Event()
            stop_done = threading.Event()
            ensure_results: list[tuple[bool, str]] = []
            errors: list[Exception] = []

            def _stalled_evict(*_args, **_kwargs):
                evict_entered.set()
                evict_release.wait(timeout=5.0)
                return {"actions": []}

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }

            def _run_ensure() -> None:
                try:
                    ensure_results.append(
                        mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                    )
                except Exception as exc:
                    errors.append(exc)

            def _run_stop() -> None:
                try:
                    mgr.stop_llama_server()
                except Exception as exc:
                    errors.append(exc)
                finally:
                    stop_done.set()

            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    patch.object(mgr, "is_llama_server_running", return_value=False)
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "find_llama_server_binary",
                        return_value=fake_bin,
                    )
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "check_runtime_admission",
                        return_value=fake_adm,
                    )
                )
                self._patch_prepare_memory_for_engine(stack, side_effect=_stalled_evict)
                mock_popen = stack.enter_context(
                    patch.object(
                        local_sidecars.subprocess, "Popen", return_value=MagicMock()
                    )
                )
                stack.enter_context(
                    patch.object(mgr, "_start_idle_reaper", return_value=None)
                )

                t_ensure = threading.Thread(target=_run_ensure)
                t_stop = threading.Thread(target=_run_stop)
                t_ensure.start()
                try:
                    self.assertTrue(
                        evict_entered.wait(timeout=5.0),
                        "ensure_llama_server did not enter prepare_memory_for_engine",
                    )
                    t_stop.start()
                    self.assertTrue(
                        stop_done.wait(timeout=2.0),
                        "stop_llama_server blocked on _llama_lock during eviction",
                    )
                    self.assertFalse(evict_release.is_set())
                finally:
                    evict_release.set()
                    if t_stop.is_alive():
                        t_stop.join(timeout=5.0)
                    t_ensure.join(timeout=10.0)

            self.assertEqual(errors, [])
            mock_popen.assert_not_called()
            self.assertEqual(
                ensure_results,
                [(False, "llama-server was stopped during startup.")],
            )
            self.assertIsNone(mgr._llama_proc)
            self.assertIsNone(mgr._loaded_model_path)
            self.assertIsNone(mgr._loaded_model_name)
            self.assertEqual(mgr._starting_count, 0)

    def test_stop_llama_server_during_popen_terminates_spawned_process_without_orphan(
        self,
    ) -> None:
        import contextlib
        import threading
        from unittest.mock import MagicMock

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "model_a.gguf"
            gguf_file.write_bytes(b"GGUF_A")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            spawned_proc = MagicMock()
            spawned_proc.poll.return_value = None
            popen_entered = threading.Event()
            popen_release = threading.Event()
            stop_done = threading.Event()
            ensure_results: list[tuple[bool, str]] = []
            errors: list[Exception] = []

            def _stalled_popen(*_args, **_kwargs):
                popen_entered.set()
                popen_release.wait(timeout=5.0)
                return spawned_proc

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }

            def _run_ensure() -> None:
                try:
                    ensure_results.append(
                        mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                    )
                except Exception as exc:
                    errors.append(exc)

            def _run_stop() -> None:
                try:
                    mgr.stop_llama_server()
                except Exception as exc:
                    errors.append(exc)
                finally:
                    stop_done.set()

            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    patch.object(mgr, "is_llama_server_running", return_value=False)
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "find_llama_server_binary",
                        return_value=fake_bin,
                    )
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "check_runtime_admission",
                        return_value=fake_adm,
                    )
                )
                self._patch_prepare_memory_for_engine(
                    stack, return_value={"actions": []}
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars.subprocess, "Popen", side_effect=_stalled_popen
                    )
                )
                stack.enter_context(
                    patch.object(mgr, "_start_idle_reaper", return_value=None)
                )

                t_ensure = threading.Thread(target=_run_ensure)
                t_stop = threading.Thread(target=_run_stop)
                t_ensure.start()
                try:
                    self.assertTrue(popen_entered.wait(timeout=5.0))
                    t_stop.start()
                    self.assertTrue(
                        stop_done.wait(timeout=2.0),
                        "stop_llama_server blocked during subprocess.Popen",
                    )
                    self.assertFalse(popen_release.is_set())
                finally:
                    popen_release.set()
                    if t_stop.is_alive():
                        t_stop.join(timeout=5.0)
                    t_ensure.join(timeout=10.0)

            self.assertEqual(errors, [])
            self.assertEqual(
                ensure_results,
                [(False, "llama-server was stopped during startup.")],
            )
            spawned_proc.terminate.assert_called_once()
            self.assertIsNone(mgr._llama_proc)
            self.assertIsNone(mgr._loaded_model_path)
            self.assertIsNone(mgr._loaded_model_name)
            self.assertEqual(mgr._starting_count, 0)

    def test_concurrent_ensure_llama_server_runs_eviction_and_popen_once(self) -> None:
        import contextlib
        import threading
        from unittest.mock import MagicMock

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            gguf_file = Path(td) / "model_a.gguf"
            gguf_file.write_bytes(b"GGUF_A")
            fake_bin = Path(td) / (
                "llama-server.exe" if sys.platform == "win32" else "llama-server"
            )
            fake_bin.write_bytes(b"MZ")

            mgr = local_sidecars.SidecarRuntimeManager()
            worker_count = 4
            barrier = threading.Barrier(worker_count)
            evict_entered = threading.Event()
            evict_release = threading.Event()
            server_ready = threading.Event()
            evict_calls = 0
            spawned: list[MagicMock] = []
            results: list[tuple[bool, str]] = []
            count_lock = threading.Lock()

            def _counting_evict(*_args, **_kwargs):
                nonlocal evict_calls
                with count_lock:
                    evict_calls += 1
                evict_entered.set()
                evict_release.wait(timeout=5.0)
                return {"actions": []}

            def _fake_popen(*_args, **_kwargs):
                p = MagicMock()
                p.poll.return_value = None
                with count_lock:
                    spawned.append(p)
                server_ready.set()
                return p

            fake_adm = {
                "allowed": True,
                "recommended_ctx_size": 4096,
                "recommended_gpu_layers": 0,
                "fit_mode": "CPU_RAM_ONLY",
                "kv_dtype": "q8_0",
                "n_threads": 2,
            }

            def _worker() -> None:
                barrier.wait(timeout=5.0)
                res = mgr.ensure_llama_server(model_path=gguf_file, timeout=5.0)
                with count_lock:
                    results.append(res)

            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    patch.object(
                        mgr,
                        "is_llama_server_running",
                        side_effect=lambda timeout=0.8: server_ready.is_set(),
                    )
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "find_llama_server_binary",
                        return_value=fake_bin,
                    )
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars,
                        "check_runtime_admission",
                        return_value=fake_adm,
                    )
                )
                self._patch_prepare_memory_for_engine(
                    stack, side_effect=_counting_evict
                )
                stack.enter_context(
                    patch.object(
                        local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                    )
                )
                stack.enter_context(
                    patch.object(mgr, "_start_idle_reaper", return_value=None)
                )

                threads = [
                    threading.Thread(target=_worker) for _ in range(worker_count)
                ]
                for t in threads:
                    t.start()
                try:
                    self.assertTrue(evict_entered.wait(timeout=5.0))
                finally:
                    evict_release.set()
                    for t in threads:
                        t.join(timeout=10.0)

            self.assertEqual(evict_calls, 1)
            self.assertEqual(len(spawned), 1)
            self.assertEqual(len(results), worker_count)
            self.assertTrue(all(ok for ok, _ in results))
            self.assertIs(mgr._llama_proc, spawned[0])
            self.assertEqual(mgr._starting_count, 0)


if __name__ == "__main__":
    unittest.main()
