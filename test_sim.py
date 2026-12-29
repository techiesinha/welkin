"""
Simulation test harness — executes on Windows/Linux without hardware.
Tests all logic that does not require Bluetooth, GPS serial, PAM, or sysfs.
Hardware-dependent paths are tested by injecting mock sensor return values.
"""
import sys, os, json, pathlib, tempfile, traceback, importlib.util, platform
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "runtime"))

PASS, FAIL = [], []
ON_WINDOWS = platform.system() == "Windows"

def ok(name):   PASS.append(name); print(f"  PASS  {name}")
def fail(name, reason): FAIL.append(name); print(f"  FAIL  {name}: {reason}")
def skip(name, reason): print(f"  SKIP  {name}: {reason}")
def section(t): print(f"\n{'='*60}\n  {t}\n{'='*60}")

# ---------------------------------------------------------------------------
# 1. common.constants
# ---------------------------------------------------------------------------
section("common.constants")
try:
    from common import constants as cc
    assert cc.STATUS_LENGTH == 7
    assert cc.STATUS_ENCODING == "ascii"
    assert cc.TEXT_ENCODING == "utf-8"
    assert cc.GROUP_ADMIN == "admin"
    assert cc.GROUP_VIEWER == "viewer"
    ok("values correct")
except Exception as e:
    fail("import", e)

# ---------------------------------------------------------------------------
# 2. app.constants
# ---------------------------------------------------------------------------
section("app.constants — CPU bands, packet layout, alert sets")
try:
    from app import constants as ac
    assert ac.PACKET_LENGTH == 20
    assert ac.HEALTH_LENGTH == 13
    assert ac.HEALTH_LENGTH + ac.STATUS_LENGTH == ac.PACKET_LENGTH
    ok("packet layout: 13 + 7 == 20")
except Exception as e:
    fail("packet layout", e)

try:
    cases = [(-10,"L"),(0,"N"),(74,"N"),(75,"H"),(79,"H"),(80,"C"),(99,"C")]
    for temp, expected in cases:
        got = ac.cpu_code_for_temp(temp)
        assert got == expected, f"temp {temp}: expected {expected} got {got}"
    ok("cpu_code_for_temp: all 7 boundary cases")
except Exception as e:
    fail("cpu_code_for_temp", e)

try:
    assert ac.ALERT_TRIGGER_CPU == frozenset({"H", "C"})
    assert ac.ALERT_TRIGGER_BATTERY == frozenset({"0", "1"})
    assert len(ac.PACKET_ERROR) == 20
    assert ac.PACKET_ERROR[0:1] == b"!"
    assert len(ac.STATUS_FALLBACK) == 7
    ok("alert sets and error/fallback lengths")
except Exception as e:
    fail("alert sets / constants", e)

# ---------------------------------------------------------------------------
# 3. app.readers.status.read()
# ---------------------------------------------------------------------------
section("app.readers.status — read status file")
try:
    from app.readers import status as st

    with tempfile.TemporaryDirectory() as tmpdir:
        sf = pathlib.Path(tmpdir) / "status"

        # Valid 7-byte payload
        sf.write_bytes(b"142 287")
        assert st.read(sf) == b"142 287"
        ok("valid 7-byte file read correctly")

        # Missing file -> fallback
        sf.unlink()
        assert st.read(sf) == ac.STATUS_FALLBACK
        ok("missing file returns STATUS_FALLBACK (XXXXXXX)")

        # Wrong length -> fallback
        sf.write_bytes(b"short")
        assert st.read(sf) == ac.STATUS_FALLBACK
        ok("wrong length returns STATUS_FALLBACK")

        # Non-printable bytes -> fallback
        sf.write_bytes(b"\x00\x01\x02\x03\x04\x05\x06")
        assert st.read(sf) == ac.STATUS_FALLBACK
        ok("non-printable bytes return STATUS_FALLBACK")

        # Trailing newline stripped then valid
        sf.write_bytes(b"000 000\n")
        assert st.read(sf) == b"000 000"
        ok("trailing newline stripped before length check")
