"""Set aside native binaries built for another OS before scoring a generated policy.

An agent in a Linux container may compile helpers (for example a C++ simulator
loaded through ``ctypes``) and leave the ELF files in its sandbox. Scoring runs on
the host. On a macOS host those files cannot load, and a policy that catches the
error silently falls back to a weaker method, so the score is wrong without any
error. Moving such files aside lets a policy that builds its helpers when they are
missing (the usual pattern) rebuild them for the host. Files are moved, not
deleted, into :data:`SET_ASIDE_DIRNAME` inside the sandbox, which also records what
was moved for ``results.json``.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

SET_ASIDE_DIRNAME = ".foreign_native"

# Directories in a sandbox that never hold the policy's own files.
_SKIP_DIRS = {".git", ".agent_sessions", "__pycache__", SET_ASIDE_DIRNAME}

_ELF_MAGIC = b"\x7fELF"
_MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",  # universal ("fat") binary
    b"\xbe\xba\xfe\xca",
}


def native_binary_format(path: Path) -> str | None:
    """Return ``"elf"`` or ``"mach-o"`` for a native binary at *path*, else None."""
    if path.suffix == ".class":  # Java class files share the fat Mach-O magic
        return None
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
    except OSError:
        return None
    if magic == _ELF_MAGIC:
        return "elf"
    if magic in _MACHO_MAGICS:
        return "mach-o"
    return None


def host_binary_format(platform: str = sys.platform) -> str | None:
    """The native binary format this host loads, or None if not ELF or Mach-O."""
    if platform == "darwin":
        return "mach-o"
    if platform.startswith("linux"):
        return "elf"
    return None


def set_aside_foreign_native_binaries(
    directory: Path, platform: str = sys.platform
) -> list[str]:
    """Move native binaries the host cannot load out of *directory*.

    Each file goes to ``directory/.foreign_native/<its relative path>``. Returns the
    relative paths moved by this call (empty when there is nothing to move or the
    host format is unknown).
    """
    host = host_binary_format(platform)
    if host is None:
        return []
    root = Path(directory)
    moved: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            fmt = native_binary_format(path)
            if fmt is None or fmt == host:
                continue
            rel = path.relative_to(root)
            target = root / SET_ASIDE_DIRNAME / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            moved.append(rel.as_posix())
    if moved:
        logger.warning(
            "Moved %d native binaries built for another OS (%s) to %s; the policy "
            "must rebuild them for this host or run without them: %s",
            len(moved),
            "not " + host,
            root / SET_ASIDE_DIRNAME,
            ", ".join(moved),
        )
    return sorted(moved)


def list_set_aside_native_binaries(directory: Path) -> list[str]:
    """Relative paths of every binary ever set aside in *directory* (sorted)."""
    aside = Path(directory) / SET_ASIDE_DIRNAME
    if not aside.is_dir():
        return []
    return sorted(
        p.relative_to(aside).as_posix() for p in aside.rglob("*") if p.is_file()
    )
