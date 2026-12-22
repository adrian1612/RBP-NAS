import importlib.machinery
import importlib.util
import errno
from pathlib import Path
from types import SimpleNamespace


def load_helper(name, path):
    helper = Path(__file__).resolve().parents[1] / "helpers" / path
    loader = importlib.machinery.SourceFileLoader(name, str(helper))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_storage_unmount_path_validation_skips_stale_fuse_child_stat(tmp_path, monkeypatch):
    module = load_helper("stale_storage_helper", "rbp-nas-storage")
    root = tmp_path / "rbp-nas"
    root.mkdir()
    target = root / "Ultra"
    module.MOUNT_ROOT = root
    module.NAME = "Ultra"
    monkeypatch.setattr(module, "host_run", lambda command: SimpleNamespace(stdout=""))

    original = Path.is_symlink

    def stale_mount_is_symlink(self):
        if self == target:
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected", str(target))
        return original(self)

    monkeypatch.setattr(Path, "is_symlink", stale_mount_is_symlink)

    assert module.safe_target(check_target=False) == target


def test_samba_disconnect_path_validation_skips_stale_fuse_child_stat(tmp_path, monkeypatch):
    module = load_helper("stale_samba_helper", "rbp-nas-samba")
    root = tmp_path / "rbp-nas"
    root.mkdir()
    target = root / "Ultra"
    module.MOUNT_ROOT = root

    original = Path.is_symlink

    def stale_mount_is_symlink(self):
        if self == target:
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected", str(target))
        return original(self)

    monkeypatch.setattr(Path, "is_symlink", stale_mount_is_symlink)

    assert module.target_for("Ultra", check_target=False) == target


def test_samba_add_reports_stale_fuse_mount_without_changing_config(tmp_path, monkeypatch):
    module = load_helper("stale_samba_add_helper", "rbp-nas-samba")
    root = tmp_path / "rbp-nas"
    root.mkdir()
    target = root / "Ultra"
    module.MOUNT_ROOT = root
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module, "read_config", lambda: "[global]\\n")

    original = Path.is_symlink

    def stale_mount_is_symlink(self):
        if self == target:
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected", str(target))
        return original(self)

    monkeypatch.setattr(Path, "is_symlink", stale_mount_is_symlink)

    try:
        module.main(["add", "a1b2-c3d4", "Ultra"])
    except module.Refusal as exc:
        assert "stale or disconnected" in str(exc)
    else:
        raise AssertionError("A stale FUSE mount must not be shared")