except Exception as e:
    fail("status.read", traceback.format_exc())

# ---------------------------------------------------------------------------
# 4. app.readers.health — _read_uptime with mock sensor
# ---------------------------------------------------------------------------
section("app.readers.health — _read_uptime via mock sensor")
try:
    from app.readers import health
    from app.os import sensors

    uptime_cases = [
        (0,          "00s"),
        (30,         "30s"),
        (59,         "59s"),
        (60,         "01m"),
        (3599,       "59m"),
        (3600,       "01h"),
        (86399,      "23h"),
        (86400,      "01d"),
        (604799,     "06d"),
        (604800,     "01W"),
        (2591999,    "04W"),
        (2592000,    "01M"),
        (31535999,   "12M"),
        (31536000,   "01Y"),
        (3153600000, "99Y"),  # very long uptime caps at 99Y
    ]
    for secs, expected in uptime_cases:
        with mock.patch.object(sensors, "read_uptime_seconds", return_value=float(secs)):
            snap = health._read_uptime()
            assert snap == expected, f"uptime({secs}s): expected '{expected}' got '{snap}'"
    ok(f"_read_uptime: {len(uptime_cases)} cases all correct")

    # Sensor returns None -> fallback
    with mock.patch.object(sensors, "read_uptime_seconds", return_value=None):
        snap = health._read_uptime()
        assert snap == "00s"
    ok("_read_uptime: sensor failure returns '00s'")
except Exception as e:
    fail("_read_uptime", traceback.format_exc())

# ---------------------------------------------------------------------------
# 5. app.readers.health — _compute_alert
# ---------------------------------------------------------------------------
section("app.readers.health — _compute_alert")
try:
    alert_cases = [
        # (radio, software, gps, battery, cpu, expected_alert)
        ("R", "S", "G", "F", "N", " "),   # all good
        ("r", "S", "G", "F", "N", "!"),   # radio down
        ("R", "s", "G", "F", "N", "!"),   # software down
        ("R", "S", "g", "F", "N", "!"),   # no GPS
        ("R", "S", "G", "0", "N", "!"),   # battery 0-9%
        ("R", "S", "G", "1", "N", "!"),   # battery 10-19%
        ("R", "S", "G", "2", "N", " "),   # battery 20-29% — not an alert
        ("R", "S", "G", "?", "N", " "),   # no battery sensor — not an alert
        ("R", "S", "G", "F", "H", "!"),   # CPU high
        ("R", "S", "G", "F", "C", "!"),   # CPU critical
        ("R", "S", "G", "F", "L", " "),   # CPU low — not an alert
        ("r", "s", "g", "0", "C", "!"),   # everything wrong
    ]
    for radio, sw, gps, bat, cpu, expected in alert_cases:
        got = health._compute_alert(radio, sw, gps, bat, cpu)
        assert got == expected, f"({radio},{sw},{gps},{bat},{cpu}): expected '{expected}' got '{got}'"
    ok(f"_compute_alert: {len(alert_cases)} cases all correct")
except Exception as e:
    fail("_compute_alert", traceback.format_exc())

