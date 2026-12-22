"""Pure, side-effect-free installer identity validation and unit rendering."""
import grp
import json
import pwd
import re
from dataclasses import dataclass
from pathlib import PurePosixPath


DEFAULT_USERNAME = "admin"
DEFAULT_APP_DIR = "/opt/rbp-nas"
NAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
APP_DIR_PATTERN = re.compile(r"^/[A-Za-z0-9_./-]+$")


class IdentityError(ValueError):
    """Raised when an installer identity or path is unsafe or unavailable."""


@dataclass(frozen=True)
class ServiceIdentity:
    username: str
    uid: int
    gid: int
    group_name: str


def resolve_service_identity(username=DEFAULT_USERNAME, *, user_lookup=None, group_lookup=None):
    """Resolve an existing non-root account and its actual primary group."""
    if not isinstance(username, str) or not NAME_PATTERN.fullmatch(username):
        raise IdentityError("Linux account name is invalid.")
    user_lookup = user_lookup or pwd.getpwnam
    group_lookup = group_lookup or grp.getgrgid
    try:
        account = user_lookup(username)
    except KeyError as exc:
        raise IdentityError(f"Linux account '{username}' does not exist; create it explicitly before installation.") from exc
    if not isinstance(account.pw_name, str) or not NAME_PATTERN.fullmatch(account.pw_name):
        raise IdentityError("Resolved Linux account name is invalid.")
    if not isinstance(account.pw_uid, int) or account.pw_uid <= 0:
        raise IdentityError("The root or an invalid numeric account ID cannot run the RBP-NAS web service.")
    if not isinstance(account.pw_gid, int) or account.pw_gid < 0:
        raise IdentityError("Resolved primary group ID is invalid.")
    try:
        primary_group = group_lookup(account.pw_gid)
    except KeyError as exc:
        raise IdentityError("The selected account's primary group is missing.") from exc
    group_name = getattr(primary_group, "gr_name", None)
    if not isinstance(group_name, str) or not NAME_PATTERN.fullmatch(group_name):
        raise IdentityError("The selected account's primary group name is invalid.")
    return ServiceIdentity(
        username=account.pw_name,
        uid=account.pw_uid,
        gid=account.pw_gid,
        group_name=group_name,
    )


def validate_app_dir(app_dir=DEFAULT_APP_DIR):
    """Restrict installer-owned application paths to safe absolute system paths."""
    if not isinstance(app_dir, str) or not APP_DIR_PATTERN.fullmatch(app_dir):
        raise IdentityError("Application directory must be an absolute path using only letters, numbers, '.', '_' and '-'.")
    path = PurePosixPath(app_dir)
    if not path.is_absolute() or any(part in {".", ".."} for part in path.parts):
        raise IdentityError("Application directory must be normalized and must not contain traversal components.")
    if str(path) != app_dir or app_dir.startswith("//") or "//" in app_dir:
        raise IdentityError("Application directory must not contain duplicate or trailing separators.")
    if path == PurePosixPath("/"):
        raise IdentityError("Application directory cannot be the filesystem root.")
    return str(path)


def validate_identity(identity):
    if not isinstance(identity, ServiceIdentity):
        raise IdentityError("A validated service identity is required.")
    if not isinstance(identity.username, str) or not NAME_PATTERN.fullmatch(identity.username):
        raise IdentityError("Linux account name is invalid.")
    if not isinstance(identity.group_name, str) or not NAME_PATTERN.fullmatch(identity.group_name):
        raise IdentityError("Linux primary group name is invalid.")
    if not isinstance(identity.uid, int) or identity.uid <= 0 or not isinstance(identity.gid, int) or identity.gid < 0:
        raise IdentityError("Numeric account or group ID is invalid.")
    return identity


def render_systemd_unit(template, identity, app_dir=DEFAULT_APP_DIR):
    """Render the reviewed unit template without shell or systemd specifier injection."""
    validate_identity(identity)
    directory = validate_app_dir(app_dir)
    replacements = {
        "@NAS_USER@": identity.username,
        "@NAS_GROUP@": identity.group_name,
        "@NAS_APP_DIR@": directory,
    }
    rendered = template
    for token, value in replacements.items():
        count = rendered.count(token)
        if count != 1 and token != "@NAS_APP_DIR@":
            raise IdentityError(f"Systemd template must contain exactly one {token} placeholder.")
        if count < 1:
            raise IdentityError(f"Systemd template must contain {token} placeholder(s).")
        rendered = rendered.replace(token, value)
    if re.search(r"@[A-Z0-9_]+@", rendered):
        raise IdentityError("Systemd template contains an unresolved placeholder.")
    return rendered


def render_identity_config(identity):
    """Serialize only the validated username; helpers resolve numeric IDs locally."""
    if not isinstance(identity, ServiceIdentity):
        raise IdentityError("A validated service identity is required.")
    return json.dumps({"username": identity.username}, separators=(",", ":")) + "\n"
