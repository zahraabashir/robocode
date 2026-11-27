"""Tests for setting aside native binaries built for another OS before scoring."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from gymnasium.spaces import Box

from robocode.utils.episode import load_generated_approach
from robocode.utils.native_binaries import (
    SET_ASIDE_DIRNAME,
    host_binary_format,
    list_set_aside_native_binaries,
    native_binary_format,
    set_aside_foreign_native_binaries,
)

_ELF = b"\x7fELF\x02\x01\x01" + b"\0" * 57
_MACHO = b"\xcf\xfa\xed\xfe" + b"\0" * 60


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_native_binary_format(tmp_path: Path) -> None:
    """ELF and Mach-O are recognized by their magic; anything else is not native."""
    assert native_binary_format(_write(tmp_path / "a.so", _ELF)) == "elf"
    assert native_binary_format(_write(tmp_path / "b.dylib", _MACHO)) == "mach-o"
    assert native_binary_format(_write(tmp_path / "c.py", b"print(1)\n")) is None
    assert native_binary_format(_write(tmp_path / "d.bin", b"")) is None
    fat = b"\xca\xfe\xba\xbe" + b"\0" * 12
    assert native_binary_format(_write(tmp_path / "e", fat)) == "mach-o"
    assert native_binary_format(_write(tmp_path / "F.class", fat)) is None


def test_host_binary_format() -> None:
    """macOS loads Mach-O, Linux ELF; other hosts are not handled."""
    assert host_binary_format("darwin") == "mach-o"
    assert host_binary_format("linux") == "elf"
    assert host_binary_format("win32") is None


def test_set_aside_moves_only_foreign_binaries(tmp_path: Path) -> None:
    """On macOS a Linux .so is moved aside; Mach-O, sources and .git stay put."""
    _write(tmp_path / "physics.so", _ELF)
    _write(tmp_path / "sub" / "helper", _ELF)
    _write(tmp_path / "native.dylib", _MACHO)
    _write(tmp_path / "physics.cpp", b"int f() { return 1; }\n")
    _write(tmp_path / ".git" / "objects" / "x", _ELF)
    moved = set_aside_foreign_native_binaries(tmp_path, platform="darwin")
    assert moved == ["physics.so", "sub/helper"]
    assert not (tmp_path / "physics.so").exists()
    assert (tmp_path / SET_ASIDE_DIRNAME / "physics.so").read_bytes() == _ELF
    assert (tmp_path / SET_ASIDE_DIRNAME / "sub" / "helper").exists()
    assert (tmp_path / "native.dylib").exists()
    assert (tmp_path / "physics.cpp").exists()
    assert (tmp_path / ".git" / "objects" / "x").exists()
    # A second pass finds nothing new; the record keeps everything moved so far.
    assert not set_aside_foreign_native_binaries(tmp_path, platform="darwin")
    assert list_set_aside_native_binaries(tmp_path) == ["physics.so", "sub/helper"]


def test_set_aside_on_linux_moves_mach_o(tmp_path: Path) -> None:
    """On Linux the roles swap: Mach-O moves, ELF stays."""
    _write(tmp_path / "a.so", _ELF)
    _write(tmp_path / "b.dylib", _MACHO)
    assert set_aside_foreign_native_binaries(tmp_path, platform="linux") == ["b.dylib"]
    assert (tmp_path / "a.so").exists()


def test_set_aside_is_a_no_op_on_unknown_hosts(tmp_path: Path) -> None:
    """Without a known host format nothing is moved."""
    _write(tmp_path / "a.so", _ELF)
    assert not set_aside_foreign_native_binaries(tmp_path, platform="win32")
    assert (tmp_path / "a.so").exists()
    assert not list_set_aside_native_binaries(tmp_path)


_REBUILDING_APPROACH = """
import os

HERE = os.path.dirname(__file__)
LIB = os.path.join(HERE, "helper.so")


class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        # Like the agents' ctypes loaders: build the helper when it is missing.
        self.rebuilt = not os.path.exists(LIB)
        if self.rebuilt:
            with open(LIB, "wb") as f:
                f.write(b"host build")

    def reset(self, state, info):
        pass

    def get_action(self, state):
        return 0
