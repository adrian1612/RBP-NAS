import importlib.machinery
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]


def load_helper(name):
    path = ROOT / "helpers" / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_") + "_identity_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TrustedConfig:
    def __init__(self, username, *, uid=0, mode=0o100640):
        self.username = username
        self.metadata = SimpleNamespace(st_uid=uid, st_mode=mode)

    def is_symlink(self):
        return False

    def stat(self):
        return self.metadata

    def read_text(self, encoding):
        return json.dumps({"username": self.username})


def test_storage_helper_resolves_real_non_1000_uid_and_primary_gid(monkeypatch):
    import pwd

    module = load_helper("rbp-nas-storage")
    monkeypatch.setattr(module, "IDENTITY_CONFIG", TrustedConfig("nasowner"))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=2345, pw_gid=3456))
    assert module.service_identity() == ("nasowner", 2345, 3456)


def test_storage_helper_uses_resolved_identity_for_ntfs_mount(monkeypatch, tmp_path):
    module = load_helper("rbp-nas-storage")
    target = tmp_path / "USB"
    commands = []
    monkeypatch.setattr(module, "inventory", lambda: ({}, []))
    monkeypatch.setattr(module, "safe_target", lambda: target)
    monkeypatch.setattr(module, "service_identity", lambda: ("nasowner", 2345, 3456))
    monkeypatch.setattr(module, "host_run", lambda command: commands.append(command))
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module, "UUID", "a1b2-c3d4", raising=False)
    monkeypatch.setattr(module, "FS", "ntfs", raising=False)
    monkeypatch.setattr(module, "NAME", "USB", raising=False)

    module.mount()

    mount_command = next(command for command in commands if command[0] == "mount")
    assert any("uid=2345,gid=3456,umask=0022" in argument for argument in mount_command)
    assert "uid=1000" not in " ".join(mount_command)


def test_samba_helper_uses_configured_existing_linux_account(monkeypatch):
    import pwd

    module = load_helper("rbp-nas-samba")
    monkeypatch.setattr(module, "IDENTITY_CONFIG", TrustedConfig("nasowner"))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=2345, pw_gid=3456))
    assert module.service_username() == "nasowner"
    rendered = module.render_share("a1b2-c3d4", "USB", "/mnt/rbp-nas/USB", "nasowner")
    assert "valid users = nasowner" in rendered
    assert "valid users = admin" not in rendered


def test_helpers_reject_untrusted_identity_config(monkeypatch):
    module = load_helper("rbp-nas-storage")
    monkeypatch.setattr(module, "IDENTITY_CONFIG", TrustedConfig("nasowner", mode=0o100666))
    try:
        module.service_identity()
    except module.Refusal as exc:
        assert "root-owned" in str(exc)
    else:
        raise AssertionError("Writable identity configuration must be rejected")


def test_helpers_reject_missing_selected_account(monkeypatch):
    import pwd

    module = load_helper("rbp-nas-storage")
    monkeypatch.setattr(module, "IDENTITY_CONFIG", TrustedConfig("missinguser"))
    def missing(_):
        raise KeyError("missinguser")
    monkeypatch.setattr(pwd, "getpwnam", missing)
    try:
        module.service_identity()
    except module.Refusal as exc:
        assert "does not exist" in str(exc)
    else:
        raise AssertionError("A missing account must fail closed")

def test_parameterized_systemd_template_leaves_account_and_path_for_installer():
    template = (ROOT.parent.parent / "deploy" / "rbp-nas.service.in").read_text(encoding="utf-8")
    assert "User=@NAS_USER@" in template
    assert "Group=@NAS_GROUP@" in template
    assert "WorkingDirectory=@NAS_APP_DIR@/backend" in template
    assert "ExecStart=@NAS_APP_DIR@/backend/.venv/bin/python @NAS_APP_DIR@/backend/run.py" in template
    assert "AF_NETLINK" in template
