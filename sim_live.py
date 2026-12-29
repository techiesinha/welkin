"""
Adversarial end-to-end simulation harness.
Runs against real Linux system interfaces in WSL.
Tests every boundary, corruption case, and failure mode.

Execute from project root:
    python3 sim_live.py
"""
import sys, os, pathlib, json, tempfile, time, stat, subprocess, fcntl, re
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "runtime"))

PASS, FAIL, SKIP = [], [], []

def ok(name, detail=""):
    PASS.append(name)
    print(f"  PASS  {name}" + (f"  [{detail}]" if detail else ""))

def fail(name, reason):
    FAIL.append(name)
    print(f"  FAIL  {name}: {reason}")

def skip(name, reason):
    SKIP.append(name)
    print(f"  SKIP  {name}: {reason}")

def section(t):
    print(f"\n{'='*60}\n  {t}\n{'='*60}")

# ============================================================
# A. sensors.py — real OS reads + adversarial inputs
# ============================================================

section("A1. sensors — /proc/uptime (real)")
try:
    from app.os.sensors import read_uptime_seconds
    v = read_uptime_seconds()
    assert isinstance(v, float) and v > 0, f"got {v}"
    ok("read_uptime_seconds() real value", f"{v:.1f}s = {v/3600:.2f}h")
except Exception as e:
    fail("read_uptime_seconds real", e)

section("A2. sensors — CPU temp (None expected in WSL, no thermal sysfs)")
try:
    from app.os.sensors import read_cpu_millidegrees
    v = read_cpu_millidegrees()
    assert v is None, f"expected None in WSL, got {v}"
    ok("read_cpu_millidegrees() -> None (no thermal sysfs in WSL)")
except Exception as e:
    fail("read_cpu_millidegrees", e)

section("A3. sensors — usb_device_present: real scan + malformed inputs")
try:
    from app.os.sensors import usb_device_present

    # No RTL-SDR attached
    assert usb_device_present("0bda:2838") is False
    ok("usb_device_present(0bda:2838) -> False (no hardware)")

    # Malformed: no colon
    assert usb_device_present("0bda2838") is False
    ok("usb_device_present(no colon) -> False")

    # Malformed: empty string
    assert usb_device_present("") is False
    ok("usb_device_present('') -> False")

    # Malformed: only colon
    assert usb_device_present(":") is False
    ok("usb_device_present(':') -> False")

    # Malformed: colon at start
    assert usb_device_present(":2838") is False
    ok("usb_device_present(':2838') -> False")

    # Malformed: colon at end
    assert usb_device_present("0bda:") is False
    ok("usb_device_present('0bda:') -> False")

    # Wildcard-style injection attempt
    assert usb_device_present("*:*") is False
    ok("usb_device_present('*:*') -> False (no injection)")
except Exception as e:
    import traceback; fail("usb_device_present", traceback.format_exc())

section("A4. sensors — process_running: real scan + edge cases")
try:
    from app.os.sensors import process_running

    # python3 is definitely running (we are it)
    assert process_running("python3") is True
    ok("process_running('python3') -> True")

    # Nonexistent
    assert process_running("zzz_no_such_proc_99") is False
    ok("process_running(nonexistent) -> False")

    # Empty string — must not crash or match anything
    r = process_running("")
    assert isinstance(r, bool)
    ok(f"process_running('') -> {r} (no crash)")

    # String longer than Linux /proc/comm 15-char truncation limit
    # A 16-char name can never match because comm truncates at 15 — must be False
    assert process_running("a" * 16) is False
    ok("process_running(16-char name) -> False (comm truncates at 15)")

    # Path traversal attempt in name — must not crash
    r2 = process_running("../../etc/passwd")
    assert isinstance(r2, bool)
    ok(f"process_running(path traversal) -> {r2} (no crash)")
except Exception as e:
    import traceback; fail("process_running", traceback.format_exc())