"""


@pytest.mark.skipif(host_binary_format() is None, reason="host format unknown")
def test_load_generated_approach_sets_aside_before_loading(tmp_path: Path) -> None:
    """A foreign helper is moved before the policy loads, so the policy rebuilds it."""
    foreign = _ELF if host_binary_format() == "mach-o" else _MACHO
    _write(tmp_path / "helper.so", foreign)
    approach_file = tmp_path / "approach.py"
    approach_file.write_text(_REBUILDING_APPROACH, encoding="utf-8")
    space = Box(-1.0, 1.0, (2,), dtype=np.float32)
    approach = load_generated_approach(approach_file, space, space, {})
    assert approach.rebuilt
    assert (tmp_path / "helper.so").read_bytes() == b"host build"
    assert list_set_aside_native_binaries(tmp_path) == ["helper.so"]


@pytest.mark.skipif(sys.platform != "darwin", reason="needs a macOS host compiler")
def test_real_linux_library_is_rebuilt_on_macos(tmp_path: Path) -> None:
    """End to end on macOS: a stale ELF .so is set aside and rebuilt with the host
    compiler, so ctypes loads it instead of the policy silently falling back."""
    if subprocess.run(["which", "g++"], capture_output=True, check=False).returncode:
        pytest.skip("no g++ on this host")
    (tmp_path / "physics.cpp").write_text(
        'extern "C" int answer() { return 42; }\n', encoding="utf-8"
    )
    _write(tmp_path / "physics.so", _ELF)  # newer than the source, as in the runs
    (tmp_path / "approach.py").write_text(
        """
import ctypes, os, subprocess

HERE = os.path.dirname(__file__)


class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        src = os.path.join(HERE, "physics.cpp")
        so = os.path.join(HERE, "physics.so")
        if not os.path.exists(so) or os.path.getmtime(so) < os.path.getmtime(src):
            subprocess.run(["g++", "-shared", "-fPIC", src, "-o", so], check=True)
        try:
            self.answer = ctypes.CDLL(so).answer()
        except OSError:
            self.answer = None  # the silent fallback the runs hit

    def reset(self, state, info):
        pass

    def get_action(self, state):
        return 0
""",
        encoding="utf-8",
    )
    space = Box(-1.0, 1.0, (2,), dtype=np.float32)
    approach = load_generated_approach(tmp_path / "approach.py", space, space, {})
    assert approach.answer == 42


@pytest.mark.skipif(sys.platform != "darwin", reason="needs a macOS host compiler")
def test_helper_built_relative_to_cwd_lands_in_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like the Virtual Tools neutral runs: the policy builds ``./_physics.so`` in
    the working directory on its first action. Scoring started elsewhere still
    builds and loads it inside the sandbox."""
    if subprocess.run(["which", "g++"], capture_output=True, check=False).returncode:
        pytest.skip("no g++ on this host")
    sandbox = tmp_path / "sandbox"
    _write(sandbox / "_physics.so", _ELF)  # left behind by the Linux container
    (sandbox / "approach.py").write_text(
        """
import ctypes, os, subprocess

SOURCE = 'extern "C" int answer() { return 42; }\\n'


class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        self.lib = None

    def reset(self, state, info):
        pass

    def get_action(self, state):
        if self.lib is None:
            if not os.path.exists("_physics.so"):
                with open("_physics.cpp", "w") as f:
                    f.write(SOURCE)
                subprocess.run(
                    ["g++", "-shared", "-fPIC", "_physics.cpp", "-o", "_physics.so"],
                    check=True,
                )
            self.lib = ctypes.CDLL("./_physics.so")
        return self.lib.answer()
""",
        encoding="utf-8",
    )
    launch = tmp_path / "launch"
    launch.mkdir()
    monkeypatch.chdir(launch)
    space = Box(-1.0, 1.0, (2,), dtype=np.float32)
    approach = load_generated_approach(sandbox / "approach.py", space, space, {})
    assert approach.get_action(None) == 42
    assert native_binary_format(sandbox / "_physics.so") == "mach-o"
    assert list_set_aside_native_binaries(sandbox) == ["_physics.so"]
    assert not list(launch.iterdir())
