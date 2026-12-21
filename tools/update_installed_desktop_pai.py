"""Update the Desktop-installed PAI Studio installation with latest code and UI."""

import json
import logging
import os
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop.asset_manifest import (  # noqa: E402
    DESKTOP_BACKEND_FILES,
    RESEARCH_DATA_FILES,
    RESEARCH_FLAT_ROOT_EXCLUDED_SHIMS,
    UI_FILES,
    UI_ROOT_PROTECTED_FILES,
)
from research.subprocess_win32 import no_window_kwargs  # noqa: E402

_log = logging.getLogger(__name__)

_FALLBACK_RESEARCH_DATA_FILES: tuple[str, ...] = RESEARCH_DATA_FILES


def _load_research_data_files(repo_root: Path) -> tuple[str, ...]:
    """Loads required research JSON filenames from packaging/release_artifacts.json with standalone fallback."""
    manifest_path = repo_root / "packaging" / "release_artifacts.json"
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_list = data.get("research_data_files")
                if not isinstance(raw_list, list) or not raw_list:
                    req = data.get("required_paths", {})
                    if isinstance(req, dict) and isinstance(
                        req.get("research_data"), list
                    ):
                        raw_list = [
                            str(p).split("/", 1)[1]
                            for p in req["research_data"]
                            if isinstance(p, str) and p.startswith("research/")
                        ]
                if isinstance(raw_list, list) and raw_list:
                    validated = []
                    for item in raw_list:
                        if (
                            isinstance(item, str)
                            and item.endswith(".json")
                            and "\\" not in item
                            and ":" not in item
                            and all(
                                part not in ("", ".", "..") for part in item.split("/")
                            )
                            and item not in validated
                        ):
                            validated.append(item)
                    if validated:
                        return tuple(validated)
        except Exception as exc:
            _log.warning(
                "Could not parse %s (%s); using built-in research data file list",
                manifest_path,
                exc,
            )
    return _FALLBACK_RESEARCH_DATA_FILES