# ---------------------------------------------------------------------------
# 6. app.readers.health — _check_software with mock sensor
# ---------------------------------------------------------------------------
section("app.readers.health — _check_software")
try:
    with tempfile.TemporaryDirectory() as tmpdir:
        stats = pathlib.Path(tmpdir) / "stats.json"
        stats.write_text("{}")

        # Process running, file fresh -> UP
        with mock.patch.object(sensors, "process_running", return_value=True), \
             mock.patch.object(sensors, "file_age_seconds", return_value=10.0):
            assert health._check_software("readsb", stats, 90) == "S"
        ok("_check_software: running + fresh -> S")

        # Process not running -> DOWN
        with mock.patch.object(sensors, "process_running", return_value=False):
            assert health._check_software("readsb", stats, 90) == "s"
        ok("_check_software: process not running -> s")

        # Process running but file stale
        with mock.patch.object(sensors, "process_running", return_value=True), \
             mock.patch.object(sensors, "file_age_seconds", return_value=91.0):
            assert health._check_software("readsb", stats, 90) == "s"
        ok("_check_software: running + stale file -> s")

        # Process running, file unreadable (inf age) -> DOWN
        with mock.patch.object(sensors, "process_running", return_value=True), \
             mock.patch.object(sensors, "file_age_seconds", return_value=float("inf")):
            assert health._check_software("readsb", stats, 90) == "s"
        ok("_check_software: running + unreadable file -> s")

        # Process running, file age None (clock behind mtime, Rule 15) -> UP
        with mock.patch.object(sensors, "process_running", return_value=True), \
             mock.patch.object(sensors, "file_age_seconds", return_value=None):
            assert health._check_software("readsb", stats, 90) == "S"
        ok("_check_software: clock behind mtime (Rule 15) -> S (conservative UP)")
except Exception as e:
    fail("_check_software", traceback.format_exc())

# ---------------------------------------------------------------------------
# 7. app.readers.health — full snapshot() with all sensors mocked
# ---------------------------------------------------------------------------
section("app.readers.health — snapshot() end-to-end with mock sensors")
try:
    # Build a minimal Config-like object
    with tempfile.TemporaryDirectory() as tmpdir:
        stats_file = pathlib.Path(tmpdir) / "stats.json"
        stats_file.write_text("{}")
        gps_device = pathlib.Path(tmpdir) / "ttyUSB0"

        cfg_mock = mock.MagicMock()
        cfg_mock.sdr_usb_id          = "0bda:2838"
        cfg_mock.decoder_process     = "readsb"
        cfg_mock.decoder_status_file = stats_file
        cfg_mock.decoder_status_max_age = 90

        # All-good case — 14h uptime (50400s: >= 3600, < 86400)
        with mock.patch.object(sensors, "usb_device_present",  return_value=True),  \
             mock.patch.object(sensors, "process_running",      return_value=True),  \
             mock.patch.object(sensors, "file_age_seconds",     return_value=10.0),  \
             mock.patch.object(sensors, "read_gps_fix",         return_value=True),  \
             mock.patch.object(sensors, "read_uptime_seconds",  return_value=50400.0), \
             mock.patch.object(sensors, "read_cpu_millidegrees",return_value=65000):
            snap = health.snapshot(cfg_mock)

        assert snap.radio    == "R", f"radio={snap.radio}"
        assert snap.software == "S", f"software={snap.software}"
        assert snap.gps      == "G", f"gps={snap.gps}"
        assert snap.battery  == "?", f"battery={snap.battery}"  # no sensor fitted
        assert snap.cpu      == "N", f"cpu={snap.cpu}"
        assert snap.uptime   == "14h", f"uptime={snap.uptime}"
        assert snap.alert    == " ", f"alert={snap.alert}"
        ok(f"snapshot all-good: radio={snap.radio} sw={snap.software} gps={snap.gps} bat={snap.battery} cpu={snap.cpu} uptime={snap.uptime} alert='{snap.alert}'")

        # CPU sensor failure -> reports C (conservative)
        with mock.patch.object(sensors, "usb_device_present",   return_value=True),  \
             mock.patch.object(sensors, "process_running",       return_value=True),  \
             mock.patch.object(sensors, "file_age_seconds",      return_value=10.0),  \
             mock.patch.object(sensors, "read_gps_fix",          return_value=True),  \
             mock.patch.object(sensors, "read_uptime_seconds",   return_value=3.0),   \
             mock.patch.object(sensors, "read_cpu_millidegrees", return_value=None):
            snap = health.snapshot(cfg_mock)
        assert snap.cpu == "C" and snap.alert == "!"
        ok("snapshot: CPU sensor failure -> C, alert !")

        # Everything down
        with mock.patch.object(sensors, "usb_device_present",   return_value=False), \
             mock.patch.object(sensors, "process_running",       return_value=False), \
             mock.patch.object(sensors, "read_gps_fix",          return_value=False), \
             mock.patch.object(sensors, "read_uptime_seconds",   return_value=3.0),   \
             mock.patch.object(sensors, "read_cpu_millidegrees", return_value=85000):
            snap = health.snapshot(cfg_mock)
        assert snap.radio == "r" and snap.software == "s" and snap.gps == "g"
        assert snap.cpu == "C" and snap.alert == "!"
        ok(f"snapshot all-fault: '{snap.alert}{snap.radio}{snap.software}{snap.gps}'")
