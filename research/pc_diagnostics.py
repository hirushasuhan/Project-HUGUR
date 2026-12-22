"""Cross-platform (Windows-first) PC Diagnostics & Live Workstation Telemetry.

Provides unified CLI + Desktop Bridge parity for live hardware, Wi-Fi (connected
interface + nearby visible networks), network adapters, disk volumes, battery/power,
running processes, system clock, and full workstation `/doctor` reports.

Security invariants:
- Zero shell=True execution: always invokes fixed argv arrays with CREATE_NO_WINDOW.
- Never runs `netsh ... key=clear` or extracts stored credentials/passwords.
- Untrusted device/SSID/process names are sanitized via defang helpers before Markdown output.
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

if __package__ == "research":
    from research import hardware_telemetry, ingest
    from research.subprocess_win32 import no_window_kwargs
else:
    import hardware_telemetry
    import ingest
    from subprocess_win32 import no_window_kwargs

_CODE_OR_EDIT_GUARD = (
    "write a python",
    "python script",
    "write code",
    "create a function",
    "in python",
    "in javascript",
    "html",
    "css",
    "react",
    "algorithm",
    "how to fix",
    "tutorial",
    "explain how",
)

# Strictly read-only diagnostic executables allowed for `/cmd` without full PC Control elevation
_SAFE_READONLY_CMDS = {
    "ipconfig": {"max_args": 2, "allowed_flags": {"/all", "/displaydns"}},
    "hostname": {"max_args": 0, "allowed_flags": set()},
    "whoami": {"max_args": 2, "allowed_flags": {"/user", "/groups", "/all"}},
    "ver": {"max_args": 0, "allowed_flags": set()},
    "systeminfo": {"max_args": 0, "allowed_flags": set()},
    "tasklist": {"max_args": 2, "allowed_flags": {"/v", "/svc"}},
    "arp": {"max_args": 1, "allowed_flags": {"-a"}},
    "route": {"max_args": 1, "allowed_flags": {"print"}},
    "getmac": {"max_args": 1, "allowed_flags": {"/v"}},
}


def _safe_str(val: Any) -> str:
    return ingest.defang_envelope_markers(str(val or "")).replace("`", "'").strip()


def _run_argv(argv: List[str], timeout: float = 8.0) -> Tuple[bool, str]:
    try:
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdin": subprocess.DEVNULL,
            "timeout": timeout,
        }
        proc = subprocess.run(argv, **no_window_kwargs(kwargs))
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        return proc.returncode == 0, out or err
    except Exception as exc:
        return False, str(exc)


def _signal_bar(pct_str: str) -> str:
    """Returns a color-coded signal quality indicator without hash-character ASCII art."""
    try:
        val = int(re.sub(r"[^0-9]", "", str(pct_str or "0")) or "0")
    except Exception:
        val = 0
    if val >= 70:
        return f"🟢 {val}% (Strong)"
    if val >= 40:
        return f"🟡 {val}% (Fair)"
    return f"🔴 {val}% (Weak)"


def get_connected_wifi_interfaces(timeout: float = 6.0) -> List[Dict[str, str]]:
    """Parses `netsh wlan show interfaces` cleanly on Windows."""
    if sys.platform != "win32":
        return []
    ok, out = _run_argv(["netsh", "wlan", "show", "interfaces"], timeout=timeout)
    if not ok or not out:
        return []

    interfaces: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    key_map = {
        "name": "name",
        "description": "description",
        "physical address": "mac",
        "state": "state",
        "ssid": "ssid",
        "ap bssid": "bssid",
        "bssid": "bssid",
        "band": "band",
        "channel": "channel",
        "radio type": "radio_type",
        "authentication": "authentication",
        "cipher": "cipher",
        "connection mode": "connection_mode",
        "receive rate (mbps)": "rx_mbps",
        "transmit rate (mbps)": "tx_mbps",
        "signal": "signal",
        "rssi": "rssi",
        "profile": "profile",
    }
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        k_raw, v_raw = line.split(":", 1)
        k_norm = k_raw.strip().lower()
        val = _safe_str(v_raw)
        if k_norm == "name":
            if cur:
                interfaces.append(cur)
            cur = {"name": val}
        elif k_norm in key_map and cur is not None:
            cur[key_map[k_norm]] = val
    if cur:
        interfaces.append(cur)
    return interfaces


def scan_nearby_wifi_networks(timeout: float = 8.0) -> List[Dict[str, Any]]:
    """Scans nearby visible Wi-Fi networks via `netsh wlan show networks mode=bssid`."""
    if sys.platform != "win32":
        return []
    ok, out = _run_argv(
        ["netsh", "wlan", "show", "networks", "mode=bssid"], timeout=timeout
    )
    if not ok or not out:
        return []

    networks: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        if re.match(r"^SSID\s+\d+\s*:", line, re.IGNORECASE):
            if current:
                networks.append(current)
            ssid = _safe_str(line.split(":", 1)[1]) or "(Hidden Network)"
            current = {
                "ssid": ssid,
                "signals": [],
                "bssids": [],
                "auth": "Open",
                "encryption": "None",
                "band": "Unknown",
                "channel": "-",
                "radio_type": "-",
            }
        elif current is not None:
            k_raw, v_raw = line.split(":", 1)
            k_low = k_raw.strip().lower()
            val = _safe_str(v_raw)
            if k_low == "authentication":
                current["auth"] = val
            elif k_low == "encryption":
                current["encryption"] = val
            elif k_low.startswith("bssid"):
                current["bssids"].append(val)
            elif k_low == "signal":
                current["signals"].append(val)
            elif k_low == "band":
                current["band"] = val
            elif k_low == "channel":
                current["channel"] = val
            elif k_low == "radio type":
                current["radio_type"] = val

    if current:
        networks.append(current)

    for net in networks:
        sigs = net.get("signals") or []
        best = 0
        best_str = "N/A"
        for s in sigs:
            m = re.search(r"(\d+)", str(s))
            num = int(m.group(1)) if m else 0
            if num >= best:
                best = num
                best_str = s
        net["max_signal_pct"] = best
        net["signal_display"] = best_str

    networks.sort(
        key=lambda n: (-int(n.get("max_signal_pct", 0)), str(n.get("ssid", "")).lower())
    )
    return networks


def _get_wifi_ip_details(iface_name: str = "Wi-Fi") -> Dict[str, str]:
    """Extracts IPv4 / Subnet / Default Gateway / DNS for active Wi-Fi interface."""
    if sys.platform != "win32":
        return {}
    ok, out = _run_argv(
        ["netsh", "interface", "ip", "show", "config", f"name={iface_name}"],
        timeout=5.0,
    )
    if not ok or not out:
        return {}
    info: Dict[str, str] = {}
    for line in out.splitlines():
        s = line.strip()
        low = s.lower()
        if "ip address" in low and ":" in s:
            info["ipv4"] = _safe_str(s.split(":", 1)[1])
        elif "default gateway" in low and ":" in s:
            info["gateway"] = _safe_str(s.split(":", 1)[1])
        elif ("dns servers" in low or "statically configured dns" in low) and ":" in s:
            info["dns"] = _safe_str(s.split(":", 1)[1])
        elif "dhcp enabled" in low and ":" in s:
            info["dhcp"] = _safe_str(s.split(":", 1)[1])
    return info


def get_wifi_full_report() -> Dict[str, Any]:
    """Returns full Markdown + structured telemetry for Connected Wi-Fi and Nearby Networks."""
    if sys.platform != "win32":
        return {
            "success": True,
            "kind": "wifi",
            "title": "Wi-Fi Network Report",
            "markdown": "### Wi-Fi Network Report\n\nLive `netsh wlan` diagnostics are supported natively on Windows hosts.",
            "interfaces": [],
            "networks": [],
        }

    ifaces = get_connected_wifi_interfaces()
    nearby = scan_nearby_wifi_networks()

    connected_ssids = {
        str(i.get("ssid") or "").strip().lower()
        for i in ifaces
        if str(i.get("state") or "").strip().lower() == "connected" and i.get("ssid")
    }
    connected_bssids = {
        str(i.get("bssid") or "").strip().lower()
        for i in ifaces
        if str(i.get("state") or "").strip().lower() == "connected" and i.get("bssid")
    }

    md: List[str] = ["### Wi-Fi Connection & Nearby Networks Report\n"]

    md.append("#### 1. Currently Connected Wi-Fi")
    if not ifaces:
        md.append("- No Wi-Fi adapter detected on this system.")
    else:
        for iface in ifaces:
            state = str(iface.get("state") or "unknown").lower()
            if_name = iface.get("name", "Wi-Fi")
            desc = iface.get("description", "Wireless Adapter")
            if state == "connected":
                ip_info = _get_wifi_ip_details(if_name)
                iface_sig = iface.get("signal", "N/A")
                rssi = iface.get("rssi", "")
                rssi_txt = f" ({rssi} dBm)" if rssi else ""
                md.append(f"- **Adapter**: `{if_name}` — {desc}")
                md.append(
                    f"- **Connected SSID**: **{iface.get('ssid', 'Unknown')}** (`connected`)"
                )
                md.append(f"- **Signal Quality**: {_signal_bar(iface_sig)}{rssi_txt}")
                md.append(
                    f"- **Band / Channel / Radio**: {iface.get('band', '-')} · Channel `{iface.get('channel', '-')}` · {iface.get('radio_type', '-')}"
                )
                md.append(
                    f"- **Link Speed**: Rx `{iface.get('rx_mbps', '-')} Mbps` / Tx `{iface.get('tx_mbps', '-')} Mbps`"
                )
                md.append(
                    f"- **Security**: {iface.get('authentication', '-')} ({iface.get('cipher', '-')}) · BSSID `{iface.get('bssid', '-')}`"
                )
                if ip_info.get("ipv4") or ip_info.get("gateway"):
                    md.append(
                        f"- **IPv4 / Gateway**: `{ip_info.get('ipv4', '-')}` · Gateway `{ip_info.get('gateway', '-')}`"
                    )
            else:
                md.append(
                    f"- **Adapter**: `{if_name}` ({desc}) — Status: `{state}` (not connected)"
                )

    md.append("\n#### 2. Nearby Visible Wi-Fi Networks")
    if not nearby:
        md.append(
            "- No nearby Wi-Fi networks were returned by Windows WLAN AutoConfig (Wi-Fi adapter may be off or Windows Location permission for WLAN scan is disabled)."
        )
    else:
        md.append(f"Found **{len(nearby)}** visible Wi-Fi network(s):\n")
        md.append("| Status | SSID | Signal | Band / Ch | Radio | Security | APs |")
        md.append("|---|---|---|---|---|---|---|")
        for net in nearby:
            ssid = net.get("ssid", "(Hidden)")
            bssids_low = {b.lower() for b in (net.get("bssids") or [])}
            is_conn = (ssid.lower() in connected_ssids) or bool(
                bssids_low & connected_bssids
            )
            status_lbl = "**Connected**" if is_conn else "Available"
            sig_label = _signal_bar(net.get("signal_display", "N/A"))
            band_ch = f"{net.get('band', '-')} / Ch {net.get('channel', '-')}"
            sec = f"{net.get('auth', '-')} ({net.get('encryption', '-')})"
            ap_cnt = max(1, len(net.get("bssids") or []))
            md.append(
                f"| {status_lbl} | `{ssid}` | {sig_label} | {band_ch} | {net.get('radio_type', '-')} | {sec} | {ap_cnt} |"
            )

    return {
        "success": True,
        "kind": "wifi",
        "title": "Wi-Fi Network Report",
        "markdown": "\n".join(md),
        "interfaces": ifaces,
        "networks": nearby,
    }


def get_disk_storage_report() -> Dict[str, Any]:
    """Inspects mounted drives and reports total/used/free storage safely."""
    drives: List[Dict[str, Any]] = []
    if sys.platform == "win32":
        import string

        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                try:
                    total, used, free = shutil.disk_usage(root)
                    if total <= 0:
                        continue
                    drives.append(
                        {
                            "drive": f"{letter}:",
                            "total_gb": round(total / (1024**3), 2),
                            "used_gb": round(used / (1024**3), 2),
                            "free_gb": round(free / (1024**3), 2),
                            "used_pct": round((used / total) * 100.0, 1),
                        }
                    )
                except Exception:
                    continue
    else:
        total, used, free = shutil.disk_usage("/")
        drives.append(
            {
                "drive": "/",
                "total_gb": round(total / (1024**3), 2),
                "used_gb": round(used / (1024**3), 2),
                "free_gb": round(free / (1024**3), 2),
                "used_pct": round((used / max(1, total)) * 100.0, 1),
            }
        )

    lines = [
        "### Local Disk & Storage Report\n",
        "| Drive | Total | Used | Free | Usage |",
        "|---|---|---|---|---|",
    ]
    for d in drives:
        lines.append(
            f"| `{d['drive']}` | {d['total_gb']} GB | {d['used_gb']} GB | **{d['free_gb']} GB** | {d['used_pct']}% |"
        )
    return {
        "success": True,
        "kind": "disk",
        "title": "Disk Storage Report",
        "markdown": "\n".join(lines),
        "drives": drives,
    }


def get_battery_power_report() -> Dict[str, Any]:
    """Reads host power/battery telemetry via allowlisted HardwareTelemetry + active power scheme."""
    lines = ["### Power & Battery Report\n"]
    info: Dict[str, Any] = {}
    batt = hardware_telemetry.HardwareTelemetry()._read_battery()
    if batt:
        ac_on = bool(batt.get("on_ac"))
        pct = batt.get("percent")
        info = {
            "ac_connected": ac_on,
            "percent": pct,
            "charging": ac_on and (pct is not None and pct < 100),
            "has_battery": pct is not None,
        }
        lines.append(
            f"- **Power Source**: {'AC Adapter Connected' if ac_on else 'Running on Battery'}"
        )
        if pct is not None:
            lines.append(f"- **Battery Level**: **{pct}%**")
    else:
        info = {
            "ac_connected": True,
            "percent": None,
            "charging": False,
            "has_battery": False,
        }
        lines.append("- **Battery**: Desktop / No internal battery detected")

    if sys.platform == "win32":
        ok, scheme_out = _run_argv(["powercfg", "/getactivescheme"], timeout=4.0)
        if ok and scheme_out:
            lines.append(f"- **Active Power Plan**: `{_safe_str(scheme_out)}`")

    return {
        "success": True,
        "kind": "battery",
        "title": "Power & Battery Report",
        "markdown": "\n".join(lines),
        "power": info,
    }


def _read_text_file(path: str) -> str:
    """Reads a local text file read-only, returning an empty string on any error."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except Exception:
        return ""