def update_pai_installation():
    repo_root = Path(__file__).resolve().parent.parent
    local_app_raw = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app_raw:
        _log.error("LOCALAPPDATA is not set.")
        return False
    target_pai = Path(local_app_raw) / "Programs" / "HUGUR"
    if not target_pai.is_dir():
        target_pai = Path(local_app_raw) / "Programs" / "PAI"

    if not target_pai.is_dir():
        _log.error("Target directory not found: %s", target_pai)
        return False

    _log.info("Found installed HUGUR/PAI at: %s", target_pai)

    # 0. Terminate running desktop and bridge server processes so files can be replaced
    _log.info("Ensuring old HUGUR Studio and bridge server processes are stopped...")
    if sys.platform == "win32":
        try:
            import subprocess
            import time

            subprocess.run(
                ["taskkill", "/F", "/IM", "hugur-desktop.exe"],
                **no_window_kwargs(
                    {
                        "shell": False,
                        "capture_output": True,
                    }
                ),
            )
            subprocess.run(
                ["taskkill", "/F", "/IM", "pai-desktop.exe"],
                **no_window_kwargs(
                    {
                        "shell": False,
                        "capture_output": True,
                    }
                ),
            )
            out = subprocess.check_output(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*bridge_server.py*' } | ForEach-Object { $_.ProcessId }",
                ],
                **no_window_kwargs(
                    {
                        "shell": False,
                        "text": True,
                    }
                ),
            )
            pids = set()
            for line in out.splitlines():
                line = line.strip()
                if line.isdigit():
                    pid = int(line)
                    if pid > 0 and pid != os.getpid():
                        pids.add(pid)
            for pid in pids:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    **no_window_kwargs(
                        {
                            "shell": False,
                            "capture_output": True,
                        }
                    ),
                )
            time.sleep(0.4)
        except Exception as e:
            _log.warning("Could not stop running PAI processes: %s", e)

    # 1. Update native binary
    release_exe = (
        repo_root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe"
    )
    if not release_exe.is_file():
        release_exe = (
            repo_root
            / "desktop"
            / "src-tauri"
            / "target"
            / "release"
            / "pai-desktop.exe"
        )
    if release_exe.is_file():
        for exe_name in ("hugur-desktop.exe", "pai-desktop.exe"):
            dest_exe = target_pai / exe_name
            try:
                shutil.copy2(release_exe, dest_exe)
                _log.info(
                    "Updated native binary: %s (%d bytes)",
                    dest_exe,
                    release_exe.stat().st_size,
                )
            except Exception as e:
                _log.warning("Could not copy %s: %s", dest_exe, e)
            repo_desktop_exe = repo_root / "desktop" / exe_name
            try:
                shutil.copy2(release_exe, repo_desktop_exe)
                _log.info("Updated repo desktop binary: %s", repo_desktop_exe)
            except Exception as e:
                _log.warning("Could not copy %s: %s", repo_desktop_exe, e)

    # 2. Update UI files across canonical locations
    ui_src = repo_root / "desktop" / "ui"
    ui_destinations = [
        target_pai / "ui",  # flat ui/
        target_pai / "desktop" / "ui",  # canonical desktop/ui/
    ]
    if (target_pai / "index.html").is_file() or (target_pai / "app.js").is_file():
        ui_destinations.append(target_pai)

    for dest in ui_destinations:
        dest.mkdir(parents=True, exist_ok=True)
        for fname in UI_FILES:
            if fname in UI_ROOT_PROTECTED_FILES and dest == target_pai:
                # Preserve root release/launcher manifest.json (never overwrite with PWA web manifest)
                continue
            src_f = ui_src / fname
            if src_f.is_file():
                dest_f = dest / fname
                shutil.copy2(src_f, dest_f)
                _log.info("Synced UI %s -> %s", fname, dest_f)
        ui_assets = ui_src / "assets"
        if ui_assets.is_dir():
            shutil.copytree(ui_assets, dest / "assets", dirs_exist_ok=True)
            shutil.copytree(ui_assets, target_pai / "assets", dirs_exist_ok=True)
        ui_styles = ui_src / "styles"
        if ui_styles.is_dir():
            shutil.copytree(ui_styles, dest / "styles", dirs_exist_ok=True)
            shutil.copytree(ui_styles, target_pai / "styles", dirs_exist_ok=True)

    # 2.1 Sync VERSION file to install root if not already covered by ui_destinations
    v_src = ui_src / "VERSION"
    if v_src.is_file() and target_pai not in ui_destinations:
        shutil.copy2(v_src, target_pai / "VERSION")
        _log.info("Synced VERSION -> %s", target_pai / "VERSION")

    # 3. Update backend python files across canonical locations
    backend_files = []
    for fname in DESKTOP_BACKEND_FILES:
        backend_files.append((f"desktop/{fname}", target_pai / fname))
        backend_files.append((f"desktop/{fname}", target_pai / "desktop" / fname))
    backend_files.extend(
        [
            (
                "desktop/bin/pai_folder_picker.exe",
                target_pai / "bin" / "pai_folder_picker.exe",
            ),
            (
                "desktop/bin/pai_folder_picker.exe",
                target_pai / "desktop" / "bin" / "pai_folder_picker.exe",
            ),
        ]
    )

    # Also sync core research modules & data files (do not let research/ shims overwrite canonical root files)
    for py_file in (repo_root / "research").glob("*.py"):
        if py_file.name not in RESEARCH_FLAT_ROOT_EXCLUDED_SHIMS:
            backend_files.append(
                (f"research/{py_file.name}", target_pai / py_file.name)
            )
        backend_files.append(
            (f"research/{py_file.name}", target_pai / "research" / py_file.name)
        )
    for data_name in _load_research_data_files(repo_root):
        if (repo_root / "research" / data_name).is_file():
            backend_files.append(
                (f"research/{data_name}", target_pai / "research" / data_name)
            )
            backend_files.append((f"research/{data_name}", target_pai / data_name))

    if (repo_root / "packaging" / "release_artifacts.json").is_file():
        backend_files.append(
            (
                "packaging/release_artifacts.json",
                target_pai / "packaging" / "release_artifacts.json",
            )
        )

    for src_rel, dest_path in backend_files:
        src_path = repo_root / src_rel
        if src_path.is_file():
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(src_path, dest_path)
                _log.info("Updated python module: %s -> %s", src_rel, dest_path)
            except Exception as e:
                _log.warning("Could not copy %s: %s", dest_path, e)

    # 3b. Sync native core + CLI launchers (bin/hugur.exe, bin/pai.exe, bin/pai-core.exe) & User PATH
    bin_dir = target_pai / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for core_name in ("pai-core.exe", "hugur-core.exe"):
        core_src = repo_root / "core" / "target" / "release" / core_name
        if core_src.is_file():
            shutil.copy2(core_src, bin_dir / core_name)
            (target_pai / "core").mkdir(parents=True, exist_ok=True)
            shutil.copy2(core_src, target_pai / "core" / core_name)
            _log.info("Updated core binary: %s", bin_dir / core_name)

    try:
        sys.path.insert(0, str(repo_root))
        from packaging.build_launcher import build_launcher

        built_pai = build_launcher(bin_dir / "pai.exe")
        shutil.copy2(built_pai, bin_dir / "hugur.exe")
        stale_cmd = bin_dir / "hugur.cmd"
        if stale_cmd.is_file():
            stale_cmd.unlink()
        _log.info(
            "Built and installed CLI launchers: %s & %s",
            bin_dir / "hugur.exe",
            bin_dir / "pai.exe",
        )
    except Exception as e:
        _log.warning(
            "Could not build native CLI launcher (%s); installing hugur.cmd fallback", e
        )
        py_rel = (
            "..\\python\\python.exe"
            if (target_pai / "python" / "python.exe").is_file()
            else "python"
        )
        (bin_dir / "hugur.cmd").write_text(
            f'@echo off\r\nsetlocal\r\n"%~dp0{py_rel}" -B "%~dp0..\\research\\hugur.py" %*\r\n',
            encoding="utf-8",
        )

    # Restore/update root release manifest.json with current bin/pai-core.exe SHA-256
    pai_core_dest = bin_dir / "pai-core.exe"
    if pai_core_dest.is_file():
        import hashlib
        import json

        ver_str = "1.5.2-beta.2"
        if v_src.is_file():
            ver_str = v_src.read_text(encoding="utf-8").strip() or ver_str
        core_bytes = pai_core_dest.read_bytes()
        core_sha = hashlib.sha256(core_bytes).hexdigest().lower()
        root_manifest = {
            "format": 1,
            "product": "hugur",
            "version": ver_str,
            "tag": f"v{ver_str}",
            "files": {
                "bin/pai-core.exe": {
                    "size": len(core_bytes),
                    "sha256": core_sha,
                }
            },
        }
        (target_pai / "manifest.json").write_text(
            json.dumps(root_manifest, indent=2), encoding="utf-8"
        )
        _log.info(
            "Updated root launcher manifest.json (bin/pai-core.exe sha256=%s...)",
            core_sha[:12],
        )

    # Ensure bin_dir is registered in HKCU User PATH
    try:
        from desktop.bridge_server import ensure_win32_user_path_dir

        if ensure_win32_user_path_dir(str(bin_dir)):
            _log.info("Verified User PATH includes: %s", bin_dir)
    except Exception as e:
        _log.warning("Could not register PATH entry: %s", e)

    # 4. Refresh Desktop shortcut
    desktop = Path.home() / "Desktop"
    shortcut_path = desktop / "HUGUR Studio.lnk"
    _log.info("Verifying Desktop shortcut at: %s", shortcut_path)

    # Run shortcut creator
    sys.path.insert(0, str(repo_root / "tools"))
    try:
        import create_desktop_shortcut

        create_desktop_shortcut.create_shortcuts()
    except Exception as e:
        _log.warning("Could not refresh shortcut: %s", e)

    _log.info("Desktop HUGUR Studio software successfully updated!")
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    success = update_pai_installation()
    sys.exit(0 if success else 1)
