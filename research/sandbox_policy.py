"""
Sandbox isolation policy-as-code (review risk R5, ADR-003).

Tier 2 of the RSI spec needs a disposable, network-less environment for AI-generated code. On Windows the
default technology is **Windows Sandbox** (Pro/Enterprise; disposable, Hyper-V isolated). This module:

  make_wsb()          builds a .wsb configuration that satisfies the isolation checklist
  validate_wsb()      FAILS CLOSED on any .wsb that does not (unknown elements, networking on, writable
                      mappings beyond the single output folder, drive-root mappings, DOCTYPE tricks ...)
  read_sandbox_results()  treats the one writable channel (the output folder) as hostile input:
                      exactly one `results.json`, size-capped, schema-checked, no links / extra files

Prototype scope: the checks are real and unit-tested; launching Windows Sandbox and collecting results
needs a Windows host and is Phase 4 work (it must be smoke-tested on the target machine).
"""

from __future__ import annotations

import json
import math
import ntpath
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass

try:
    from research.safe_xml import UnsafeXMLError, safe_fromstring
except ImportError:
    from safe_xml import UnsafeXMLError, safe_fromstring  # type: ignore[no-redef]

MAX_WSB_BYTES = 64 * 1024
MAX_MEMORY_MB = 2048  # RSI spec Tier 2: at most 2 GB
MAX_RESULTS_BYTES = 256 * 1024

REQUIRED_SETTINGS = {  # element -> required value
    "Networking": "Disable",
    "VGpu": "Disable",
    "AudioInput": "Disable",
    "VideoInput": "Disable",
    "PrinterRedirection": "Disable",
    "ClipboardRedirection": "Disable",
    "ProtectedClient": "Enable",
}
ALLOWED_ELEMENTS = set(REQUIRED_SETTINGS) | {
    "Configuration",
    "MemoryInMB",
    "MappedFolders",
    "MappedFolder",
    "HostFolder",
    "SandboxFolder",
    "ReadOnly",
    "LogonCommand",
    "Command",
}


@dataclass
class SandboxSpec:
    input_dir: str  # host folder with the candidate code - mapped READ-ONLY
    output_dir: str  # host folder for results.json - the ONLY writable mapping
    command: str  # run at logon inside the sandbox
    memory_mb: int = 2048
    sandbox_input: str = r"C:\pai\input"
    sandbox_output: str = r"C:\pai\output"


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def make_wsb(spec: SandboxSpec) -> str:
    if (
        isinstance(spec.memory_mb, bool)
        or not isinstance(spec.memory_mb, int)
        or spec.memory_mb < 1
    ):
        raise ValueError("memory_mb must be a positive integer")
    if spec.memory_mb > MAX_MEMORY_MB:
        raise ValueError(f"memory_mb exceeds the {MAX_MEMORY_MB} MB ceiling")
    settings = "\n".join(f"  <{k}>{v}</{k}>" for k, v in REQUIRED_SETTINGS.items())
    return f"""<Configuration>
{settings}
  <MemoryInMB>{spec.memory_mb}</MemoryInMB>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>{_esc(spec.input_dir)}</HostFolder>
      <SandboxFolder>{_esc(spec.sandbox_input)}</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>{_esc(spec.output_dir)}</HostFolder>
      <SandboxFolder>{_esc(spec.sandbox_output)}</SandboxFolder>
      <ReadOnly>false</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <LogonCommand>
    <Command>{_esc(spec.command)}</Command>
  </LogonCommand>
</Configuration>
"""


_FORBIDDEN_ROOT_FOLDERS = frozenset(
    {
        "users",
        "windows",
        "program files",
        "program files (x86)",
    }
)


def _is_drive_or_profile_root(path: str) -> bool:
    raw = path.strip().replace("/", "\\")
    if not raw or raw.startswith("\\\\"):
        return True
    norm = ntpath.normpath(raw)
    drive, tail = ntpath.splitdrive(norm)
    if not tail.startswith("\\"):
        return True
    parts = [x.lower() for x in tail.split("\\") if x]
    if not parts:
        return True
    if len(parts) == 1 and parts[0] in _FORBIDDEN_ROOT_FOLDERS:
        return True
    if len(parts) == 2 and parts[0] == "users":
        return True
    return False