def _human_bytes(val: Any) -> str:
    """Formats a byte counter as a compact human-readable string."""
    try:
        num = float(val)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024.0 or unit == "TB":
            return f"{int(num)} B" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024.0
    return "-"


def _linux_network_interfaces() -> List[Dict[str, str]]:
    """Read-only Linux fallback: /proc/net/dev counters plus optional `ip -j addr` (shell=False)."""
    addr_info: Dict[str, Dict[str, str]] = {}
    ok, out = _run_argv(["ip", "-j", "addr", "show"], timeout=4.0)
    if ok and out:
        try:
            for iface in json.loads(out):
                if not isinstance(iface, dict):
                    continue
                name = str(iface.get("ifname") or "")
                if not name:
                    continue
                entry = addr_info.setdefault(name, {})
                oper = str(iface.get("operstate") or "").strip().lower()
                if oper:
                    entry["status"] = oper
                for ai in iface.get("addr_info") or []:
                    if not isinstance(ai, dict):
                        continue
                    if str(ai.get("family") or "").lower() == "inet" and ai.get(
                        "local"
                    ):
                        entry.setdefault("ipv4", str(ai.get("local")))
        except Exception:
            addr_info = {}

    rows: List[Dict[str, str]] = []
    for raw_line in _read_text_file("/proc/net/dev").splitlines():
        if ":" not in raw_line:
            continue
        raw_name, rest = raw_line.split(":", 1)
        name = _safe_str(raw_name)
        if not name:
            continue
        fields = rest.split()
        info = addr_info.get(name, {})
        rows.append(
            {
                "name": name,
                "status": _safe_str(info.get("status") or "unknown"),
                "ipv4": _safe_str(info.get("ipv4") or "-"),
                "rx": _human_bytes(fields[0]) if len(fields) >= 9 else "-",
                "tx": _human_bytes(fields[8]) if len(fields) >= 9 else "-",
            }
        )
    return rows


