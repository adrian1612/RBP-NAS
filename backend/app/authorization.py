"""Centralized application-level capability policy.

This is authorization inside RBP-NAS, distinct from Linux/sudo authorization.
Only the existing single administrator is provisioned today; other profiles are
defined for future multi-user support and cannot currently be assigned through
a public account-management API.
"""
from functools import wraps

from flask import jsonify, session


ROLE_PERMISSIONS = {
    "administrator": frozenset({
        "system.read",
        "storage.read",
        "storage.register",
        "storage.mount",
        "storage.unmount",
        "storage.roles.read",
        "storage.roles.manage",
        "shares.manage",
        "integrations.read",
        "archive.manage",
        "session.end",
        "system.configure",
        "users.manage",
        "security.manage",
        "software.manage",
        "backup.restore",
    }),
    "operator": frozenset({
        "system.read",
        "storage.read",
        "storage.register",
        "storage.mount",
        "storage.unmount",
        "storage.roles.read",
        "storage.roles.manage",
        "shares.manage",
        "integrations.read",
        "session.end",
    }),
    "read-only": frozenset({
        "system.read",
        "storage.read",
        "storage.roles.read",
        "integrations.read",
        "session.end",
    }),
}


def role_for_session():
    """Return a validated session role; preserve pre-role single-admin sessions."""
    if not session.get("authenticated"):
        return None
    if "role" not in session:
        # Existing signed sessions predate the role claim and represent the
        # only supported account: the NAS administrator.
        return "administrator"
    role = session.get("role")
    return role if isinstance(role, str) and role in ROLE_PERMISSIONS else None


def permissions_for_role(role):
    """Return immutable permissions; unknown roles have no permissions."""
    return ROLE_PERMISSIONS.get(role, frozenset())


def permission_required(capability):
    """Enforce a named capability at the API boundary, never in the UI alone."""
    if not isinstance(capability, str) or not capability:
        raise ValueError("A non-empty capability identifier is required.")

    def decorate(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("authenticated"):
                return jsonify({"error": "Authentication required."}), 401
            role = role_for_session()
            if capability not in permissions_for_role(role):
                return jsonify({
                    "error": "You do not have permission to perform this operation.",
                    "required_permission": capability,
                }), 403
            return view(*args, **kwargs)
        return wrapped
    return decorate