section("A5. sensors — file_age_seconds: real filesystem + adversarial cases")
try:
    from app.os.sensors import file_age_seconds, FILE_AGE_UNREADABLE
    import time as _time

    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)

        # Fresh file — age near zero
        f = td / "fresh"
        f.write_bytes(b"x")
        age = file_age_seconds(f)
        assert age is not None and 0 <= age < 2.0, f"expected ~0, got {age}"
        ok("file_age_seconds(fresh file)", f"{age:.4f}s")

        # Missing file -> FILE_AGE_UNREADABLE (inf)
        missing = td / "gone"
        v = file_age_seconds(missing)
        assert v == FILE_AGE_UNREADABLE
        ok("file_age_seconds(missing) -> inf")

        # Unreadable file (chmod 000)
        locked = td / "locked"
        locked.write_bytes(b"x")
        os.chmod(str(locked), 0o000)
        v2 = file_age_seconds(locked)
        # May be 0 (root can still stat), or inf — must not crash
        assert isinstance(v2, (float, type(None)))
        os.chmod(str(locked), 0o644)
        ok(f"file_age_seconds(chmod 000) -> {v2} (no crash)")

        # Future mtime (simulate Rule 15 clock-behind scenario)
        future = td / "future"
        future.write_bytes(b"x")
        future_time = _time.time() + 3600
        os.utime(str(future), (future_time, future_time))
        v3 = file_age_seconds(future)
        assert v3 is None, f"expected None for future mtime, got {v3}"
        ok("file_age_seconds(future mtime) -> None (Rule 15 indeterminate)")

        # Directory (not a file) — must not crash
        d = td / "subdir"
        d.mkdir()
        v4 = file_age_seconds(d)
        assert v4 is not None and v4 >= 0
        ok(f"file_age_seconds(directory) -> {v4:.4f}s (no crash)")
except Exception as e:
    import traceback; fail("file_age_seconds", traceback.format_exc())

