"""build.py, installer.iss and the workflows: what end users actually get."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ISS = (ROOT / "installer.iss").read_text(encoding="utf-8-sig")


@pytest.fixture
def build(tmp_path, monkeypatch):
    """build.py working on a throw-away project; PyInstaller is replaced by
    writing a dummy exe, Inno Setup by ``build.inno`` (rc, content)."""
    spec = importlib.util.spec_from_file_location("bytehound_build", ROOT / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    (tmp_path / "version.json").write_text('{"version": "9.8.7", "sha256": "published"}', encoding="utf-8")
    (tmp_path / "Bytehound.spec").touch()
    (tmp_path / "installer.iss").touch()
    (tmp_path / "LICENSE").write_text("MIT License", encoding="utf-8")
    (tmp_path / "licenses").mkdir()
    for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):
        (tmp_path / "licenses" / name).write_text(name, encoding="utf-8")
    dist = tmp_path / "dist" / "Bytehound"
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "SPEC", tmp_path / "Bytehound.spec")
    monkeypatch.setattr(mod, "DIST_DIR", dist)
    for name in ("SIGN_PFX", "SIGN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    def pyinstaller(_args):
        dist.mkdir(parents=True)
        (dist / "Bytehound.exe").write_bytes(b"inner exe")
        return 0

    monkeypatch.setattr(mod, "run_pyinstaller", pyinstaller)
    mod.inno = (0, b"installer")

    def run_inno():
        rc, content = mod.inno
        if rc or content is None:
            return rc, None
        path = tmp_path / "Bytehound_Setup_9.8.7.exe"
        path.write_bytes(content)
        return 0, path

    monkeypatch.setattr(mod, "run_inno_setup", run_inno)
    monkeypatch.setattr(mod, "auto_commit_version_manifest", lambda _v: None)

    def run(*args):
        monkeypatch.setattr("sys.argv", ["build.py", *args])
        return mod.main()

    mod.run = run
    mod.manifest = lambda: json.loads((tmp_path / "version.json").read_text(encoding="utf-8"))
    mod.dist = dist
    return mod


def test_failed_installer_fails_the_build(build):
    build.inno = (2, None)
    assert build.run("--release") != 0
    assert build.manifest()["sha256"] == "published"


def test_release_without_an_installer_is_an_error(build):
    build.inno = (0, None)             # Inno Setup is not installed
    assert build.run("--release") != 0
    assert build.manifest()["sha256"] == "published"


def test_local_build_leaves_the_published_checksum_alone(build):
    assert build.run() == 0
    assert build.manifest()["sha256"] == "published"
    build.inno = (0, None)
    assert build.run() == 0
    assert build.manifest()["sha256"] == "published"


def test_release_build_records_the_installer_checksum(build):
    assert build.run("--release") == 0
    assert build.manifest()["sha256"] == hashlib.sha256(b"installer").hexdigest()


def test_customer_configs_on_the_build_machine_are_not_shipped(build):
    """v1.2.6 shipped a vehicle maker's CAN database that happened to be in
    the (git-ignored) configs/ folder of the build machine."""
    configs = build.ROOT / "configs"
    configs.mkdir()
    for name in ("Ather_v1_0_1.xlsx", "Ather_v1_0_1.dbc", "customer.xlsx"):
        (configs / name).write_bytes(b"x")
    assert build.run() == 0
    assert not [p for p in build.dist.rglob("*") if p.suffix in (".xlsx", ".dbc")]


def test_licences_ship_with_the_app(build):
    """The MIT text, and the LGPL text and notice for Qt / PySide6."""
    assert build.run() == 0
    assert (build.dist / "LICENSE.txt").read_text(encoding="utf-8") == "MIT License"
    notices = (build.dist / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    for package in ("PySide6", "shiboken6", "numpy", "pandas", "openpyxl", "pyserial", "pyqtgraph", "QtAwesome"):
        assert re.search(rf"^{package} \d", notices, re.M | re.I), package
    assert "NumPy Developers" in notices            # the licence text itself, not only its name
    assert (build.dist / "licenses" / "LGPL-3.0.txt").exists()


def test_uninstall_and_update_never_delete_the_whole_install_folder():
    """The user picks the folder: it may hold their configs and logs."""
    deletes = [line for line in ISS.splitlines() if re.match(r"\s*Type:\s*filesandordirs", line)]
    assert deletes
    assert not [line for line in deletes if re.search(r'Name:\s*"\{app\}"', line)]
    assert "/_?=" not in ISS                        # NSIS syntax, unknown to Inno Setup


def test_updater_and_installer_agree_on_the_app_id():
    from app.ui.updater import _UNINSTALL_KEY
    app_id = re.search(r"AppId\s*=\s*\{(\{[^}]+\})", ISS).group(1)
    assert _UNINSTALL_KEY.endswith(f"{app_id}_is1")


def test_silent_update_restarts_the_app():
    assert "{param:RELAUNCH|0}" in ISS
    assert re.search(r"Flags:[^\n]*skipifnotsilent[^\n]*Check: RelaunchRequested", ISS)


@pytest.mark.parametrize("path", sorted((ROOT / ".github" / "workflows").glob("*.yml")), ids=lambda p: p.name)
def test_workflows_do_not_use_secrets_in_conditions(path):
    """GitHub rejects the whole file: the release workflow never ran."""
    bad = [line for line in path.read_text(encoding="utf-8").splitlines()
           if re.match(r"\s*(-\s*)?if:", line) and "secrets." in line]
    assert not bad


def test_release_pins_cover_every_runtime_requirement():
    def names(file):
        return {re.split(r"[\s<>=!\[;]", line, maxsplit=1)[0].lower()
                for line in (ROOT / file).read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith(("#", "-"))}
    assert names("requirements.txt") <= names("requirements-release.txt")
    for line in (ROOT / "requirements-release.txt").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            assert "==" in line, line
