"""Build a minimal deployment archive from a CI-built frontend and source tree."""
import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path


PACKAGE_ROOT = "rbp-nas"
REQUIRED_PATHS = (
    "backend/app",
    "backend/run.py",
    "backend/requirements.txt",
    "backend/helpers/rbp-nas-storage",
    "backend/helpers/rbp-nas-samba",
    "deploy/rbp-nas.service.in",
    "deploy/rbp-nas-archive.service.in",
    "deploy/rbp-nas-archive.timer.in",
    "frontend/dist",
    "docs",
    "installer",
    "README.md",
)
EXCLUDED_PARTS = {".git", ".venv", "node_modules", "__pycache__", "tests", ".pytest_cache"}


class PackageError(RuntimeError):
    pass


def iter_package_files(root):
    for relative in REQUIRED_PATHS:
        source = root / relative
        if not source.exists():
            raise PackageError(f"Required deployment input is missing: {relative}")
        paths = [source] if source.is_file() else sorted(source.rglob("*"))
        for path in paths:
            if any(part in EXCLUDED_PARTS for part in path.parts):
                continue
            if path.is_symlink():
                raise PackageError(f"Symbolic links are not allowed in deployment packages: {path.relative_to(root)}")
            if path.is_file():
                yield path, Path(PACKAGE_ROOT) / path.relative_to(root)


def create_package(root, output, commit_sha):
    root = Path(root).resolve()
    output = Path(output).resolve()
    if commit_sha != "working-tree" and not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise PackageError("Commit SHA must be a full 40-character hexadecimal Git SHA.")
    try:
        package_version = json.loads((root / "frontend/package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise PackageError("Unable to determine the RBP-NAS package version.") from exc

    files = list(iter_package_files(root))
    if not any(str(archive).endswith("/frontend/dist/index.html") for _, archive in files):
        raise PackageError("The built frontend index.html is missing; run the frontend production build first.")

    output.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "product": "RBP-NAS",
        "package_version": package_version,
        "commit": commit_sha,
        "manifest_version": 1,
    }
    with tarfile.open(output, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for source, archive_path in files:
            archive.add(source, arcname=str(archive_path), recursive=False)
        import io
        encoded = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        info = tarfile.TarInfo(f"{PACKAGE_ROOT}/manifest.json")
        info.size = len(encoded)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(encoded))

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    checksum = output.with_name(output.name + ".sha256")
    checksum.write_text(f"{digest}  {output.name}\n", encoding="ascii")
    return output, checksum, digest


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build a minimal RBP-NAS deployment archive.")
    parser.add_argument("--output", required=True, help="Output .tar.gz path.")
    parser.add_argument("--commit", default="working-tree", help="Full Git commit SHA.")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="Repository root.")
    args = parser.parse_args(argv)
    try:
        output, checksum, digest = create_package(args.root, args.output, args.commit)
    except PackageError as exc:
        parser.error(str(exc))
    print(f"Deployment package: {output}")
    print(f"SHA-256: {digest}")
    print(f"Checksum file: {checksum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
