import importlib.util
import sys
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[2] / "installer" / "sudoers.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_installer_sudoers", MODULE_PATH)
sudoers = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sudoers
SPEC.loader.exec_module(sudoers)


def test_policy_grants_only_fixed_rbp_nas_helpers_and_operations():
    policy = sudoers.render_sudoers_policy("nasowner")
    assert "nasowner ALL=(root) NOPASSWD: RBP_NAS_STORAGE, RBP_NAS_SAMBA" in policy
    assert "/usr/local/libexec/rbp-nas-storage inventory" in policy
    assert "/usr/local/libexec/rbp-nas-storage mount *" in policy
    assert "/usr/local/libexec/rbp-nas-storage unmount *" in policy
    assert "/usr/local/libexec/rbp-nas-storage role-mount *" in policy
    assert "/usr/local/libexec/rbp-nas-storage role-unmount *" in policy
    for operation in ("add", "remove", "status", "disconnect"):
        assert f"/usr/local/libexec/rbp-nas-samba {operation} *" in policy
    assert "ALL=(ALL)" not in policy
    assert "/bin/sh" not in policy
    assert "systemctl" not in policy
    assert "apt" not in policy


@pytest.mark.parametrize("username", [
    "root", "", "../admin", "nas owner", "nasowner\nALL ALL=(ALL) NOPASSWD: ALL",
    "UPPERCASE", "user;ALL",
])
def test_policy_rejects_invalid_or_privilege_injection_account_names(username):
    with pytest.raises(sudoers.SudoersPolicyError):
        sudoers.render_sudoers_policy(username)


def test_policy_is_deterministic_and_ends_with_newline():
    first = sudoers.render_sudoers_policy("admin")
    assert first == sudoers.render_sudoers_policy("admin")
    assert first.endswith("\n")
    assert first.count("Cmnd_Alias") == 2