def _proc_pid_list() -> List[int]:
    """Lists numeric PIDs from /proc without following symlinks."""
    try:
        return sorted(int(n) for n in os.listdir("/proc") if str(n).isdigit())
    except Exception:
        return []


def _linux_top_processes(limit: int) -> List[Dict[str, Any]]:
    """Read-only Linux fallback: RSS (VmRSS) per /proc/<pid>/status, sorted descending."""
    procs: List[Dict[str, Any]] = []
    for pid in _proc_pid_list():
        status = _read_text_file(f"/proc/{pid}/status")
        if not status:
            continue
        name = ""
        rss_kb = 0
        for line in status.splitlines():
            if line.startswith("Name:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("VmRSS:"):
                match = re.search(r"(\d+)", line)
                if match:
                    rss_kb = int(match.group(1))
        if name and rss_kb > 0:
            procs.append(
                {
                    "name": _safe_str(name),
                    "pid": pid,
                    "rss_mb": round(rss_kb / 1024.0, 1),
                }
            )
    procs.sort(key=lambda p: p["rss_mb"], reverse=True)
    return procs[: max(0, int(limit))]


def get_network_interfaces_report() -> Dict[str, Any]:
    """Collects active network interfaces, IPs, gateway, and DNS on Windows."""
    lines = ["### Network Adapters & IP Configuration Report\n"]
    if sys.platform == "win32":
        ps_cmd = (
            "Get-NetIPConfiguration | ForEach-Object { "
            "$ip = ($_.IPv4Address | Select-Object -First 1).IPAddress; "
            "$gw = ($_.IPv4DefaultGateway | Select-Object -First 1).NextHop; "
            "$dns = (($_.DNSServer | Where-Object { $_.AddressFamily -eq 2 } | Select-Object -First 1).ServerAddresses -join ', '); "
            "$st = $_.NetAdapter.Status; $spd = $_.NetAdapter.LinkSpeed; "
            'Write-Output "$($_.InterfaceAlias)|$st|$ip|$gw|$dns|$spd" }'
        )
        ok, out = _run_argv(
            ["powershell", "-NoProfile", "-Command", ps_cmd], timeout=6.0
        )
        rows = [r.strip() for r in out.splitlines() if "|" in r] if ok and out else []
        if rows:
            lines.append(
                "| Adapter | Status | IPv4 Address | Gateway | Link Speed | DNS |"
            )
            lines.append("|---|---|---|---|---|---|")
            for row in rows:
                parts = [_safe_str(x) or "-" for x in row.split("|")]
                while len(parts) < 6:
                    parts.append("-")
                lines.append(
                    f"| `{parts[0]}` | {parts[1]} | `{parts[2]}` | `{parts[3]}` | {parts[5]} | `{parts[4]}` |"
                )
        else:
            lines.append(f"- Hostname: `{socket.gethostname()}`")
    elif sys.platform == "linux":
        rows = _linux_network_interfaces()
        if rows:
            lines.append("| Adapter | Status | IPv4 Address | Rx | Tx |")
            lines.append("|---|---|---|---|---|")
            for row in rows:
                lines.append(
                    f"| `{row['name']}` | {row['status']} | `{row['ipv4']}` | {row['rx']} | {row['tx']} |"
                )
        else:
            lines.append(f"- Hostname: `{_safe_str(socket.gethostname())}`")
    else:
        lines.append(f"- Hostname: `{_safe_str(socket.gethostname())}`")

    return {
        "success": True,
        "kind": "network",
        "title": "Network Interfaces Report",
        "markdown": "\n".join(lines),
    }


def get_top_processes_report(limit: int = 12) -> Dict[str, Any]:
    """Lists top memory-consuming processes cleanly via PowerShell Get-Process."""
    lines = [f"### Top {limit} Running Processes (by RAM)\n"]
    if sys.platform == "win32":
        ps_cmd = (
            f"Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First {int(limit)} | "
            "ForEach-Object { "
            "$mb = [math]::Round($_.WorkingSet64 / 1MB, 1); "
            "$cpu = if ($_.CPU) { [math]::Round($_.CPU, 1) } else { 0 }; "
            'Write-Output "$($_.ProcessName)|$($_.Id)|$mb|$cpu" }'
        )
        ok, out = _run_argv(
            ["powershell", "-NoProfile", "-Command", ps_cmd], timeout=6.0
        )
        if ok and out:
            lines.append("| Process | PID | RAM (MB) | CPU Time (s) |")
            lines.append("|---|---|---|---|")
            for row in out.splitlines():
                if "|" not in row:
                    continue
                parts = [_safe_str(x) for x in row.split("|")]
                if len(parts) >= 4:
                    lines.append(
                        f"| `{parts[0]}` | {parts[1]} | **{parts[2]} MB** | {parts[3]}s |"
                    )
        else:
            lines.append("- Could not query running processes.")
    elif sys.platform == "linux":
        procs = _linux_top_processes(limit)
        if procs:
            lines.append("| Process | PID | RAM (MB) |")
            lines.append("|---|---|---|")
            for proc in procs:
                lines.append(
                    f"| `{proc['name']}` | {proc['pid']} | **{proc['rss_mb']} MB** |"
                )
        else:
            lines.append("- Could not query running processes.")
    else:
        lines.append("- Process inspection is natively wired for Windows hosts.")

    return {
        "success": True,
        "kind": "processes",
        "title": "Running Processes Report",
        "markdown": "\n".join(lines),
    }


def get_system_doctor_report(
    hardware_info: Optional[Dict[str, Any]] = None,
    ollama_running: Optional[bool] = None,
    installed_model_count: Optional[int] = None,
) -> Dict[str, Any]:
    """Generates comprehensive workstation `/doctor` report (Hardware + Storage + Power + Wi-Fi)."""
    lines = ["### HUGUR Workstation `/doctor` System Report\n"]
    lines.append(
        f"- **OS / Hostname**: `{platform.system()} {platform.release()}` (`{socket.gethostname()}`)"
    )
    if hardware_info:
        lines.append(
            f"- **CPU**: {hardware_info.get('cpu', 'CPU')} ({hardware_info.get('cpu_cores', '-')}C / {hardware_info.get('cpu_threads', '-')}T)"
        )
        lines.append(
            f"- **RAM**: {hardware_info.get('ram_available_gb', '-')} GB free / {hardware_info.get('ram_total_gb', '-')} GB total"
        )
        gpus = hardware_info.get("gpus") or []
        if gpus:
            lines.append(f"- **GPU**: {', '.join(str(g) for g in gpus)}")
    if ollama_running is not None:
        lines.append(
            f"- **Ollama Engine**: {'Online (127.0.0.1:11434)' if ollama_running else 'Offline'} ({installed_model_count or 0} local model(s))"
        )

    batt = get_battery_power_report()
    disk = get_disk_storage_report()
    wifi = get_wifi_full_report()
    lines.append("\n" + batt["markdown"])
    lines.append("\n" + disk["markdown"])
    lines.append("\n" + wifi["markdown"])

    return {
        "success": True,
        "kind": "doctor",
        "title": "System Doctor Report",
        "markdown": "\n".join(lines),
    }


_NETSH_WLAN_SHOW_SUBCMDS = frozenset({"interfaces", "networks", "drivers", "profiles"})
_NETSH_PROFILE_PARAM_RE = re.compile(
    r"^(name|interface)=([A-Za-z0-9._-]{1,64})$", re.IGNORECASE
)


def _validate_netsh_readonly_args(
    args: List[str],
) -> Tuple[Optional[List[str]], Optional[str]]:
    """Validates `netsh wlan show ...` arguments against a strict read-only allowlist."""
    if len(args) < 3 or args[0].lower() != "wlan" or args[1].lower() != "show":
        return (
            None,
            "Only read-only `netsh wlan show` subcommands "
            "(`interfaces`, `networks`, `drivers`, `profiles`) are allowlisted.",
        )

    subcmd = args[2].lower()
    if subcmd not in _NETSH_WLAN_SHOW_SUBCMDS:
        return (
            None,
            f"Subcommand `netsh wlan show {args[2]}` is not allowlisted.",
        )

    extra = args[3:]
    if subcmd in ("interfaces", "drivers"):
        if extra:
            return (
                None,
                f"`netsh wlan show {subcmd}` does not accept extra arguments.",
            )
        return ["wlan", "show", subcmd], None

    if subcmd == "networks":
        if not extra:
            return ["wlan", "show", "networks"], None
        if len(extra) == 1 and extra[0].lower() == "mode=bssid":
            return ["wlan", "show", "networks", "mode=bssid"], None
        return (
            None,
            "Only `mode=bssid` is allowlisted as an optional argument for `netsh wlan show networks`.",
        )

    # subcmd == "profiles"
    if not extra:
        return ["wlan", "show", "profiles"], None
    if len(extra) > 1:
        return (
            None,
            "`netsh wlan show profiles` accepts at most one allowlisted filter "
            "(`name=<ssid>` or `interface=<iface>`).",
        )

    token = extra[0]
    if "=" in token:
        key_part = token.split("=", 1)[0].strip().strip("\"'").lower()
        if key_part.startswith("k"):
            return (
                None,
                "Credential extraction parameters are blocked for `netsh wlan show profiles`.",
            )

    match = _NETSH_PROFILE_PARAM_RE.fullmatch(token)
    if not match:
        return (
            None,
            f"Argument `{token}` is not allowlisted for `netsh wlan show profiles`.",
        )

    param_key = match.group(1).lower()
    param_val = match.group(2)
    return ["wlan", "show", "profiles", f"{param_key}={param_val}"], None


def run_safe_readonly_cmd(cmd_str: str) -> Dict[str, Any]:
    """Executes only strictly read-only Windows info commands without shell=True."""
    raw = (cmd_str or "").strip()
    if not raw:
        return {
            "success": False,
            "needs_confirmation": False,
            "error": "Command is empty.",
        }

    # Block any metacharacters or chaining
    if any(ch in raw for ch in ("&", "|", ";", ">", "<", "`", "$(")):
        return {
            "success": False,
            "needs_confirmation": True,
            "error": "Shell chaining or redirection metacharacters are blocked.",
        }

    parts = raw.split()
    exe = parts[0].lower()
    args = parts[1:]

    # Strict positive allowlist for `netsh wlan show ...`
    if exe == "netsh":
        validated_args, netsh_err = _validate_netsh_readonly_args(args)
        if netsh_err is not None or validated_args is None:
            return {
                "success": False,
                "needs_confirmation": True,
                "error": netsh_err or "Disallowed `netsh` arguments.",
            }
        ok, out = _run_argv(["netsh"] + validated_args, timeout=8.0)
        return {
            "success": ok,
            "kind": "cmd",
            "command": raw,
            "markdown": f"### Command Output (`{raw}`)\n\n```text\n{_safe_str(out)[:4500]}\n```",
        }

    rule = _SAFE_READONLY_CMDS.get(exe)
    if rule is None:
        return {
            "success": False,
            "needs_confirmation": True,
            "error": (
                f"Command `{exe}` is not in the instant read-only diagnostic allowlist. "
                "For safety, only read-only inspection commands (`ipconfig`, `systeminfo`, `tasklist`, "
                "`whoami`, `hostname`, `netsh wlan show ...`, `arp -a`, `route print`, `getmac`) run directly."
            ),
        }

    if len(args) > int(rule["max_args"]):
        return {
            "success": False,
            "needs_confirmation": True,
            "error": f"Too many arguments for `{exe}`.",
        }
    allowed_flags = rule["allowed_flags"]
    for a in args:
        if a.lower() not in allowed_flags:
            return {
                "success": False,
                "needs_confirmation": True,
                "error": f"Flag `{a}` is not allowlisted for `{exe}`.",
            }

    ok, out = _run_argv([exe] + args, timeout=10.0)
    return {
        "success": ok,
        "kind": "cmd",
        "command": raw,
        "markdown": f"### Command Output (`{raw}`)\n\n```text\n{_safe_str(out)[:4500]}\n```",
    }


def detect_pc_diagnostic_intent(prompt: str) -> Optional[Dict[str, str]]:
    """Detects CLI/PC hardware & OS inspection requests (English + Singlish/Sinhala)."""
    raw = (prompt or "").strip()
    if not raw:
        return None
    low = raw.lower()

    # 1. Explicit slash commands
    if low in ("/wifi", "/wlan") or low.startswith(("/wifi ", "/wlan ")):
        return {"kind": "wifi"}
    if low in ("/doctor", "/sysinfo") or low.startswith(("/doctor ", "/sysinfo ")):
        return {"kind": "doctor"}
    if low in ("/network", "/ip") or low.startswith(("/network ", "/ip ")):
        return {"kind": "network"}
    if low in ("/disk", "/storage") or low.startswith(("/disk ", "/storage ")):
        return {"kind": "disk"}
    if low in ("/battery", "/power") or low.startswith(("/battery ", "/power ")):
        return {"kind": "battery"}
    if low in ("/processes", "/tasks") or low.startswith(("/processes ", "/tasks ")):
        return {"kind": "processes"}
    if low.startswith(("/cmd ", "/cmd\n")):
        return {"kind": "cmd", "command": raw[len("/cmd") :].strip()}
    if low in ("/time", "/clock"):
        return {"kind": "time"}

    # Guard against hijacking programming or file questions
    if any(g in low for g in _CODE_OR_EDIT_GUARD) or re.search(
        r"\b[\w./\\-]+\.(?:py|js|html?|css|json)\b", low
    ):
        return None

    # 2. Wi-Fi queries ("mama mage awata thiyena ha mama connect wela inna wifi report ekak denna", etc.)
    wifi_nouns = ("wifi", "wi-fi", "wlan", "hotspot", "wireless", "වයිෆයි")
    wifi_verbs = (
        "scan",
        "show",
        "list",
        "report",
        "available",
        "nearby",
        "around",
        "connected",
        "connect",
        "signal",
        "check",
        "status",
        "details",
        "info",
        "which",
        "what",
        "awata",
        "thiyena",
        "thiyenne",
        "penwanna",
        "balanna",
        "kiyanna",
        "denna",
        "ganna",
        "monawada",
        "පෙන්වන්න",
        "බලන්න",
        "තියෙන",
        "දෙන්න",
        "මොනවද",
    )
    if any(w in low for w in wifi_nouns) and (
        any(v in low for v in wifi_verbs) or len(low.split()) <= 4
    ):
        return {"kind": "wifi"}

    # 3. Network / IP queries
    net_phrases = (
        "my ip",
        "ip address",
        "ipconfig",
        "network adapter",
        "network adapters",
        "network report",
        "network details",
        "mage ip",
        "network wisthara",
        "ethernet status",
    )
    if any(p in low for p in net_phrases):
        return {"kind": "network"}

    # 4. Disk / Storage queries
    disk_phrases = (
        "disk space",
        "storage space",
        "storage report",
        "disk report",
        "drive space",
        "free space",
        "hard disk",
        "c drive",
        "storage kohomada",
        "disk wisthara",
        "space kiyada",
    )
    if any(p in low for p in disk_phrases):
        return {"kind": "disk"}

    # 5. Battery / Power queries
    batt_phrases = (
        "battery level",
        "battery status",
        "battery health",
        "battery percentage",
        "battery report",
        "power plan",
        "battery kohomada",
        "charge eka kiyada",
        "battery eka",
    )
    if any(p in low for p in batt_phrases):
        return {"kind": "battery"}

    # 6. Running Processes / RAM Usage queries
    proc_phrases = (
        "running processes",
        "top processes",
        "heavy processes",
        "task manager",
        "ram usage",
        "memory usage",
        "cpu usage",
        "what apps are running",
        "monawada run wenne",
        "ram eka monawada",
    )
    if any(p in low for p in proc_phrases):
        return {"kind": "processes"}

    # 7. Full PC / Hardware / System Spec report
    doc_phrases = (
        "pc specs",
        "pc spec",
        "system specs",
        "system info",
        "system information",
        "hardware specs",
        "hardware info",
        "computer details",
        "pc details",
        "pc report",
        "system report",
        "pc eke wisthara",
        "computer eke wisthara",
        "mage pc eke",
        "laptop specs",
        "pc diagnostics",
    )
    if any(p in low for p in doc_phrases):
        return {"kind": "doctor"}

    return None


def format_clock_report() -> Dict[str, Any]:
    now = datetime.datetime.now().astimezone()
    ts = f"{now.strftime('%Y-%m-%d (%A)')}, {now.strftime('%H:%M:%S')} {now.strftime('%Z (UTC%z)')}"
    return {
        "success": True,
        "kind": "time",
        "title": "System Clock",
        "markdown": f"### Local System Date & Time\n\n- **Current Time**: **{ts}**",
    }