section("A6. sensors — _nmea_checksum_valid: exhaustive edge cases")
try:
    from app.os.sensors import _nmea_checksum_valid

    # Valid GPGGA
    assert _nmea_checksum_valid("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    ok("valid GPGGA -> True")

    # Corrupt checksum (last hex digit wrong)
    assert not _nmea_checksum_valid("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*48")
    ok("corrupt checksum FF->48 -> False")

    # No checksum delimiter
    assert not _nmea_checksum_valid("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
    ok("no '*' delimiter -> False")

    # Empty string
    assert not _nmea_checksum_valid("")
    ok("empty string -> False")

    # No leading '$'
    assert not _nmea_checksum_valid("GPGGA,123519*47")
    ok("no leading '$' -> False")

    # Only '$*XX' — empty payload XOR = 0 = 0x00 → valid checksum → True
    assert _nmea_checksum_valid("$*00")
    ok("'$*00' (empty payload, XOR=0=0x00) -> True (valid checksum)")

    # Checksum field too short (1 hex digit instead of 2)
    assert not _nmea_checksum_valid("$GPGGA,test*4")
    ok("1-digit checksum -> False")

    # Non-hex chars in checksum
    assert not _nmea_checksum_valid("$GPGGA,123519*GG")
    ok("non-hex checksum 'GG' -> False")

    # Very long sentence (over 82-char spec max) — must not crash
    long_body = "A" * 200
    xor_val = 0
    for c in long_body: xor_val ^= ord(c)
    long_sent = f"${long_body}*{xor_val:02X}"
    r = _nmea_checksum_valid(long_sent)
    assert isinstance(r, bool)
    ok(f"oversized sentence (200 chars) -> {r} (no crash)")

    # Null bytes in sentence — must not crash
    r2 = _nmea_checksum_valid("$GP\x00GGA*FF")
    assert isinstance(r2, bool)
    ok(f"null byte in sentence -> {r2} (no crash)")
except Exception as e:
    import traceback; fail("_nmea_checksum_valid", traceback.format_exc())

# ============================================================
# B. status.py — adversarial file contents
# ============================================================

section("B. status.read() — every failure path and boundary")
try:
    from app.readers import status as _st
    from app.constants import STATUS_FALLBACK

    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)
        sf = td / "status"

        def r(content: bytes) -> bytes:
            sf.write_bytes(content)
            return _st.read(sf)

        # Exact 7 printable bytes — must pass
        assert r(b"142 287") == b"142 287"
        ok("status: exact valid 7 bytes -> returned as-is")

        # 7 spaces (all printable) — valid
        assert r(b"       ") == b"       "
        ok("status: 7 spaces -> valid (all printable)")

        # Trailing LF stripped -> valid
        assert r(b"142 287\n") == b"142 287"
        ok("status: 7 bytes + LF -> strip -> valid")

        # Trailing CRLF stripped -> valid
        assert r(b"142 287\r\n") == b"142 287"
        ok("status: 7 bytes + CRLF -> strip -> valid")

        # 6 bytes (one short) -> fallback
        assert r(b"12 287") == STATUS_FALLBACK
        ok("status: 6 bytes -> FALLBACK")

        # 8 bytes (one over) -> fallback
        assert r(b"1142 287") == STATUS_FALLBACK
        ok("status: 8 bytes -> FALLBACK")

        # Empty file -> fallback
        assert r(b"") == STATUS_FALLBACK
        ok("status: empty file -> FALLBACK")

        # 7 null bytes -> non-printable -> fallback
        assert r(b"\x00" * 7) == STATUS_FALLBACK
        ok("status: 7 null bytes -> FALLBACK")

        # 7 bytes of 0x1F (US control char, below 0x20) -> fallback
        assert r(b"\x1f" * 7) == STATUS_FALLBACK
        ok("status: 7 x 0x1F (US) -> FALLBACK")

        # 7 bytes of 0x7F (DEL, above 0x7E) -> fallback
        assert r(b"\x7f" * 7) == STATUS_FALLBACK
        ok("status: 7 x 0x7F (DEL) -> FALLBACK")

        # 6 printable + 1 non-printable in middle -> fallback
        assert r(b"142\x00287") == STATUS_FALLBACK
        ok("status: null byte in middle -> FALLBACK")

        # 6 printable + 1 non-printable at end -> fallback
        assert r(b"142 28\x01") == STATUS_FALLBACK
        ok("status: non-printable at byte 7 -> FALLBACK")

        # 7 bytes of 0x7E ('~', last printable) -> valid
        assert r(b"\x7e" * 7) == b"\x7e" * 7
        ok("status: 7 x 0x7E ('~') -> valid (boundary printable)")

        # 7 bytes of 0x20 (' ', first printable) -> valid (all spaces — already tested above)

        # Very large file (100 KB) -> wrong length -> fallback
        assert r(b"X" * 102400) == STATUS_FALLBACK
        ok("status: 100KB file -> FALLBACK")

        # Missing file -> fallback
        sf.unlink()
        assert _st.read(sf) == STATUS_FALLBACK
        ok("status: missing file -> FALLBACK")

        # Unreadable file (chmod 000) -> fallback
        sf.write_bytes(b"142 287")
        os.chmod(str(sf), 0o000)
        result = _st.read(sf)
        os.chmod(str(sf), 0o644)
        # On Linux as non-root, should be fallback; root would read it
        ok(f"status: chmod 000 -> {result} (no crash)")

        # Symlink to missing target -> fallback
        link = td / "link_to_missing"
        link.symlink_to(td / "nonexistent_target")
        assert _st.read(link) == STATUS_FALLBACK
        ok("status: symlink to missing -> FALLBACK")
except Exception as e:
    import traceback; fail("status.read()", traceback.format_exc())

# ============================================================
# C. health.py — all _compute_alert combinations + uptime bands
# ============================================================

section("C1. health — _compute_alert exhaustive")
try:
    from app.readers.health import _compute_alert
    from app import constants as ac

    # Every combination that should trigger alert
    trigger_cases = [
        ("r","S","G","F","N", "radio down"),
        ("R","s","G","F","N", "software down"),
        ("R","S","g","F","N", "GPS no fix"),
        ("R","S","G","0","N", "battery 0-9%"),
        ("R","S","G","1","N", "battery 10-19%"),
        ("R","S","G","F","H", "CPU high"),
        ("R","S","G","F","C", "CPU critical"),
        ("r","s","g","0","C", "everything wrong"),
    ]
    for radio,sw,gps,bat,cpu,label in trigger_cases:
        got = _compute_alert(radio,sw,gps,bat,cpu)
        assert got == "!", f"({label}): expected '!' got '{got}'"
    ok(f"_compute_alert: {len(trigger_cases)} alert-triggering combos -> '!'")

    # Every combination that must NOT trigger alert
    ok_cases = [
        ("R","S","G","F","N", "all good"),
        ("R","S","G","?","N", "no battery sensor"),
        ("R","S","G","2","N", "battery 20% not an alert"),
        ("R","S","G","9","N", "battery 90% not an alert"),
        ("R","S","G","F","L", "CPU low not an alert"),
        ("R","S","G","F","N", "CPU normal not an alert"),
    ]
    for radio,sw,gps,bat,cpu,label in ok_cases:
        got = _compute_alert(radio,sw,gps,bat,cpu)
        assert got == " ", f"({label}): expected ' ' got '{got}'"
    ok(f"_compute_alert: {len(ok_cases)} non-alert combos -> ' '")
except Exception as e:
    import traceback; fail("_compute_alert", traceback.format_exc())

section("C2. health — _read_uptime: every band boundary (real sensor mocked)")
try:
    from app.readers.health import _read_uptime
    from app.os import sensors as _sens

    cases = [
        (0,          "00s", "zero"),
        (1,          "01s", "1 second"),
        (59,         "59s", "59s = last second"),
        (60,         "01m", "60s = first minute"),
        (3599,       "59m", "3599s = last minute"),
        (3600,       "01h", "3600s = first hour"),
        (86399,      "23h", "86399s = last hour"),
        (86400,      "01d", "86400s = first day"),
        (604799,     "06d", "604799s = last day"),
        (604800,     "01W", "604800s = first week"),
        (2591999,    "04W", "2591999s = last week"),
        (2592000,    "01M", "2592000s = first month"),
        (31535999,   "12M", "31535999s = last month"),
        (31536000,   "01Y", "31536000s = first year"),
        (315360000,  "10Y", "10 years"),
        (3153600000, "99Y", "100 years -> capped at 99Y"),
        (99999999999,"99Y", "absurdly long -> still 99Y"),
        (-1,         "00s", "negative input clamped to 0"),
    ]
    for secs, expected, label in cases:
        with mock.patch.object(_sens, "read_uptime_seconds", return_value=float(secs)):
            got = _read_uptime()
        assert got == expected, f"uptime({secs}s={label}): expected '{expected}' got '{got}'"
        assert len(got) == 3, f"length != 3: '{got}'"
    ok(f"_read_uptime: {len(cases)} cases correct + always 3 chars")

    # Sensor failure -> fallback '00s'
    with mock.patch.object(_sens, "read_uptime_seconds", return_value=None):
        got = _read_uptime()
    assert got == "00s" and len(got) == 3
    ok("_read_uptime: sensor None -> '00s'")
except Exception as e:
    import traceback; fail("_read_uptime", traceback.format_exc())

section("C3. health — cpu_code_for_temp: boundary attacks")
try:
    from app.constants import cpu_code_for_temp

    cases = [
        (-274, "L", "below absolute zero (physically impossible)"),
        (-273, "L", "absolute zero"),
        (-1,   "L", "sub-zero"),
        (0,    "N", "exactly 0 C (boundary N/L)"),
        (1,    "N", "1 C"),
        (74,   "N", "74 C (top of normal)"),
        (75,   "H", "75 C (bottom of high)"),
        (79,   "H", "79 C (top of high)"),
        (80,   "C", "80 C (bottom of critical)"),
        (100,  "C", "100 C"),
        (10000,"C", "absurdly high temp"),
    ]
    for temp, expected, label in cases:
        got = cpu_code_for_temp(temp)
        assert got == expected, f"temp {temp}°C ({label}): expected '{expected}' got '{got}'"
    ok(f"cpu_code_for_temp: {len(cases)} boundary cases correct")
except Exception as e:
    import traceback; fail("cpu_code_for_temp", traceback.format_exc())

# ============================================================
# D. reader.py — 20-byte packet assembly, every fault combination
# ============================================================

section("D. reader.read() — packet integrity under all fault combinations")
try:
    from app.logic import reader
    from app.os import sensors as _sens
    from app import constants as ac

    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)
        stats_file  = td / "stats.json"
        status_file = td / "status"
        stats_file.write_text("{}")

        cfg = mock.MagicMock()
        cfg.sdr_usb_id              = "0bda:2838"
        cfg.decoder_process         = "readsb"
        cfg.decoder_status_file     = stats_file
        cfg.decoder_status_max_age  = 90
        cfg.status_file             = status_file

        def build_packet(radio=True, sw=True, gps=True, cpu=55000,
                         uptime=50400.0, file_age=5.0, payload=b"142 287"):
            status_file.write_bytes(payload)
            with mock.patch.object(_sens, "usb_device_present",   return_value=radio), \
                 mock.patch.object(_sens, "process_running",       return_value=sw),    \
                 mock.patch.object(_sens, "file_age_seconds",      return_value=file_age), \
                 mock.patch.object(_sens, "read_gps_fix",          return_value=gps),   \
                 mock.patch.object(_sens, "read_uptime_seconds",   return_value=uptime), \
                 mock.patch.object(_sens, "read_cpu_millidegrees", return_value=cpu):
                return reader.read(cfg)

        scenarios = [
            (dict(),                                          " RSG ? N 14h 142 287", "all good"),
            (dict(radio=False),                               "!rSG ? N 14h 142 287", "radio down"),
            (dict(sw=False),                                  "!RsG ? N 14h 142 287", "software down (GPS still checked independently)"),
            (dict(gps=False),                                 "!RSg ? N 14h 142 287", "GPS no fix"),
            (dict(cpu=80000),                                 "!RSG ? C 14h 142 287", "CPU critical"),
            (dict(cpu=75000),                                 "!RSG ? H 14h 142 287", "CPU high"),
            (dict(cpu=0),                                     " RSG ? N 14h 142 287", "CPU 0°C = normal"),
            (dict(cpu=-1000),                                 " RSG ? L 14h 142 287", "CPU sub-zero = low"),
            (dict(cpu=None),                                  "!RSG ? C 14h 142 287", "CPU sensor fail -> C"),
            (dict(radio=False,sw=False,gps=False,cpu=85000),  "!rsg ? C 14h 142 287", "everything wrong"),
            (dict(uptime=3.0),                                " RSG ? N 03s 142 287", "uptime 3s"),
            (dict(uptime=90.0),                               " RSG ? N 01m 142 287", "uptime 90s = 1m"),
            (dict(payload=b"000 000"),                        " RSG ? N 14h 000 000", "zeroed status"),
            (dict(payload=b"999 999"),                        " RSG ? N 14h 999 999", "max status"),
        ]

        for kwargs, expected_str, label in scenarios:
            pkt = build_packet(**kwargs)
            assert len(pkt) == 20, f"({label}): length {len(pkt)} != 20"
            got_str = pkt.decode("ascii")
            assert got_str == expected_str, f"({label}): expected '{expected_str}' got '{got_str}'"
        ok(f"reader.read(): {len(scenarios)} scenarios, always 20 bytes, correct content")

        # Missing status file -> XXXXXXX in bytes 14-20, still 20 bytes
        status_file.unlink()
        with mock.patch.object(_sens, "usb_device_present",   return_value=True),  \
             mock.patch.object(_sens, "process_running",       return_value=True),  \
             mock.patch.object(_sens, "file_age_seconds",      return_value=5.0),   \
             mock.patch.object(_sens, "read_gps_fix",          return_value=True),  \
             mock.patch.object(_sens, "read_uptime_seconds",   return_value=50400.0), \
             mock.patch.object(_sens, "read_cpu_millidegrees", return_value=55000):
            pkt = reader.read(cfg)
        assert len(pkt) == 20
        assert pkt[13:] == b"XXXXXXX"
        ok("reader.read(): missing status file -> XXXXXXX, still 20 bytes")

        # Corrupt status file -> XXXXXXX in bytes 14-20
        status_file.write_bytes(b"\x00\x01\x02\x03\x04\x05\x06")
        with mock.patch.object(_sens, "usb_device_present",   return_value=True),  \
             mock.patch.object(_sens, "process_running",       return_value=True),  \
             mock.patch.object(_sens, "file_age_seconds",      return_value=5.0),   \
             mock.patch.object(_sens, "read_gps_fix",          return_value=True),  \
             mock.patch.object(_sens, "read_uptime_seconds",   return_value=50400.0), \
             mock.patch.object(_sens, "read_cpu_millidegrees", return_value=55000):
            pkt = reader.read(cfg)
        assert len(pkt) == 20
        assert pkt[13:] == b"XXXXXXX"
        ok("reader.read(): corrupt status file -> XXXXXXX, still 20 bytes")
