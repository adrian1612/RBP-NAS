import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import sys


MODULE_PATH = Path(__file__).resolve().parents[2] / "installer" / "identity.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_installer_identity", MODULE_PATH)
identity_module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = identity_module
SPEC.loader.exec_module(identity_module)


def account(name="nasowner", uid=2345, gid=3456):
    return SimpleNamespace(pw_name=name, pw_uid=uid, pw_gid=gid)


def group(name="nasgroup", gid=3456):
    return SimpleNamespace(gr_name=name, gr_gid=gid)


def test_resolves_existing_account_real_uid_and_primary_group():
    identity = identity_module.resolve_service_identity(
        "nasowner",
        user_lookup=lambda name: account(name),
        group_lookup=lambda gid: group(gid=gid),
    )
    assert identity.username == "nasowner"
    assert identity.uid == 2345
    assert identity.gid == 3456
    assert identity.group_name == "nasgroup"


def test_missing_account_fails_without_creating_or_substituting():
    def missing(_):
        raise KeyError("missinguser")
    with pytest.raises(identity_module.IdentityError, match="does not exist"):
        identity_module.resolve_service_identity("missinguser", user_lookup=missing)


def test_root_account_is_rejected():
    with pytest.raises(identity_module.IdentityError, match="root or an invalid"):
        identity_module.resolve_service_identity(
            "root", user_lookup=lambda _: account("root", uid=0),
            group_lookup=lambda _: group("root", gid=0),
        )


def test_invalid_account_name_is_rejected_before_lookup():
    with pytest.raises(identity_module.IdentityError, match="invalid"):
        identity_module.resolve_service_identity("../admin", user_lookup=lambda _: pytest.fail("lookup must not run"))


def test_missing_primary_group_fails_closed():
    with pytest.raises(identity_module.IdentityError, match="primary group"):
        identity_module.resolve_service_identity(
            "nasowner", user_lookup=lambda _: account(),
            group_lookup=lambda _: (_ for _ in ()).throw(KeyError(3456)),
        )


def test_renders_systemd_template_with_validated_user_group_and_path():
    identity = identity_module.ServiceIdentity("nasowner", 2345, 3456, "nasgroup")
    template = (MODULE_PATH.parents[1] / "deploy/rbp-nas.service.in").read_text(encoding="utf-8")
    rendered = identity_module.render_systemd_unit(template, identity, "/opt/rbp-nas")
    assert "User=nasowner" in rendered
    assert "Group=nasgroup" in rendered
    assert "WorkingDirectory=/opt/rbp-nas/backend" in rendered
    assert "ExecStart=/opt/rbp-nas/backend/.venv/bin/python /opt/rbp-nas/backend/run.py" in rendered
    assert "@NAS_" not in rendered


@pytest.mark.parametrize("path", ["relative/path", "/opt/../etc", "/opt/rbp nas", "/opt/rbp-nas/", "//opt/rbp-nas", "/"])
def test_rejects_unsafe_application_directories(path):
    with pytest.raises(identity_module.IdentityError):
        identity_module.validate_app_dir(path)


def test_identity_config_contains_only_username_not_numeric_ids():
    identity = identity_module.ServiceIdentity("nasowner", 2345, 3456, "nasgroup")
    assert identity_module.render_identity_config(identity) == '{"username":"nasowner"}\n'

def test_renderer_rejects_unvalidated_identity_object():
    unsafe = identity_module.ServiceIdentity("bad user", 2345, 3456, "nasgroup")
    with pytest.raises(identity_module.IdentityError, match="account name"):
        identity_module.render_identity_config(unsafe)
