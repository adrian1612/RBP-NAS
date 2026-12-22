"""Render the fixed, least-privilege sudoers policy for RBP-NAS helpers."""
import re


USERNAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

STORAGE_COMMANDS = (
    "/usr/local/libexec/rbp-nas-storage inventory",
    "/usr/local/libexec/rbp-nas-storage mount *",
    "/usr/local/libexec/rbp-nas-storage unmount *",
    "/usr/local/libexec/rbp-nas-storage role-mount *",
    "/usr/local/libexec/rbp-nas-storage role-unmount *",
)
SAMBA_COMMANDS = (
    "/usr/local/libexec/rbp-nas-samba add *",
    "/usr/local/libexec/rbp-nas-samba remove *",
    "/usr/local/libexec/rbp-nas-samba status *",
    "/usr/local/libexec/rbp-nas-samba disconnect *",
)


class SudoersPolicyError(ValueError):
    """Raised when a service identity cannot safely receive helper permissions."""


def render_sudoers_policy(username):
    """Allow only the two fixed helpers and their documented operations."""
    if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username) or username == "root":
        raise SudoersPolicyError("A valid non-root Linux account name is required.")
    storage = ", ".join(STORAGE_COMMANDS)
    samba = ", ".join(SAMBA_COMMANDS)
    return (
        "# RBP-NAS managed policy; do not add general command privileges.\n"
        f"Cmnd_Alias RBP_NAS_STORAGE = {storage}\n"
        f"Cmnd_Alias RBP_NAS_SAMBA = {samba}\n"
        f"{username} ALL=(root) NOPASSWD: RBP_NAS_STORAGE, RBP_NAS_SAMBA\n"
    )