except Exception as e:
    fail("health.snapshot", traceback.format_exc())

# ---------------------------------------------------------------------------
# 8. reader.read() — full 20-byte packet assembly with all sensors mocked
# ---------------------------------------------------------------------------
section("app.logic.reader — read() full packet with mock sensors and status file")
try:
    from app.logic import reader

    with tempfile.TemporaryDirectory() as tmpdir:
        stats_file = pathlib.Path(tmpdir) / "stats.json"
        stats_file.write_text("{}")
        status_file = pathlib.Path(tmpdir) / "status"
        status_file.write_bytes(b"142 287")

        cfg_mock = mock.MagicMock()
        cfg_mock.sdr_usb_id              = "0bda:2838"
        cfg_mock.decoder_process         = "readsb"
        cfg_mock.decoder_status_file     = stats_file
        cfg_mock.decoder_status_max_age  = 90
        cfg_mock.status_file             = status_file

        with mock.patch.object(sensors, "usb_device_present",   return_value=True),  \
             mock.patch.object(sensors, "process_running",       return_value=True),  \
             mock.patch.object(sensors, "file_age_seconds",      return_value=10.0),  \
             mock.patch.object(sensors, "read_gps_fix",          return_value=True),  \
             mock.patch.object(sensors, "read_uptime_seconds",   return_value=50400.0), \
             mock.patch.object(sensors, "read_cpu_millidegrees", return_value=65000):
            pkt = reader.read(cfg_mock)

        assert len(pkt) == 20, f"packet length {len(pkt)}"
        pkt_str = pkt.decode("ascii")
        assert pkt_str[0]   == " ", f"alert byte: '{pkt_str[0]}'"
        assert pkt_str[1]   == "R"
        assert pkt_str[2]   == "S"
        assert pkt_str[3]   == "G"
        assert pkt_str[4]   == " "
        assert pkt_str[5]   == "?", f"battery: '{pkt_str[5]}'"   # no sensor
        assert pkt_str[6]   == " "
        assert pkt_str[7]   == "N"
        assert pkt_str[8]   == " "
        assert pkt_str[9:12] == "14h"
        assert pkt_str[12]   == " "
        assert pkt_str[13:]  == "142 287"
        ok(f"read() 20-byte packet: '{pkt_str}'")

        # With missing status file -> XXXXXXX in bytes 14-20
        status_file.unlink()
        with mock.patch.object(sensors, "usb_device_present",   return_value=True),  \
             mock.patch.object(sensors, "process_running",       return_value=True),  \
             mock.patch.object(sensors, "file_age_seconds",      return_value=10.0),  \
             mock.patch.object(sensors, "read_gps_fix",          return_value=True),  \
             mock.patch.object(sensors, "read_uptime_seconds",   return_value=3.0),   \
             mock.patch.object(sensors, "read_cpu_millidegrees", return_value=65000):
            pkt2 = reader.read(cfg_mock)
        assert pkt2[13:] == b"XXXXXXX", f"fallback bytes: {pkt2[13:]}"
        ok("read(): missing status file -> XXXXXXX in bridge bytes")
except Exception as e:
    fail("reader.read()", traceback.format_exc())

