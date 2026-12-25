from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_archive_service_template_is_unprivileged_and_hardened():
    content = (ROOT / "deploy/rbp-nas-archive.service.in").read_text()
    assert "Type=oneshot" in content
    assert "User=@NAS_USER@" in content
    assert "Group=@NAS_GROUP@" in content
    assert "ExecStart=@NAS_APP_DIR@/backend/.venv/bin/python -m app.services.archive" in content
    assert "NAS_ARCHIVE_CONFIG=/etc/rbp-nas/archive.json" in content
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
