from app.services import system


def test_cpu_usage_requires_two_samples_and_calculates_delta(monkeypatch):
    samples = iter([(100, 80), (200, 130)])
    monkeypatch.setattr(system, "_previous_cpu", None)
    monkeypatch.setattr(system, "_read_cpu_counters", lambda: next(samples))
    assert system._cpu_usage() is None
    assert system._cpu_usage() == 50.0


def test_cpu_usage_handles_counter_reset(monkeypatch):
    samples = iter([(200, 100), (100, 50)])
    monkeypatch.setattr(system, "_previous_cpu", None)
    monkeypatch.setattr(system, "_read_cpu_counters", lambda: next(samples))
    assert system._cpu_usage() is None
    assert system._cpu_usage() is None


def test_collect_metrics_reports_high_temperature_and_memory(monkeypatch):
    monkeypatch.setattr(system, "_cpu_usage", lambda: 25.0)
    monkeypatch.setattr(system, "_temperature", lambda: 81.2)
    monkeypatch.setattr(system, "_memory", lambda: {
        "total_bytes": 1000, "used_bytes": 950, "used_percent": 95.0
    })
    monkeypatch.setattr(system, "_uptime", lambda: 3600)
    monkeypatch.setattr(system.shutil, "disk_usage", lambda _: type(
        "Disk", (), {"total": 1000, "used": 500, "free": 500}
    )())
    monkeypatch.setattr(system.os, "getloadavg", lambda: (0.2, 0.3, 0.4))

    result = system.collect_system_metrics()
    assert result["status"] == "degraded"
    assert result["cpu_percent"] == 25.0
    assert result["temperature_c"] == 81.2
    assert result["memory"]["used_percent"] == 95.0
    assert result["root_disk"]["used_percent"] == 50.0
    assert result["uptime_seconds"] == 3600
    assert "CPU temperature is critical" in result["warnings"]
    assert "Memory usage is high" in result["warnings"]


def test_collect_metrics_degrades_when_all_sensors_unavailable(monkeypatch):
    monkeypatch.setattr(system, "_cpu_usage", lambda: None)
    monkeypatch.setattr(system, "_temperature", lambda: None)
    monkeypatch.setattr(system, "_memory", lambda: None)
    monkeypatch.setattr(system, "_uptime", lambda: None)
    monkeypatch.setattr(system.shutil, "disk_usage", lambda _: (_ for _ in ()).throw(OSError("unavailable")))
    monkeypatch.setattr(system.os, "getloadavg", lambda: (_ for _ in ()).throw(OSError("unavailable")))
    result = system.collect_system_metrics()
    assert result["status"] == "degraded"
    assert result["cpu_percent"] is None
    assert result["warnings"] == []


def test_temperature_prefers_cpu_thermal_zone(monkeypatch):
    from io import StringIO

    paths = [
        "/sys/class/thermal/thermal_zone0/temp",
        "/sys/class/thermal/thermal_zone1/temp",
    ]
    monkeypatch.setattr(system.glob, "glob", lambda _: paths)

    def fake_open(path, *args, **kwargs):
        values = {
            "/sys/class/thermal/thermal_zone0/type": "soc",
            "/sys/class/thermal/thermal_zone0/temp": "44000",
            "/sys/class/thermal/thermal_zone1/type": "cpu-thermal",
            "/sys/class/thermal/thermal_zone1/temp": "52000",
        }
        return StringIO(values[path])

    monkeypatch.setattr("builtins.open", fake_open)
    assert system._temperature() == 52.0


def test_temperature_falls_back_to_available_sensor(monkeypatch):
    from io import StringIO

    path = "/sys/class/thermal/thermal_zone0/temp"
    monkeypatch.setattr(system.glob, "glob", lambda _: [path])

    def fake_open(target, *args, **kwargs):
        values = {
            "/sys/class/thermal/thermal_zone0/type": "soc",
            path: "44000",
        }
        return StringIO(values[target])

    monkeypatch.setattr("builtins.open", fake_open)
    assert system._temperature() == 44.0