# ---------------------------------------------------------------------------
# 9. NMEA checksum validation (pure logic, no hardware)
# ---------------------------------------------------------------------------
section("sensors — NMEA checksum validation")
try:
    from app.os.sensors import _nmea_checksum_valid

    # Valid GPGGA sentence with correct checksum
    valid = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
    assert _nmea_checksum_valid(valid) is True
    ok("valid GPGGA sentence accepted")

    # Corrupt checksum
    corrupt = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*FF"
    assert _nmea_checksum_valid(corrupt) is False
    ok("corrupt checksum rejected")

    # No checksum field
    no_cs = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"
    assert _nmea_checksum_valid(no_cs) is False
    ok("missing checksum field rejected")

    # Empty string
    assert _nmea_checksum_valid("") is False
    ok("empty string rejected")

    # Sentence not starting with $
    assert _nmea_checksum_valid("GPGGA,123519*47") is False
    ok("sentence without $ rejected")
except Exception as e:
    fail("NMEA checksum", traceback.format_exc())

# ---------------------------------------------------------------------------
# 10. bridge _format_payload and _read_stats capping chain
# ---------------------------------------------------------------------------
section("bridge — _format_payload + _read_stats overflow capping")
try:
    src = (ROOT / "bridge" / "adsb" / "bridge.py").read_text()
    lines = src.split("\n")
    cutoff = next(i for i, l in enumerate(lines) if l.startswith("def main("))
    partial_src = "\n".join(lines[:cutoff]).replace(
        "Path(__file__).resolve().parent",
        f"pathlib.Path(r'{ROOT / 'bridge' / 'adsb'}')"
    )
    ns = {"pathlib": pathlib, "sys": sys, "__name__": "bridge_adsb"}
    exec(compile(partial_src, "bridge.py", "exec"), ns)
    fmt = ns["_format_payload"]

    # _format_payload does NOT cap — capping is _read_stats' job
    # Verify that _write_status would catch an oversized payload
    payload_normal = fmt(142, 287)
    assert payload_normal == b"142 287" and len(payload_normal) == 7
    ok("_format_payload(142, 287) = b'142 287' (7 bytes)")

    payload_max = fmt(999, 999)
    assert payload_max == b"999 999" and len(payload_max) == 7
    ok("_format_payload(999, 999) = b'999 999' (7 bytes)")

    # _read_stats caps at 999 before calling _format_payload
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        json.dump({"last1h": {"aircraft": 5000, "max_distance": 2500000}}, f)
        tmp = f.name
    decoder = {"name":"mock","stats_file":tmp,"aircraft_field":["last1h","aircraft"],"distance_field":["last1h","max_distance"]}
    aircraft, range_km = ns["_read_stats"](decoder)
    assert aircraft == 999, f"expected 999 got {aircraft}"
    assert range_km == 999, f"expected 999 got {range_km}"
    os.unlink(tmp)
    ok("_read_stats caps aircraft=5000->999 and range=2500km->999")
except Exception as e:
    fail("bridge format/capping", traceback.format_exc())

# ---------------------------------------------------------------------------
# 11. bridge _atomic_write (skip on Windows — os.fdatasync not available)
# ---------------------------------------------------------------------------
section("bridge — _atomic_write")
if ON_WINDOWS:
    skip("_atomic_write", "os.fdatasync not available on Windows (Linux-only syscall)")
else:
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            sf = pathlib.Path(tmpdir) / "status"
            ns["_atomic_write"](sf, b"142 287")
            assert sf.read_bytes() == b"142 287"
            ns["_atomic_write"](sf, b"000 000")
            assert sf.read_bytes() == b"000 000"
            ok("_atomic_write: write and overwrite correct")
    except Exception as e:
        fail("_atomic_write", e)

# ---------------------------------------------------------------------------
# 12. manage-users.sh argument validation
# ---------------------------------------------------------------------------
section("manage-users.sh — argument validation")
import subprocess
try:
    for args, label in [
        (["add-admin"],            "add-admin no args"),
        (["add-admin", "a"],       "add-admin one arg"),
        (["add-viewer"],           "add-viewer no args"),
        (["remove"],               "remove no args"),
        (["badcmd"],               "unknown command"),
        (["disable"],              "disable no args"),
        (["enable"],               "enable no args"),
        (["reset-password"],       "reset-password no args"),
    ]:
        r = subprocess.run(
            ["bash", str(ROOT / "setup" / "script" / "manage-users.sh")] + args,
            capture_output=True, text=True
        )
        assert r.returncode != 0, f"expected non-zero for: {args}"
        ok(f"manage-users.sh {label}: exits non-zero")
