"""Discovery diagnostics and the POSIX dependency-environment launcher."""
import importlib.metadata
import pathlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import fw


def test_macos_empty_discovery_identifies_old_dependency(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyfwfinder", SimpleNamespace(find_all=lambda: []))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "0.5.0")
    with pytest.raises(RuntimeError) as caught:
        fw._fwfinder_main_port("FX0106")
    message = str(caught.value)
    assert "FX0106" in message
    assert "pyfwfinder 0.5.0" in message
    assert sys.executable in message
    assert "tools/requirements.txt" in message


def test_discovery_returns_main_without_opening_port(monkeypatch):
    device = SimpleNamespace(serial="FX0106", usb_devices=[
        SimpleNamespace(kind="USBDeviceType.SerialMain", name="FW2 v12",
                        port="/dev/cu.usbmodemFX01061")])
    monkeypatch.setitem(sys.modules, "pyfwfinder", SimpleNamespace(find_all=lambda: [device]))
    assert fw._fwfinder_main_port("FX0106") == "/dev/cu.usbmodemFX01061"


def test_discovery_still_requires_selection_for_multiple_devices(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyfwfinder", SimpleNamespace(
        find_all=lambda: [SimpleNamespace(serial="A"), SimpleNamespace(serial="B")]))
    with pytest.raises(RuntimeError, match="pass --device SERIAL"):
        fw._fwfinder_main_port()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX launcher")
@pytest.mark.parametrize("local_environment", [True, False])
def test_launcher_selects_python_and_preserves_spaced_arguments(tmp_path, local_environment):
    root = tmp_path / "BSP with spaces"
    tools = root / "tools"
    tools.mkdir(parents=True)
    launcher = tools / "fw"
    launcher.write_bytes((pathlib.Path(fw.__file__).parent / "fw").read_bytes())
    (tools / "fw.py").write_text("unused")
    binary_dir = root / (".venv/bin" if local_environment else "path-bin")
    binary_dir.mkdir(parents=True)
    python = binary_dir / ("python" if local_environment else "python3")
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n')
    python.chmod(0o755)
    result = subprocess.run(["/bin/sh", str(launcher), "install-app", "my app.uf2"],
                            env={"PATH": str(binary_dir) + ":/usr/bin:/bin"},
                            capture_output=True, text=True, check=True)
    lines = result.stdout.splitlines()
    assert pathlib.Path(lines[0]).resolve() == python.resolve()
    assert lines[1:] == [str(tools / "fw.py"), "install-app", "my app.uf2"]