except Exception as e:
    import traceback; fail("reader.read()", traceback.format_exc())

# ============================================================
# E. bridge.py — _read_stats + _atomic_write adversarial
# ============================================================

section("E1. bridge — _read_stats: overflow capping, corruption, missing keys")
try:
    # Load bridge internals
    bridge_src = (ROOT / "bridge" / "adsb" / "bridge.py").read_text()
    lines = bridge_src.split("\n")
    cutoff = next(i for i,l in enumerate(lines) if l.startswith("def main("))
    partial = "\n".join(lines[:cutoff]).replace(
        "Path(__file__).resolve().parent",
        f"pathlib.Path(r'{ROOT / 'bridge' / 'adsb'}')"
    )
    ns = {"pathlib": pathlib, "sys": sys, "json": json,
          "time": time, "os": os, "logging": __import__("logging"),
          "__name__": "bridge_adsb"}
    exec(compile(partial, "bridge.py", "exec"), ns)
    _read_stats   = ns["_read_stats"]
    _format_payload = ns["_format_payload"]
    _atomic_write   = ns["_atomic_write"]

    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)
        sf = td / "stats.json"

        def stats_case(data, label, expected_a, expected_r):
            sf.write_text(json.dumps(data) if isinstance(data, dict) else data)
            dec = {
                "name": "test",
                "stats_file": str(sf),
                "aircraft_field": ["last1h", "aircraft"],
                "distance_field": ["last1h", "max_distance"],
            }
            a, r = _read_stats(dec)
            assert a == expected_a, f"{label}: aircraft={a} expected {expected_a}"
            assert r == expected_r, f"{label}: range={r} expected {expected_r}"
            ok(f"_read_stats: {label} -> a={a} r={r}")

        stats_case({"last1h":{"aircraft":142,"max_distance":287000}}, "normal", 142, 287)
        stats_case({"last1h":{"aircraft":0,"max_distance":0}}, "zeroes", 0, 0)
        stats_case({"last1h":{"aircraft":999,"max_distance":999000}}, "exact max", 999, 999)
        stats_case({"last1h":{"aircraft":1000,"max_distance":1000000}}, "aircraft+range overflow -> cap 999", 999, 999)
        stats_case({"last1h":{"aircraft":99999,"max_distance":9999999}}, "huge overflow -> cap 999", 999, 999)
        stats_case({"last1h":{"aircraft":None,"max_distance":None}}, "null values -> 0,0", 0, 0)
        stats_case({"last1h":{"aircraft":"not_a_number","max_distance":"bad"}}, "string values -> 0,0", 0, 0)
        stats_case({"last1h":{}}, "empty last1h -> 0,0", 0, 0)
        stats_case({}, "empty root -> 0,0", 0, 0)
        stats_case("not json at all", "corrupt file -> 0,0", 0, 0)

        # Missing stats file
        sf_missing = td / "gone.json"
        dec_missing = {"name":"t","stats_file":str(sf_missing),
                       "aircraft_field":["last1h","aircraft"],
                       "distance_field":["last1h","max_distance"]}
        a, r = _read_stats(dec_missing)
        assert a == 0 and r == 0
        ok("_read_stats: missing file -> 0,0")

        # Missing required keys in decoder config
        dec_bad = {"name": "t", "stats_file": str(sf)}
        a, r = _read_stats(dec_bad)
        assert a == 0 and r == 0
        ok("_read_stats: missing decoder keys -> 0,0")

        # Distance < 500m (rounds to 0km)
        stats_case({"last1h":{"aircraft":5,"max_distance":499}}, "499m -> 0km (round)", 5, 0)
        # Distance = 500m: Python banker's rounding round(0.5)=0 (rounds to even)
        stats_case({"last1h":{"aircraft":5,"max_distance":500}}, "500m -> 0km (banker's round(0.5)=0)", 5, 0)