except Exception as e:
    fail("manage-users.sh arg validation", e)

# ---------------------------------------------------------------------------
# 13. welkin-bridge CLI argument validation
# ---------------------------------------------------------------------------
section("welkin-bridge — CLI argument validation")
try:
    for args, label in [
        (["badcmd"],        "unknown command"),
        (["select"],        "select with no name"),
    ]:
        r = subprocess.run(
            ["bash", str(ROOT / "welkin-bridge")] + args,
            capture_output=True, text=True,
            env={**os.environ, "WELKIN_BRIDGE_BASE": str(ROOT / "bridge")}
        )
        assert r.returncode != 0, f"expected non-zero for: {args}"
        ok(f"welkin-bridge {label}: exits non-zero")
except Exception as e:
    fail("welkin-bridge arg validation", e)

# ---------------------------------------------------------------------------
# 14. Config JSON completeness and type checks
# ---------------------------------------------------------------------------
section("config.json — key presence and basic type checks")
try:
    cfg = json.load(open(ROOT / "runtime" / "config.json"))
    int_keys = ["decoder_status_max_age","max_ble_connections","ssh_port",
                "decoder_web_port","bt_cmd_timeout","bt_discoverable_timeout",
                "bt_pair_timeout","bt_trust_timeout","bt_connect_timeout",
                "nmcli_up_timeout","nmcli_down_timeout"]
    for k in int_keys:
        assert k in cfg and isinstance(cfg[k], int) and cfg[k] > 0, f"{k} missing or invalid"
    ok(f"runtime/config.json: {len(int_keys)} integer keys all positive")

    path_keys = ["decoder_status_file","gps_device","security_log","crash_log","run_dir"]
    for k in path_keys:
        assert k in cfg and cfg[k].startswith("/"), f"{k} not an absolute path"
    ok(f"runtime/config.json: {len(path_keys)} path keys all start with /")
except Exception as e:
    fail("runtime/config.json types", e)

# ---------------------------------------------------------------------------
# 15. postinst — key operations present
# ---------------------------------------------------------------------------
section("postinst — required operations")
try:
    postinst = (ROOT / "build-deb-package" / "debian" / "postinst").read_text()
    checks = [
        ("welkin-bridge user creation", "adduser"),
        ("service enable",              "systemctl enable welkin-bridge.service"),
        ("data dir creation",           "mkdir -p /opt/welkin/data"),
        ("status file creation",        "/opt/welkin/data/status"),
    ]
    for label, needle in checks:
        assert needle in postinst, f"'{needle}' not found"
        ok(f"postinst: {label} present")
except Exception as e:
    fail("postinst", e)

# ---------------------------------------------------------------------------
# 16. build-deb.sh — single source of truth for version
# ---------------------------------------------------------------------------
section("build-deb.sh — version written from common/config.json")
try:
    build_sh = (ROOT / "build-deb-package" / "build-deb.sh").read_text()
    assert "app_version" in build_sh
    assert 'sed -i' in build_sh
    assert "debian/control" in build_sh
    # Confirm no version-mismatch exit left in the script
    assert "version mismatch" not in build_sh
    ok("build-deb.sh: auto-writes version into debian/control from common/config.json")
except Exception as e:
    fail("build-deb.sh version SSOT", e)

# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------
print(f"\n{'='*60}")
print(f"  RESULTS: {len(PASS)} passed, {len(FAIL)} failed")
print('='*60)
if FAIL:
    print("\nFailed:")
    for f in FAIL: print(f"  - {f}")
    sys.exit(1)
else:
    print("\nAll tests passed.")
