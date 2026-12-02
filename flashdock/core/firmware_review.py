"""Inspect firmware metadata locally without dispatching any device operation."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile


def review_firmware(path: Path, codename: str = "", *, interrupted=lambda: False) -> str:
    if not path.is_file():
        raise ValueError("Choose an existing firmware file.")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            if interrupted():
                return "Firmware review cancelled."
            digest.update(chunk)

    lines = [path.name, f"SHA-256  {digest.hexdigest()}"]
    targets = []
    if path.suffix.lower() == ".zip":
        try:
            with ZipFile(path) as package:
                images = [name for name in package.namelist()
                          if PurePosixPath(name).suffix.lower() == ".img" or name == "payload.bin"]
                lines.append(f"Image entries  {len(images)}")
                lines.extend(images[:50])
                if len(images) > 50:
                    lines.append(f"{len(images) - 50} additional image entries.")
                try:
                    with package.open("META-INF/com/android/metadata") as metadata:
                        raw = metadata.read(65537)
                except KeyError:
                    raw = b""
                if len(raw) <= 65536:
                    data = raw.decode("utf-8", errors="replace")
                    for line in data.splitlines():
                        key, _, value = line.partition("=")
                        if key == "pre-device":
                            targets = [item for item in value.split("|") if re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", item)]
                            break
        except (BadZipFile, RuntimeError, NotImplementedError, OSError) as error:
            raise ValueError("Could not read the firmware ZIP or its OTA metadata.") from error
    elif path.suffix.lower() == ".img":
        lines.append("Image entries  1")

    lines.append("Declared targets  " + (", ".join(targets) if targets else "Unavailable"))
    if codename and targets:
        match = "listed in the OTA metadata" if codename in targets else "missing from the OTA target list"
        lines.append(f"Selected phone codename  {codename} ({match})")
    else:
        lines.append("Target comparison unavailable.")
    lines.append("Check the publisher's signature, exact device variant, and required source build before installing.")
    return "\n".join(lines)