except Exception as e:
    import traceback; fail("bridge _read_stats", traceback.format_exc())

section("E2. bridge — _atomic_write: idempotent overwrite + read-only dir")
try:
    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)
        sf = td / "status"

        # Basic write
        _atomic_write(sf, b"142 287")
        assert sf.read_bytes() == b"142 287"
        ok("_atomic_write: first write correct")

        # Overwrite
        _atomic_write(sf, b"000 000")
        assert sf.read_bytes() == b"000 000"
        ok("_atomic_write: overwrite correct")

        # Another overwrite
        _atomic_write(sf, b"999 999")
        assert sf.read_bytes() == b"999 999"
        ok("_atomic_write: second overwrite correct")

        # Write to a nested dir that doesn't exist yet (mkdir parents)
        nested = td / "a" / "b" / "status"
        _atomic_write(nested, b"007 045")
        assert nested.read_bytes() == b"007 045"
        ok("_atomic_write: creates parent dirs automatically")

        # Read-only parent dir -> must raise, not silently fail
        ro_dir = td / "readonly"
        ro_dir.mkdir()
        os.chmod(str(ro_dir), 0o555)
        try:
            _atomic_write(ro_dir / "status", b"142 287")
            fail("_atomic_write read-only dir", "expected exception, got none")
        except (OSError, PermissionError):
            ok("_atomic_write: read-only dir raises OSError (correct)")
        finally:
            os.chmod(str(ro_dir), 0o755)
