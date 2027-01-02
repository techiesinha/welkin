"""
sensors — raw OS-level reads, split by sensor type.

    sensors/cpu.py      CPU temperature, frequency, load, throttle (sysfs + /proc)
    sensors/sdr.py      SDR dongle presence (sysfs VID:PID scan)
    sensors/system.py   Uptime, RAM, storage, file age, process presence (/proc + syscall)
    sensors/gps.py      GPS NMEA serial reader (GPGGA + GPRMC)
    sensors/network.py  IP addresses, WiFi AP, internet, mDNS, BLE connected devices
    sensors/services.py Systemd service active state and restart count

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
from app.os.sensors.system import (
    read_uptime_seconds,
    read_ram_info,
    read_storage_info,
    process_running,
    file_age_seconds,
    FILE_AGE_UNREADABLE,
    RamInfo,
    StorageInfo,
)
from app.os.sensors.gps    import GpsData, read_gps_data, read_gps_fix
from app.os.sensors.network import (
    read_network_interfaces,
    read_wifi_ap_ip,
    read_wifi_client_count,
    check_internet_reachable,
    read_mdns_name,
    read_ble_connected_devices,
)
from app.os.sensors.services import ServiceInfo, read_service_info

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
    "read_ram_info",
    "read_storage_info",
    "process_running",
    "file_age_seconds",
    "FILE_AGE_UNREADABLE",
    "RamInfo",
    "StorageInfo",
    "GpsData",
    "read_gps_data",
    "read_gps_fix",
    "read_network_interfaces",
    "read_wifi_ap_ip",
    "read_wifi_client_count",
    "check_internet_reachable",
    "read_mdns_name",
    "read_ble_connected_devices",
    "ServiceInfo",
    "read_service_info",
]
