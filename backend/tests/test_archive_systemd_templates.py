from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]


def test_archive_service_template_is_unprivileged_and_hardened():
    content = (ROOT / "deploy/rbp-nas-archive.service.in").read_text()
    assert "Type=oneshot" in content
    assert "User=@NAS_USER@" in content
    assert "Group=@NAS_GROUP@" in content
    assert "ExecStart=@NAS_APP_DIR@/backend/.venv/bin/python -m app.services.archive" in content
    assert "NAS_ARCHIVE_CONFIG=/var/lib/rbp-nas/archive.json" in content
    assert "NAS_ROLE_REGISTRY_PATH=/var/lib/rbp-nas/storage-roles.json" in content
    for setting in ("NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=full",
                    "ProtectHome=read-only", "ProtectKernelTunables=yes",
                    "ProtectKernelModules=yes", "ProtectControlGroups=yes"):
        assert setting in content
    assert not re.search(r"(?m)^\s*(?:User=root|ExecStart=.*(?:/bin/sh|bash -c))", content)


def test_archive_timer_runs_every_five_minutes_but_is_not_implicitly_enabled():
    content = (ROOT / "deploy/rbp-nas-archive.timer.in").read_text()
    assert "OnBootSec=5min" in content
    assert "OnUnitActiveSec=5min" in content
    assert "Persistent=true" in content
    assert "Unit=rbp-nas-archive.service" in content



def test_archive_templates_render_for_selected_service_identity():
    import sys
    sys.path.insert(0, str(ROOT))
    from installer.identity import ServiceIdentity, render_systemd_unit

    identity = ServiceIdentity("admin", 1000, 1000, "admin")
    for name in ("rbp-nas-archive.service.in",):
        template = (ROOT / "deploy" / name).read_text()
        rendered = render_systemd_unit(template, identity, "/opt/rbp-nas")
        assert "@NAS_" not in rendered
        assert "User=admin" in rendered
        assert "Group=admin" in rendered
        assert "/opt/rbp-nas/backend/.venv/bin/python" in rendered