except Exception as e:
    import traceback; fail("bridge _atomic_write", traceback.format_exc())

section("E3. bridge — _format_payload: boundary values")
try:
    cases = [
        (0,   0,   b"000 000"),
        (1,   1,   b"001 001"),
        (142, 287, b"142 287"),
        (999, 999, b"999 999"),
        (10,  5,   b"010 005"),
    ]
    for a, r, expected in cases:
        got = _format_payload(a, r)
        assert got == expected, f"({a},{r}): expected {expected} got {got}"
        assert len(got) == 7
    ok(f"_format_payload: {len(cases)} cases correct, always 7 bytes")
except Exception as e:
    import traceback; fail("bridge _format_payload", traceback.format_exc())

# ============================================================
# F. MAC address regex — adversarial inputs
# ============================================================

section("F. MAC_RE — valid + attack inputs")
try:
    from app.constants import MAC_RE

    valid_macs = [
        "AA:BB:CC:DD:EE:FF",
        "00:00:00:00:00:00",
        "ff:ff:ff:ff:ff:ff",
        "aA:bB:cC:dD:eE:fF",
        "12:34:56:78:9A:BC",
    ]
    for mac in valid_macs:
        assert MAC_RE.match(mac), f"valid MAC rejected: {mac}"
    ok(f"MAC_RE: {len(valid_macs)} valid MACs accepted")

    invalid_macs = [
        "",
        "AA:BB:CC:DD:EE",          # 5 groups
        "AA:BB:CC:DD:EE:FF:00",    # 7 groups
        "GG:BB:CC:DD:EE:FF",       # invalid hex
        "AA-BB-CC-DD-EE-FF",       # dashes instead of colons
        "AABBCCDDEEFF",             # no separators
        "AA:BB:CC:DD:EE:FG",       # 'G' not hex
        "AA:BB:CC:DD:EE:F",        # short last group
        "AA:BB:CC:DD:EE:FFF",      # long last group
        "'; DROP TABLE users; --",  # SQL injection
        "$(reboot)",                # shell injection
        "../etc/shadow",            # path traversal
        "AA:BB:CC:DD:EE:FF\n",     # trailing newline
        " AA:BB:CC:DD:EE:FF",      # leading space
    ]
    for mac in invalid_macs:
        assert not MAC_RE.match(mac), f"invalid MAC accepted: {repr(mac)}"
    ok(f"MAC_RE: {len(invalid_macs)} invalid/attack MACs rejected")
