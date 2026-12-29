#!/usr/bin/env python3
"""Static validation for Tauri desktop configuration and capabilities schema."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_TAURI_CONF = REPO_ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
DEFAULT_CAPABILITIES = (
    REPO_ROOT / "desktop" / "src-tauri" / "gen" / "schemas" / "capabilities.json"
)
DEFAULT_CARGO_TOML = REPO_ROOT / "desktop" / "src-tauri" / "Cargo.toml"


ALLOWED_LOOPBACK_WILDCARD_SOURCES = frozenset(
    {
        "http://127.0.0.1:*",
        "ws://127.0.0.1:*",
    }
)

# Documented exception: desktop/ui/index.html uses inline style= attributes and
# vendored renderers apply inline styles for offline UI rendering.
ALLOWED_UNSAFE_INLINE_DIRECTIVES = frozenset({"style-src"})


def parse_csp_directives(csp: str) -> tuple[dict[str, list[str]], list[str]]:
    """Parse a CSP header string into {directive_name: [source_tokens, ...]}."""
    directives: dict[str, list[str]] = {}
    parse_errors: list[str] = []
    for raw_part in csp.split(";"):
        part = raw_part.strip()
        if not part:
            continue
        tokens = part.split()
        name = tokens[0].lower()
        sources = tokens[1:]
        if name in directives:
            parse_errors.append(
                f"tauri.conf.json CSP defines duplicate directive '{name}'"
            )
            continue
        directives[name] = sources
    return directives, parse_errors


def _validate_csp_directives(csp: str) -> list[str]:
    """Enforce directive-level CSP rules for the Tauri desktop shell."""
    errors: list[str] = []
    directives, parse_errors = parse_csp_directives(csp)
    errors.extend(parse_errors)

    for required_dir in ("default-src", "script-src", "connect-src"):
        sources = directives.get(required_dir)
        if not sources or "'self'" not in sources:
            errors.append(
                f"tauri.conf.json CSP must restrict {required_dir} with 'self'"
            )

    for directive, sources in directives.items():
        lowered = [s.lower() for s in sources]

        if "'unsafe-eval'" in lowered:
            errors.append(
                f"tauri.conf.json CSP directive '{directive}' must not allow 'unsafe-eval'"
            )

        if (
            "'unsafe-inline'" in lowered
            and directive not in ALLOWED_UNSAFE_INLINE_DIRECTIVES
        ):
            errors.append(
                f"tauri.conf.json CSP directive '{directive}' must not allow 'unsafe-inline' "
                "(only 'style-src' is permitted as a documented offline UI exception)"
            )

        if directive == "script-src":
            wildcards = [s for s in sources if "*" in s]
            if wildcards:
                errors.append(
                    "tauri.conf.json CSP directive 'script-src' must not allow wildcard "
                    f"sources: {', '.join(wildcards)}"
                )
        elif directive in ("default-src", "connect-src"):
            disallowed_wildcards = [
                s
                for s in sources
                if "*" in s and s.lower() not in ALLOWED_LOOPBACK_WILDCARD_SOURCES
            ]
            if disallowed_wildcards:
                errors.append(
                    f"tauri.conf.json CSP directive '{directive}' must not allow wildcard "
                    f"sources: {', '.join(disallowed_wildcards)}"
                )

    return errors


def _parse_cargo_package_version(cargo_toml_path: Path) -> str | None:
    if not cargo_toml_path.is_file():
        return None
    in_package = False
    for raw_line in cargo_toml_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_package = line == "[package]"
            continue
        if in_package:
            match = re.match(r'^version\s*=\s*"([^"]+)"', line)
            if match:
                return match.group(1)
    return None


def validate_desktop_config(
    tauri_conf_path: Path = DEFAULT_TAURI_CONF,
    capabilities_path: Path = DEFAULT_CAPABILITIES,
    cargo_toml_path: Path = DEFAULT_CARGO_TOML,
) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for Tauri config and capabilities schema."""
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Validate tauri.conf.json
    if not tauri_conf_path.is_file():
        errors.append(f"Missing Tauri configuration file: {tauri_conf_path}")
        conf = None
    else:
        try:
            conf = json.loads(tauri_conf_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in {tauri_conf_path}: {exc}")
            conf = None

    if conf is not None:
        if not isinstance(conf, dict):
            errors.append("tauri.conf.json root must be a JSON object")
        else:
            for key in ("productName", "version", "identifier"):
                val = conf.get(key)
                if not isinstance(val, str) or not val.strip():
                    errors.append(
                        f"tauri.conf.json missing non-empty string field '{key}'"
                    )

            cargo_version = _parse_cargo_package_version(cargo_toml_path)
            conf_version = conf.get("version")
            if (
                cargo_version
                and isinstance(conf_version, str)
                and conf_version != cargo_version
            ):
                errors.append(
                    f"Version mismatch: tauri.conf.json has '{conf_version}' "
                    f"but Cargo.toml has '{cargo_version}'"
                )

            tauri_dir = tauri_conf_path.parent
            build_cfg = conf.get("build")
            frontend_dir: Path | None = None
            if not isinstance(build_cfg, dict):
                errors.append("tauri.conf.json missing 'build' object")
            else:
                frontend_dist = build_cfg.get("frontendDist")
                if not isinstance(frontend_dist, str) or not frontend_dist.strip():
                    errors.append(
                        "tauri.conf.json missing non-empty 'build.frontendDist'"
                    )
                else:
                    frontend_dir = (tauri_dir / frontend_dist).resolve()
                    if not frontend_dir.is_dir():
                        errors.append(
                            f"tauri.conf.json build.frontendDist does not exist: {frontend_dir}"
                        )

            configured_window_labels: set[str] = set()
            app_cfg = conf.get("app")
            if not isinstance(app_cfg, dict):
                errors.append("tauri.conf.json missing 'app' object")
            else:
                with_global_tauri = app_cfg.get("withGlobalTauri")
                if with_global_tauri is not None and not isinstance(
                    with_global_tauri, bool
                ):
                    errors.append(
                        "tauri.conf.json 'app.withGlobalTauri' must be a boolean"
                    )
                elif with_global_tauri is True:
                    # Explicit bundler-free static frontend policy: desktop/ui/ is served
                    # as plain static assets without a top-level frontend bundler, so
                    # window.__TAURI__ is intentionally enabled alongside strict script-src
                    # CSP and explicit least-privilege window capabilities.
                    before_build = (
                        build_cfg.get("beforeBuildCommand")
                        if isinstance(build_cfg, dict)
                        else None
                    )
                    if isinstance(before_build, str) and before_build.strip():
                        errors.append(
                            "tauri.conf.json enables app.withGlobalTauri=true while "
                            "build.beforeBuildCommand is set; use bundled @tauri-apps/api "
                            "imports when a frontend build step is enabled."
                        )

                windows = app_cfg.get("windows")
                if not isinstance(windows, list) or not windows:
                    errors.append(
                        "tauri.conf.json 'app.windows' must be a non-empty list"
                    )
                else:
                    labels: set[str] = set()
                    for idx, win in enumerate(windows):
                        if not isinstance(win, dict):
                            errors.append(
                                f"tauri.conf.json app.windows[{idx}] must be an object"
                            )
                            continue
                        label = win.get("label")
                        if not isinstance(label, str) or not label.strip():
                            errors.append(
                                f"tauri.conf.json app.windows[{idx}] missing 'label'"
                            )
                        elif label in labels:
                            errors.append(
                                f"Duplicate window label '{label}' in app.windows"
                            )
                        else:
                            labels.add(label)

                        url = win.get("url")
                        if (
                            isinstance(url, str)
                            and url.strip()
                            and "://" not in url
                            and frontend_dir
                        ):
                            local_target = frontend_dir / url
                            if not local_target.is_file():
                                errors.append(
                                    f"Window '{label}' references missing frontend file: {local_target}"
                                )

                    configured_window_labels = labels
                    for required_label in ("main", "splash"):
                        if required_label not in labels:
                            errors.append(
                                f"tauri.conf.json app.windows missing required window label '{required_label}'"
                            )

                security = app_cfg.get("security")
                if not isinstance(security, dict):
                    errors.append("tauri.conf.json missing 'app.security' object")
                else:
                    csp = security.get("csp")
                    if not isinstance(csp, str) or not csp.strip():
                        errors.append(
                            "tauri.conf.json missing non-empty 'app.security.csp'"
                        )
                    else:
                        errors.extend(_validate_csp_directives(csp))

            bundle = conf.get("bundle")
            if not isinstance(bundle, dict):
                errors.append("tauri.conf.json missing 'bundle' object")
            else:
                icons = bundle.get("icon")
                if not isinstance(icons, list) or not icons:
                    errors.append(
                        "tauri.conf.json 'bundle.icon' must be a non-empty list"
                    )
                else:
                    for icon_rel in icons:
                        if not isinstance(icon_rel, str) or not icon_rel.strip():
                            errors.append(
                                "tauri.conf.json 'bundle.icon' contains invalid entry"
                            )
                            continue
                        icon_path = tauri_dir / icon_rel
                        if not icon_path.is_file():
                            errors.append(
                                f"Missing bundle icon referenced in tauri.conf.json: {icon_path}"
                            )

    # 2. Validate gen/schemas/capabilities.json
    if not capabilities_path.is_file():
        errors.append(f"Missing capabilities schema file: {capabilities_path}")
    else:
        try:
            caps = json.loads(capabilities_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in {capabilities_path}: {exc}")
            caps = None

        if caps is not None:
            if not isinstance(caps, dict):
                errors.append("capabilities.json root must be a JSON object")
            elif not caps:
                errors.append(
                    "desktop/src-tauri/gen/schemas/capabilities.json must not be empty ({}); "
                    "define explicit Tauri 2.0 capability manifests for 'main' and 'splash'."
                )
            else:
                covered_windows: set[str] = set()
                for cap_name, cap_def in caps.items():
                    if not isinstance(cap_def, dict):
                        errors.append(
                            f"capabilities.json entry '{cap_name}' must be an object"
                        )
                        continue
                    missing_req = False
                    for req_key in ("identifier", "windows", "permissions"):
                        if req_key not in cap_def:
                            errors.append(
                                f"capabilities.json entry '{cap_name}' missing required key '{req_key}'"
                            )
                            missing_req = True
                    if missing_req:
                        continue

                    cap_windows = cap_def.get("windows")
                    if (
                        not isinstance(cap_windows, list)
                        or not cap_windows
                        or not all(
                            isinstance(w, str) and w.strip() for w in cap_windows
                        )
                    ):
                        errors.append(
                            f"capabilities.json entry '{cap_name}' must define a non-empty list of window labels"
                        )
                    else:
                        for w in cap_windows:
                            if "*" in w:
                                errors.append(
                                    f"capabilities.json entry '{cap_name}' must not use wildcard window pattern '{w}'"
                                )
                            else:
                                covered_windows.add(w)

                    cap_perms = cap_def.get("permissions")
                    if not isinstance(cap_perms, list) or not cap_perms:
                        errors.append(
                            f"capabilities.json entry '{cap_name}' must define a non-empty 'permissions' list"
                        )

                required_windows = {"main", "splash"} | configured_window_labels
                for req_win in sorted(required_windows):
                    if req_win not in covered_windows:
                        errors.append(
                            f"capabilities.json missing explicit capability coverage for window '{req_win}'"
                        )

    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Tauri desktop config and capabilities schema."
    )
    parser.add_argument("--tauri-conf", type=Path, default=DEFAULT_TAURI_CONF)
    parser.add_argument("--capabilities", type=Path, default=DEFAULT_CAPABILITIES)
    parser.add_argument("--cargo-toml", type=Path, default=DEFAULT_CARGO_TOML)
    args = parser.parse_args(argv)

    errors, warnings = validate_desktop_config(
        tauri_conf_path=args.tauri_conf,
        capabilities_path=args.capabilities,
        cargo_toml_path=args.cargo_toml,
    )

    for warn in warnings:
        print(f"::warning::{warn}")

    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        print(
            f"Desktop config validation FAILED with {len(errors)} error(s).",
            file=sys.stderr,
        )
        return 1

    print(f"Desktop config validation passed ({len(warnings)} warning(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
