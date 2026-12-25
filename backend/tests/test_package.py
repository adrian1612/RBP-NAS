import importlib.util
import json
import tarfile
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[2] / "installer" / "package.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_package", MODULE_PATH)
package_module = importlib.util.module_from_spec(SPEC)
import sys
sys.modules[SPEC.name] = package_module
SPEC.loader.exec_module(package_module)


def make_package_root(tmp_path):
    root = tmp_path / "repo"
    (root / "frontend/dist/assets").mkdir(parents=True)
    (root / "frontend/package.json").parent.mkdir(parents=True, exist_ok=True)
    (root / "frontend/package.json").write_text('{"version":"0.1.0"}', encoding="utf-8")
    (root / "frontend/dist/index.html").write_text("<html>built</html>", encoding="utf-8")
    (root / "frontend/dist/assets/app.js").write_text("console.log('built')", encoding="utf-8")
    files = [
        "backend/app/__init__.py",
        "backend/run.py",
        "backend/requirements.txt",
        "backend/helpers/rbp-nas-storage",
        "backend/helpers/rbp-nas-samba",
        "deploy/rbp-nas.service.in",
        "deploy/rbp-nas-archive.service.in",
        "deploy/rbp-nas-archive.timer.in",
        "docs/README.md",
        "installer/preflight.py",
        "installer/identity.py",
        "installer/package.py",
        "README.md",
    ]
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture", encoding="utf-8")
    return root


def test_builds_deployment_archive_with_manifest_and_checksum(tmp_path):
    root = make_package_root(tmp_path)
    output, checksum, digest = package_module.create_package(root, tmp_path / "out/rbp-nas.tar.gz", "a" * 40)
    assert output.is_file()
    assert checksum.is_file()
    assert digest in checksum.read_text(encoding="ascii")
    with tarfile.open(output, "r:gz") as archive:
        names = archive.getnames()
        assert "rbp-nas/frontend/dist/index.html" in names
        assert "rbp-nas/backend/requirements.txt" in names
        assert "rbp-nas/deploy/rbp-nas-archive.service.in" in names
        assert "rbp-nas/deploy/rbp-nas-archive.timer.in" in names
        manifest = json.load(archive.extractfile("rbp-nas/manifest.json"))
    assert manifest == {
        "product": "RBP-NAS",
        "package_version": "0.1.0",
        "commit": "a" * 40,
        "manifest_version": 1,
    }
    assert not any(".git" in name or "node_modules" in name or "/tests/" in name for name in names)


def test_package_refuses_missing_frontend_build(tmp_path):
    root = make_package_root(tmp_path)
    (root / "frontend/dist/index.html").unlink()
    with pytest.raises(package_module.PackageError, match="index.html"):
        package_module.create_package(root, tmp_path / "out.tar.gz", "a" * 40)


def test_package_refuses_missing_required_input(tmp_path):
    root = make_package_root(tmp_path)
    (root / "backend/helpers/rbp-nas-storage").unlink()
    with pytest.raises(package_module.PackageError, match="Required deployment input"):
        package_module.create_package(root, tmp_path / "out.tar.gz", "a" * 40)


def test_package_refuses_symlinked_input(tmp_path):
    root = make_package_root(tmp_path)
    target = root / "backend/app/__init__.py"
    target.unlink()
    target.symlink_to(root / "README.md")
    with pytest.raises(package_module.PackageError, match="Symbolic links"):
        package_module.create_package(root, tmp_path / "out.tar.gz", "a" * 40)


def test_package_validates_commit_sha(tmp_path):
    root = make_package_root(tmp_path)
    with pytest.raises(package_module.PackageError, match="Commit SHA"):
        package_module.create_package(root, tmp_path / "out.tar.gz", "main")