except Exception as e:
    import traceback; fail("MAC_RE", traceback.format_exc())

# ============================================================
# G. Lock file — single-instance guard
# ============================================================

section("G. flock single-instance guard (ble-gatt-service.py logic)")
try:
    lock_path = pathlib.Path(tempfile.mktemp(suffix=".lock"))
    lock_path.touch()

    fd1 = open(lock_path, "w")
    fcntl.flock(fd1, fcntl.LOCK_EX | fcntl.LOCK_NB)
    ok("flock: first instance acquires exclusive lock")

    # Second instance must be blocked
    fd2 = open(lock_path, "w")
    blocked = False
    try:
        fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        blocked = True
    assert blocked, "second flock should have raised BlockingIOError"
    ok("flock: second instance blocked (single-instance guard works)")

    # After releasing first, second should succeed
    fd1.close()
    fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
    ok("flock: after first releases, second acquires lock")

    fd2.close()
    lock_path.unlink()
except Exception as e:
    import traceback; fail("flock single-instance", traceback.format_exc())

# ============================================================
# H. Shell scripts — real bash execution
# ============================================================

section("H1. manage-users.sh — argument validation under real bash")
script = str(ROOT / "setup" / "script" / "manage-users.sh")
cases = [
    (["badcmd"],           "unknown command"),
    (["add-admin"],        "add-admin no args"),
    (["add-admin", "a"],   "add-admin one arg (needs two)"),
    (["add-viewer"],       "add-viewer no args"),
    (["remove"],           "remove no args"),
    (["disable"],          "disable no args"),
    (["enable"],           "enable no args"),
    (["reset-password"],   "reset-password no args"),
]
for args, label in cases:
    try:
        r = subprocess.run(["bash", script] + args, capture_output=True, text=True)
        assert r.returncode != 0, f"expected non-zero"
        ok(f"manage-users.sh {label} -> exit {r.returncode}")
    except Exception as e:
        fail(f"manage-users.sh {label}", e)

section("H2. welkin-bridge — CLI validation under real bash")
wb = str(ROOT / "welkin-bridge")
env = {**os.environ, "WELKIN_BRIDGE_BASE": str(ROOT / "bridge")}
wb_cases = [
    (["badcmd"],   "unknown command"),
    (["select"],   "select without name"),
]
for args, label in wb_cases:
    try:
        r = subprocess.run(["bash", wb] + args, capture_output=True, text=True, env=env)
        assert r.returncode != 0
        ok(f"welkin-bridge {label} -> exit {r.returncode}")
    except Exception as e:
        fail(f"welkin-bridge {label}", e)

try:
    r = subprocess.run(["bash", wb, "list"], capture_output=True, text=True, env=env)
    out = (r.stdout + r.stderr).strip()
    ok("welkin-bridge list", out[:60] if out else "(no output)")
except Exception as e:
    fail("welkin-bridge list", e)

section("H3. All shell scripts — bash -n syntax check")
sh_files = list(ROOT.rglob("*.sh")) + [ROOT / "welkin-bridge"]
for s in sorted(sh_files):
    if not s.exists(): continue
    try:
        r = subprocess.run(["bash", "-n", str(s)], capture_output=True, text=True)
        if r.returncode == 0:
            ok(f"bash -n {s.relative_to(ROOT)}")
        else:
            fail(f"bash -n {s.name}", r.stderr.strip())
    except Exception as e:
        fail(f"bash -n {s.name}", e)

section("H4. bt_pan.py — CLI argument validation under real Python")
bt_env = {**os.environ, "PYTHONPATH": str(ROOT) + ":" + str(ROOT / "runtime")}
bt_cases = [
    ([],          "no args"),
    (["badcmd"],  "bad subcommand"),
]
for args, label in bt_cases:
    try:
        r = subprocess.run(
            ["python3", str(ROOT / "runtime" / "app" / "os" / "bt_pan.py")] + args,
            capture_output=True, text=True, env=bt_env
        )
        assert r.returncode != 0
        ok(f"bt_pan.py {label} -> exit {r.returncode}")
    except Exception as e:
        fail(f"bt_pan.py {label}", e)

