"""Read-only ADB workspace probes and shared-storage path handling."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath

from flashdock.core.tools_manager import DriverManager, PlatformToolsManager
from flashdock.tools.adb import ADB
from flashdock.tools.scrcpy import ScrcpyManager


SHARED_ROOT = PurePosixPath("/sdcard")
PACKAGE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")


def tool_report(tools: PlatformToolsManager, mirror: ScrcpyManager) -> str:
    status = tools.check_status()
    rows = []
    for key, label in (("adb", "ADB"), ("fastboot", "Fastboot")):
        item = status[key]
        rows.append(f"{label}  {item.version}  |  {item.binary_path}" if item.status == "ready" else f"{label}  Missing")
    path = mirror.get_executable()
    rows.append(f"scrcpy  {mirror.get_version()}  |  {path}" if path else "scrcpy  Missing")
    if tools.adb.available:
        states = [device.state for device in tools.adb.devices()]
        if "unauthorized" in states or "authorizing" in states:
            rows.append("Unlock the phone and accept its USB debugging prompt.")
        elif "no permissions" in states:
            rows.append("Check your operating system's USB permissions for this phone.")
        elif "offline" in states:
            rows.append("Reconnect the offline phone, then refresh.")
        if len(states) > 1:
            rows.append("Multiple phones detected. Select your target in the FlashDock footer.")
        elif not states:
            rows.append("No ADB phone detected. Check USB debugging and the data cable.")
            if sys.platform == "win32":
                warnings = DriverManager().diagnose_pnp_devices()
                if any(item["recommended_driver"] and item["status"] in ("Error", "Degraded")
                       for item in warnings):
                    rows.append("Windows reported an Android USB device warning. Check Device Manager.")
    else:
        rows.append("Open Downloads & Tools for Platform-Tools setup.")
    return "\n".join(rows)


def pair_wireless(adb: ADB, endpoint: str, code: str) -> bool:
    """Pair to the phone's shown address without putting its code on the command line."""
    host, separator, port = endpoint.rpartition(":")
    if not separator or not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("Enter the IP address and pairing port shown on your phone.")
    try:
        address = ipaddress.ip_address(host[1:-1] if host.startswith("[") and host.endswith("]") else host)
    except ValueError:
        raise ValueError("Enter the IP address shown on your phone.") from None
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        raise ValueError("Enter the phone's network address.")
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("The pairing code must have six digits.")
    if not adb.binary_path:
        raise ValueError("Install Android Platform-Tools first.")
    target = f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"
    result = subprocess.run(
        [adb.binary_path, "pair", target],
        input=code + "\n", capture_output=True, text=True, errors="replace",
        env={**os.environ, **adb._adb_environment()}, timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.returncode == 0 and "successfully paired" in result.stdout.casefold()


def capture_screen(adb: ADB, serial: str) -> bytes:
    if not adb.binary_path or not serial:
        raise ValueError("Select an authorized phone to capture its screen.")
    result = subprocess.run(
        [adb.binary_path, "-s", serial, "exec-out", "screencap", "-p"],
        capture_output=True, env={**os.environ, **adb._adb_environment()}, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode or not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("The phone did not return a screenshot.")
    return result.stdout


def shared_storage(adb: ADB, serial: str) -> str:
    result = adb.shell("df -k /sdcard", serial=serial, timeout=10)
    if result.success and (lines := result.stdout.splitlines()):
        columns = lines[-1].split()
        if len(columns) >= 6 and columns[-3].isdecimal() and columns[-5].isdecimal():
            available, total = int(columns[-3]), int(columns[-5])
            if available <= total:
                return f"{available / 1024**2:.1f} GiB free of {total / 1024**2:.1f} GiB"
    return "Shared storage capacity is unavailable."


def network_counters(adb: ADB, serial: str) -> str:
    unavailable = "Android did not expose network counters to ADB."
    if not adb.binary_path or not serial:
        return unavailable
    # The response includes link addresses. Read it locally without retaining the raw payload.
    result = subprocess.run(
        [adb.binary_path, "-s", serial, "shell", "ip -j -s link show up"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, **adb._adb_environment()}, timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        return unavailable
    try:
        links = json.loads(result.stdout)
    except ValueError:
        return unavailable
    rows = []
    for link in links if isinstance(links, list) else ():
        if not isinstance(link, dict):
            continue
        name = link.get("ifname", "")
        if not isinstance(name, str) or name == "lo" or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", name):
            continue
        stats = link.get("stats64", link.get("stats644", link.get("stats", {})))
        try:
            received = stats["rx"]["bytes"]
            sent = stats["tx"]["bytes"]
        except (KeyError, TypeError):
            continue
        if type(received) is int and type(sent) is int and received >= 0 and sent >= 0:
            rows.append(f"{name}  Received {received / 1024**2:,.2f} MiB  ·  Sent {sent / 1024**2:,.2f} MiB")
    return "\n".join(["Cumulative counters for active interfaces"] + rows) if rows else unavailable


@dataclass(frozen=True)
class SharedEntry:
    path: PurePosixPath
    directory: bool
    size: int


def shared_entries(adb: ADB, directory: PurePosixPath, serial: str) -> list[SharedEntry]:
    if not serial or not directory.is_relative_to(SHARED_ROOT) or ".." in directory.parts:
        raise ValueError("Choose a folder in the selected phone's shared storage.")
    # The trailing slash follows Android's /sdcard mount alias. Child symlinks are omitted.
    quoted = shlex.quote(str(directory) + "/")
    listing = (
        f"find {quoted} -mindepth 1 -maxdepth 1 "
        r"""\( -type d -o -type f \) -exec sh -c 'for item do
            info=$(stat -c "%F|%s" "$item") || continue
            printf "%s|%s\0" "$info" "$item"
        done' sh {} +"""
    )
    result = adb.shell(listing, serial=serial, timeout=15)
    if not result.success:
        raise ValueError("Could not read this shared folder. Check the phone connection and folder access.")
    entries = []
    for line in result.stdout.split("\0"):
        kind, separator, rest = line.partition("|")
        size, _, name = rest.partition("|")
        path = PurePosixPath(name)
        if (separator and kind in ("directory", "regular file", "regular empty file") and size.isdecimal()
                and path.parent == directory and path.name not in (".", "..")
                and not any(ord(char) < 32 for char in path.name)):
            entries.append(SharedEntry(path, kind == "directory", int(size)))
    return sorted(entries, key=lambda item: (not item.directory, item.path.name.casefold()))


def shared_destination_exists(adb: ADB, destination: PurePosixPath, serial: str) -> bool:
    if not serial or not destination.is_relative_to(SHARED_ROOT) or ".." in destination.parts:
        raise ValueError("Choose a destination in the selected phone's shared storage.")
    parent = shlex.quote(str(destination.parent))
    path = shlex.quote(str(destination))
    check = (
        f"test -d {parent} && "
        f"if test -L {path}; then echo unsupported; "
        f"elif test -f {path}; then echo file; "
        f"elif test -e {path}; then echo unsupported; else echo empty; fi"
    )
    result = adb.shell(check, serial=serial, timeout=10)
    kind = result.stdout.strip()
    if not result.success or kind not in ("empty", "file"):
        raise ValueError("The destination is unavailable or is already a folder or link.")
    return kind == "file"


def list_apps(adb: ADB, serial: str, *, enabled: bool) -> list[str]:
    """List third-party packages for the primary Android user."""
    if not serial:
        raise ValueError("Select an authorized phone.")
    state = "-e" if enabled else "-d"
    result = adb.shell(f"pm list packages -3 {state} --user 0", serial=serial, timeout=15)
    if not result.success:
        raise ValueError("Android could not list the installed apps.")
    packages = (line.strip().removeprefix("package:") for line in result.stdout.splitlines()
                if line.startswith("package:"))
    return sorted({package for package in packages if PACKAGE_NAME.fullmatch(package)})


def set_app_enabled(adb: ADB, serial: str, package: str, *, enabled: bool) -> bool:
    if not (serial and PACKAGE_NAME.fullmatch(package)):
        raise ValueError("Select an installed app on an authorized phone.")
    command = "enable" if enabled else "disable-user"
    expected = "enabled" if enabled else "disabled-user"
    result = adb.shell(f"pm {command} --user 0 {package}", serial=serial, timeout=15)
    return result.success and result.stdout.strip().endswith(f"new state: {expected}")
