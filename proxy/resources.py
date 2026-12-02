import os
from pathlib import Path


def sample_resource_usage() -> tuple[float, float]:
    """Sample host/container CPU % and memory % without external native dependencies."""
    cpu_pct = 0.0
    try:
        load_1m, _, _ = os.getloadavg()
        cores = max(1, os.cpu_count() or 1)
        cpu_pct = round(min(100.0, max(0.0, (load_1m / cores) * 100.0)), 2)
    except OSError:
        cpu_pct = 0.0

    mem_pct = 0.0
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            values: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = int(parts[1].strip().split()[0])
                    values[key] = val
            total = values.get("MemTotal", 0)
            available = values.get("MemAvailable", values.get("MemFree", 0))
            if total > 0:
                mem_pct = round(min(100.0, max(0.0, ((total - available) / total) * 100.0)), 2)
        except (OSError, ValueError):
            mem_pct = 0.0

    return cpu_pct, mem_pct
