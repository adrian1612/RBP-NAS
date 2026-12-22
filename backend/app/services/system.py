"""Read-only, lightweight host metrics for the authenticated dashboard."""
import glob
import os
import shutil
import threading

_cpu_lock = threading.Lock()
_previous_cpu = None


def _read_cpu_counters(path="/proc/stat"):
    with open(path, "r", encoding="ascii") as handle:
        first_line = handle.readline().split()
    if not first_line or first_line[0] != "cpu" or len(first_line) < 5:
        raise ValueError("Invalid CPU statistics")
    values = [int(value) for value in first_line[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values[:8]), idle


def _cpu_usage():
    global _previous_cpu
    try:
        current = _read_cpu_counters()
    except (OSError, ValueError, IndexError):
        return None
    with _cpu_lock:
        previous = _previous_cpu
        _previous_cpu = current
    if previous is None:
        return None
    total_delta = current[0] - previous[0]
    idle_delta = current[1] - previous[1]
    if total_delta <= 0 or idle_delta < 0:
        return None
    return round(max(0.0, min(100.0, (1 - idle_delta / total_delta) * 100)), 1)


def _memory():
    values = {}
    try:
        with open("/proc/meminfo", "r", encoding="ascii") as handle:
            for line in handle:
                key, raw = line.split(":", 1)
                if key in {"MemTotal", "MemAvailable"}:
                    values[key] = int(raw.strip().split()[0]) * 1024
        total = values["MemTotal"]
        available = values["MemAvailable"]
        if total <= 0 or available < 0:
            return None
        used = max(0, total - available)
        return {"total_bytes": total, "used_bytes": used,
                "used_percent": round(used / total * 100, 1)}
    except (OSError, ValueError, KeyError, IndexError):
        return None


def _temperature():
    # Prefer a thermal zone explicitly named for the CPU; fall back safely.
    paths = glob.glob("/sys/class/thermal/thermal_zone*/temp")
    paths.sort(key=lambda path: (0 if "cpu" in os.path.basename(os.path.dirname(path)).lower() else 1, path))
    for path in paths:
        try:
            zone_type = os.path.join(os.path.dirname(path), "type")
            try:
                with open(zone_type, "r", encoding="ascii") as handle:
                    is_cpu = "cpu" in handle.read().strip().lower()
            except OSError:
                is_cpu = False
            with open(path, "r", encoding="ascii") as handle:
                raw = int(handle.read().strip())
            value = raw / 1000 if raw >= 1000 else float(raw)
            if -20 <= value <= 150:
                # CPU-labelled zones take precedence even if their path sorts later.
                if is_cpu:
                    return round(value, 1)
                fallback = round(value, 1)
                if len(paths) == 1:
                    return fallback
        except (OSError, ValueError):
            continue
    return None


def _uptime():
    try:
        with open("/proc/uptime", "r", encoding="ascii") as handle:
            seconds = float(handle.read().split()[0])
        return int(seconds) if seconds >= 0 else None
    except (OSError, ValueError, IndexError):
        return None


def collect_system_metrics():
    """Collect metrics without shell commands, elevated privileges, or disk writes."""
    cpu = _cpu_usage()
    memory = _memory()
    temperature = _temperature()
    uptime = _uptime()
    try:
        disk = shutil.disk_usage("/")
        disk_data = {"total_bytes": disk.total, "used_bytes": disk.used,
                     "used_percent": round(disk.used / disk.total * 100, 1) if disk.total else None}
    except OSError:
        disk_data = None
    try:
        load = [round(value, 2) for value in os.getloadavg()]
    except (OSError, AttributeError):
        load = None

    warnings = []
    if temperature is not None and temperature >= 80:
        warnings.append("CPU temperature is critical")
    elif temperature is not None and temperature >= 75:
        warnings.append("CPU temperature is high")
    if memory and memory["used_percent"] >= 90:
        warnings.append("Memory usage is high")
    if disk_data and disk_data["used_percent"] is not None and disk_data["used_percent"] >= 90:
        warnings.append("Root disk usage is high")

    available = memory is not None or temperature is not None or uptime is not None or disk_data is not None
    return {
        "status": "healthy" if available and not warnings else ("degraded" if warnings or not available else "unknown"),
        "cpu_percent": cpu,
        "temperature_c": temperature,
        "memory": memory,
        "root_disk": disk_data,
        "uptime_seconds": uptime,
        "load_average": load,
        "warnings": warnings,
    }