def validate_wsb(xml_text: str) -> list[str]:
    """Returns a list of violations; an empty list means the configuration meets the checklist."""
    v: list[str] = []
    try:
        root = safe_fromstring(xml_text, max_bytes=MAX_WSB_BYTES)
    except UnsafeXMLError as e:
        if e.reason == "size_limit":
            return ["configuration too large"]
        return ["DOCTYPE/ENTITY declarations are not allowed"]
    except ET.ParseError as e:
        return [f"not valid XML: {e}"]
    if root.tag != "Configuration":
        return ["root element must be <Configuration>"]

    for el in root.iter():
        if el.tag not in ALLOWED_ELEMENTS:
            v.append(f"unknown element <{el.tag}> (fail closed)")

    for name, required in REQUIRED_SETTINGS.items():
        found = root.findall(name)
        if len(found) != 1:
            v.append(
                f"<{name}> must appear exactly once (explicitly set to {required})"
            )
        elif (found[0].text or "").strip() != required:
            v.append(f"<{name}> must be {required}")

    mem = root.findall("MemoryInMB")
    mem_raw = (mem[0].text or "").strip() if len(mem) == 1 else ""
    if len(mem) != 1 or not (mem_raw.isascii() and mem_raw.isdigit()):
        v.append("<MemoryInMB> must be set once to a positive integer")
    else:
        mem_mb = int(mem_raw)
        if mem_mb < 1:
            v.append("<MemoryInMB> must be at least 1 MB")
        elif mem_mb > MAX_MEMORY_MB:
            v.append(f"<MemoryInMB> exceeds {MAX_MEMORY_MB}")

    folders = root.findall("MappedFolders/MappedFolder")
    if not folders:
        v.append("no mapped input folder: nothing to test")
    writable = 0
    sandbox_paths = set()
    for f in folders:
        host = (f.findtext("HostFolder") or "").strip()
        sbx = (f.findtext("SandboxFolder") or "").strip().lower()
        ro = (f.findtext("ReadOnly") or "").strip().lower()
        if not host or not sbx:
            v.append("MappedFolder needs HostFolder and SandboxFolder")
            continue
        if _is_drive_or_profile_root(host):
            v.append(f"mapping a drive root / profile root is forbidden: {host}")
        if ro not in ("true", "false"):
            v.append(f"ReadOnly must be explicit true/false for {host}")
        if ro != "true":
            writable += 1
        if sbx in sandbox_paths:
            v.append(f"duplicate SandboxFolder {sbx}")
        sandbox_paths.add(sbx)
    if writable > 1:
        v.append(
            f"{writable} writable mappings; exactly one (the output folder) is allowed"
        )
    if len(root.findall("LogonCommand/Command")) != 1:
        v.append("exactly one <LogonCommand><Command> is required")
    return v


_RESULT_SCHEMA: dict[str, type | tuple[type, ...]] = {
    "tests_passed": int,
    "tests_failed": int,
    "benchmark_ms": (int, float),
    "stdout_tail": str,
}


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON constant not allowed: {token}")


def read_sandbox_results(output_dir: str) -> dict:
    """The output folder is attacker-controlled: accept ONE small, schema-valid results.json and nothing else."""
    if os.path.islink(output_dir) or not os.path.isdir(output_dir):
        raise ValueError("output directory missing or is a link")
    entries = os.listdir(output_dir)
    if entries != ["results.json"]:
        raise ValueError(
            f"output folder must contain exactly results.json, found: {sorted(entries)[:5]}"
        )
    path = os.path.join(output_dir, "results.json")
    if os.path.islink(path) or not os.path.isfile(path):
        raise ValueError("results.json is not a regular file")
    if os.path.getsize(path) > MAX_RESULTS_BYTES:
        raise ValueError("results.json too large")
    with open(path, "rb") as f:
        try:
            # utf-8-sig: Windows PowerShell 5.1 `Set-Content -Encoding utf8` writes a BOM; tolerate it.
            data = json.loads(
                f.read().decode("utf-8-sig"),
                parse_constant=_reject_json_constant,
            )
        except (ValueError, UnicodeDecodeError):
            raise ValueError("results.json is not valid UTF-8 JSON") from None
    if not isinstance(data, dict) or set(data) != set(_RESULT_SCHEMA):
        raise ValueError("results.json keys do not match the schema")
    for k, t in _RESULT_SCHEMA.items():
        if isinstance(data[k], bool) or not isinstance(data[k], t):
            raise ValueError(f"results.json field {k} has the wrong type")
    if not math.isfinite(data["benchmark_ms"]):
        raise ValueError("results.json field benchmark_ms must be finite")
    if data["tests_passed"] < 0 or data["tests_failed"] < 0 or data["benchmark_ms"] < 0:
        raise ValueError("negative counters")
    data["stdout_tail"] = data["stdout_tail"][-4096:]
    return data
