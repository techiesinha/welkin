"""
sensors — raw OS-level reads, split by sensor type.

    sensors/cpu.py     CPU temperature, frequency, load, throttle (sysfs + /proc)
    sensors/sdr.py     SDR dongle presence (sysfs VID:PID scan)
    sensors/system.py  Uptime, file age, process presence (/proc)
    sensors/gps.py     GPS NMEA serial reader (GPGGA + GPRMC)

Re-exports everything so existing imports need no changes:
    from app.os import sensors          → sensors.read_cpu_millidegrees() etc.
    from app.os.sensors import GpsData  → works directly
"""

from app.os.sensors.cpu    import (
    read_cpu_millidegrees,
    read_cpu_freq_mhz,
    read_cpu_load_1min,
    read_cpu_throttle,
    CpuThrottle,
)
from app.os.sensors.sdr    import SdrInfo, read_sdr_info, sdr_connected
from app.os.sensors.system import read_uptime_seconds, process_running, file_age_seconds, FILE_AGE_UNREADABLE
from app.os.sensors.gps    import GpsData, read_gps_data, read_gps_fix

__all__ = [
    "read_cpu_millidegrees",
    "read_cpu_freq_mhz",
    "read_cpu_load_1min",
    "read_cpu_throttle",
    "CpuThrottle",
    "SdrInfo",
    "read_sdr_info",
    "sdr_connected",
    "read_uptime_seconds",
    "process_running",
    "file_age_seconds",
    "FILE_AGE_UNREADABLE",
    "GpsData",
    "read_gps_data",
    "read_gps_fix",
]
