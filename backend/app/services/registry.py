import json, os, re, tempfile
from datetime import datetime, timezone

class RegistryError(RuntimeError):
    pass

class RegistrationValidationError(ValueError):
    pass

class RegistrationConflict(ValueError):
    pass

NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,31}$")

def validate_friendly_name(value):
    if not isinstance(value, str):
        raise RegistrationValidationError("Enter a drive name.")
    name = value.strip()
    if not NAME_PATTERN.fullmatch(name) or name.endswith((".", " ")):
        raise RegistrationValidationError("Use 1–32 letters, numbers, spaces, dots, underscores or hyphens. Do not end with a dot.")
    return name

class DriveRegistry:
    """Persist friendly names and metadata only; never accesses a block device."""
    def __init__(self, path):
        self.path = os.fspath(path)

    def list(self):
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise RegistryError("Unable to read drive registrations") from exc
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise RegistryError("Drive registration file is invalid")
        return data

    def register(self, drive, friendly_name):
        name = validate_friendly_name(friendly_name)
        uuid = drive.get("uuid")
        if not isinstance(uuid, str) or not uuid.strip():
            raise RegistrationValidationError("This partition has no filesystem UUID.")
        existing = self.list()
        if any(item.get("uuid") == uuid for item in existing):
            raise RegistrationConflict("This partition is already registered.")
        if any(str(item.get("name", "")).casefold() == name.casefold() for item in existing):
            raise RegistrationConflict("That drive name is already in use.")
        record = {"uuid": uuid, "name": name, "filesystem": drive.get("filesystem"),
                  "label": drive.get("label"), "model": drive.get("model"),
                  "created_at": datetime.now(timezone.utc).isoformat()}
        directory = os.path.dirname(os.path.abspath(self.path))
        temp_path = None
        try:
            os.makedirs(directory, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory,
                    prefix=".rbp-nas-", suffix=".tmp", delete=False) as handle:
                temp_path = handle.name
                json.dump(existing + [record], handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        except OSError as exc:
            if temp_path and os.path.exists(temp_path):
                try: os.unlink(temp_path)
                except OSError: pass
            raise RegistryError("Unable to save drive registration") from exc
        return record