# ============================================================
# I. Live bridge process — full write-loop simulation
# ============================================================

section("I. bridge live write loop — 5 consecutive write cycles")
try:
    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)
        stats_file  = td / "stats.json"
        status_file = td / "status"

        dec_cfg = {
            "name": "test",
            "stats_file": str(stats_file),
            "aircraft_field": ["last1h", "aircraft"],
            "distance_field": ["last1h", "max_distance"],
        }

        cycle_data = [
            ({"last1h":{"aircraft":142,"max_distance":287000}}, b"142 287"),
            ({"last1h":{"aircraft":7,"max_distance":45000}},   b"007 045"),
            ({"last1h":{"aircraft":999,"max_distance":999000}},b"999 999"),
            ({"last1h":{"aircraft":0,"max_distance":0}},       b"000 000"),
            # Corrupt stats -> fallback 000 000
            ("broken json!!!", b"000 000"),
        ]

        for i, (stats_content, expected_payload) in enumerate(cycle_data):
            if isinstance(stats_content, dict):
                stats_file.write_text(json.dumps(stats_content))
            else:
                stats_file.write_text(stats_content)

            a, r = _read_stats(dec_cfg)
            payload = _format_payload(a, r)
            _atomic_write(status_file, payload)

            written = status_file.read_bytes()
            assert written == expected_payload, f"cycle {i+1}: expected {expected_payload} got {written}"
            ok(f"bridge cycle {i+1}: {expected_payload.decode()}")
except Exception as e:
    import traceback; fail("bridge write loop", traceback.format_exc())

# ============================================================
# J. Full end-to-end chain: bridge writes -> reader reads
# ============================================================

section("J. Full chain: bridge write -> status.read -> reader.read (20 bytes)")
try:
    from app.readers import status as _st2
    from app.logic import reader as _reader
    from app.os import sensors as _sens2

    with tempfile.TemporaryDirectory() as tmpdir:
        td = pathlib.Path(tmpdir)
        stats_file  = td / "stats.json"
        status_file = td / "status"
        decoder_stats = td / "decoder_stats.json"
        decoder_stats.write_text("{}")

        cfg = mock.MagicMock()
        cfg.sdr_usb_id              = "0bda:2838"
        cfg.decoder_process         = "readsb"
        cfg.decoder_status_file     = decoder_stats
        cfg.decoder_status_max_age  = 90
        cfg.status_file             = status_file

        dec_cfg = {
            "name": "test",
            "stats_file": str(stats_file),
            "aircraft_field": ["last1h", "aircraft"],
            "distance_field": ["last1h", "max_distance"],
        }

        e2e_cases = [
            ({"last1h":{"aircraft":142,"max_distance":287000}}, True,  True,  65000, 50400.0, " RSG ? N 14h 142 287"),
            ({"last1h":{"aircraft":0,  "max_distance":0}},      False, False, 85000, 3.0,     "!rsg ? C 03s 000 000"),
            ({"last1h":{"aircraft":999,"max_distance":999000}}, True,  True,  74000, 86400.0, " RSG ? N 01d 999 999"),
        ]

        for stats_data, radio, sw, cpu_m, uptime_s, expected_str in e2e_cases:
            # Bridge writes the status file
            stats_file.write_text(json.dumps(stats_data))
            a, r = _read_stats(dec_cfg)
            _atomic_write(status_file, _format_payload(a, r))

            # Reader assembles the 20-byte packet
            with mock.patch.object(_sens2, "usb_device_present",   return_value=radio), \
                 mock.patch.object(_sens2, "process_running",       return_value=sw),    \
                 mock.patch.object(_sens2, "file_age_seconds",      return_value=5.0),   \
                 mock.patch.object(_sens2, "read_gps_fix",          return_value=True if expected_str[3]=="G" else False), \
                 mock.patch.object(_sens2, "read_uptime_seconds",   return_value=uptime_s), \
                 mock.patch.object(_sens2, "read_cpu_millidegrees", return_value=cpu_m):
                pkt = _reader.read(cfg)

            assert len(pkt) == 20, f"length {len(pkt)}"
            got_str = pkt.decode("ascii")
            assert got_str == expected_str, f"expected '{expected_str}' got '{got_str}'"
            ok(f"E2E: '{got_str}'")
except Exception as e:
    import traceback; fail("E2E chain", traceback.format_exc())

# ============================================================
# Results
# ============================================================
print(f"\n{'='*60}")
print(f"  RESULTS: {len(PASS)} passed, {len(FAIL)} failed, {len(SKIP)} skipped")
print("="*60)
if FAIL:
    print("\nFailed:")
    for f in FAIL: print(f"  - {f}")
    sys.exit(1)
else:
    print("\nAll adversarial live tests passed.")
