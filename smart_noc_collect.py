#!/usr/bin/python3
"""Read-only SMART collector for Linux. Python 3 standard library only.

Writes small atomic JSON snapshots for unprivileged Zabbix file items. It never
starts self-tests, enables SMART, clears logs, or modifies drive/controller data.
"""
import argparse
import concurrent.futures
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

VERSION = "1.0.2"
MAX_FILE = 60000  # conservative package budget; keep individual snapshots small


def integer(value):
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) and 0 <= value <= (1 << 64) - 1 else None


def at(obj, *keys):
    for key in keys:
        if not isinstance(obj, dict) or key not in obj:
            return None
        obj = obj[key]
    return obj


def atomic_json(path, value, mode=0o640):
    data = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()
    if len(data) > MAX_FILE:
        raise ValueError("JSON exceeds the package's 60000-byte file budget: " + str(path))
    fd, name = tempfile.mkstemp(prefix=".new-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), mode)
            out.write(data)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def descriptor(entry):
    path, dtype = entry.get("name"), entry.get("type", "auto")
    if not isinstance(path, str) or not re.fullmatch(r"/dev/[A-Za-z0-9_./:+@=-]+", path) or ".." in Path(path).parts:
        raise ValueError("Invalid device path in discovery")
    if not isinstance(dtype, str) or not re.fullmatch(r"[A-Za-z0-9_,/+.-]+", dtype) or dtype.startswith("-"):
        raise ValueError("Invalid device type in discovery")
    # Keep distinct controller addresses, including disks with missing/duplicate SN.
    ident = hashlib.sha256((path + "\0" + dtype).encode()).hexdigest()[:24]
    suffix = " " + dtype if "," in dtype else ""
    return {"path": path, "type": dtype, "id": ident,
            "name": path.removeprefix("/dev/") + suffix}


def canonical_path(path, by_id_dir=Path('/dev/disk/by-id')):
    """Prefer a persistent native device alias; never rewrite RAID passthrough."""
    candidates = []
    try:
        target = os.path.realpath(path)
        for alias in by_id_dir.iterdir():
            if alias.is_symlink() and not re.search(r'-part\d+$', alias.name) and os.path.realpath(alias) == target:
                rank = next((n for n,prefix in enumerate(('wwn-', 'nvme-eui.', 'scsi-', 'ata-', 'nvme-')) if alias.name.startswith(prefix)), 99)
                if rank < 99:
                    candidates.append((rank,str(alias)))
    except OSError:
        return path
    return min(candidates)[1] if candidates else path


def readable_path(path):
    """Resolve a live /dev alias for display only; preserve unavailable addresses."""
    try:
        resolved = str(Path(path).resolve(strict=True))
    except (OSError, RuntimeError):
        return path
    if re.fullmatch(r'/dev/[A-Za-z0-9_./:+@=-]+', resolved):
        return resolved
    return path


def megaraid_gateways(bus, sys_block=Path('/sys/class/block')):
    """List block nodes on the SCSI host used by /dev/bus/N passthrough.

    These nodes are controller access paths, not a physical-disk/RAID-volume map.
    """
    paths = []
    try:
        blocks = list(sys_block.iterdir())
    except OSError:
        return paths
    for block in blocks:
        if not re.fullmatch(r'sd[a-z]+', block.name):
            continue
        try:
            device = (block / 'device').resolve(strict=True)
            if 'host' + str(int(bus)) in device.parts:
                paths.append('/dev/' + block.name)
        except (OSError, RuntimeError):
            continue
    return sorted(set(paths))


def display_name(dev):
    """Human-readable label independent of the stable address/id and filters."""
    path, dtype = dev['path'], dev['type']
    bus = re.fullmatch(r'/dev/bus/(\d+)', path)
    if bus and re.search(r'(^|\+)megaraid,\d+$', dtype):
        gateways = megaraid_gateways(bus[1])
        if len(gateways) == 1:
            return dtype + ' ' + gateways[0]
        if gateways:
            visible = ', '.join(gateways[:3])
            if len(gateways) > 3:
                visible += '; +%s caminhos' % (len(gateways) - 3)
            return dtype + ' ' + path + ' (via ' + visible + ')'
        return dtype + ' ' + path
    resolved = readable_path(path)
    if ',' in dtype or '+' in dtype:
        return dtype + ' ' + resolved
    return resolved


def run_json(command, timeout):
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, check=False, shell=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, None, str(exc)[:1500]
    try:
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            raise ValueError("JSON root is not an object")
    except (ValueError, TypeError) as exc:
        return None, proc.returncode, ("Invalid SMART JSON (exit status %s): %s; stderr: %s; stdout: %s" %
                                      (proc.returncode, exc, proc.stderr[:500], proc.stdout[:700]))[:1500]
    return data, proc.returncode, proc.stderr[:1500]


def test_result(raw):
    """Return latest recorded self-test; completed != overall SMART health."""
    tests = []
    for key in sorted((k for k in raw if re.fullmatch(r"scsi_self_test_\d+", k)),
                      key=lambda k: int(k.rsplit("_", 1)[1])):
        row = raw[key]
        tests.append({"result": at(row, "result", "value"),
                      "text": at(row, "result", "string"),
                      "type": at(row, "code", "value"),
                      "hours": at(row, "power_on_time", "hours"), "protocol": "scsi"})
    if not tests:
        for kind in ("extended", "standard"):
            rows = at(raw, "ata_smart_self_test_log", kind, "table")
            if isinstance(rows, list) and rows:
                for row in rows:
                    status = at(row, "status", "value")
                    tests.append({"result": status >> 4 if isinstance(status, int) else None,
                                  "text": at(row, "status", "string"),
                                  "type": at(row, "type", "value"),
                                  "hours": row.get("lifetime_hours"), "protocol": "ata"})
                break
    if not tests:
        rows = at(raw, "nvme_self_test_log", "table")
        if isinstance(rows, list):
            for row in rows:
                tests.append({"result": at(row, "self_test_result", "value"),
                              "text": at(row, "self_test_result", "string"),
                              "type": at(row, "self_test_code", "value"),
                              "hours": row.get("power_on_hours"), "protocol": "nvme"})
    if not tests:
        return {}, []
    row = tests[0]
    code = integer(row["result"])
    if row["protocol"] == "nvme":
        # NVMe 1=aborted by command; 2..7=reset/format/sanitize/namespace aborts.
        state = 0 if code == 0 else 1 if code == 8 else 2 if code in range(1, 8) else 4
    else:
        failures = range(3, 8) if row["protocol"] == "scsi" else range(3, 9)
        state = 0 if code == 0 else 2 if code in (1, 2) else 1 if code in failures else 3 if code == 15 else 4
    out = {"self_test_state": state, "self_test_text": str(row["text"] or "Unknown result")[:500]}
    if code is not None:
        out["self_test_result"] = code
    out["self_test_passed"] = {0: "true", 1: "false", 2: "interrupted", 3: "in_progress", 4: "unknown"}[state]
    return out, tests


def normalize(raw, returncode, dev, now, stderr=""):
    out = {"schema_version": 1, "collector_version": VERSION,
           "attempt_epoch": now, "collection_ok": 0, "health_available": 0,
           "coverage_ok": 1, "missing_metrics": "",
           "device_path": dev["path"], "device_type": dev["type"], "error": stderr}
    if not isinstance(raw, dict):
        return out
    code = integer(at(raw, "smartctl", "exit_status"))
    if code is None and isinstance(returncode, int) and 0 <= returncode <= 255:
        code = returncode
    if code is not None and code <= 255:
        out["exit_status"] = code
    messages = at(raw, "smartctl", "messages")
    if isinstance(messages, list):
        out["error"] = "; ".join(str(m["string"]) for m in messages if isinstance(m, dict) and "string" in m)
        if stderr:
            out["error"] = (out["error"] + "; " + stderr).strip("; ")
    out["error"] = out["error"][:2000]
    # A syntactically valid error response is NOT a healthy sample.
    valid = code is not None and not (code & 3) and isinstance(raw.get("device"), dict)
    if not valid:
        out["error"] = out["error"] or "SMART response unavailable or command/device-open error"
        return out
    out["collection_ok"] = 1
    out["sample_epoch"] = now
    protocol = str(at(raw, "device", "protocol") or "").lower()
    protocol = "nvme" if "nvme" in protocol else "ata" if protocol == "ata" else "scsi" if protocol == "scsi" or "scsi_vendor" in raw else "unknown"
    out["protocol"] = protocol
    out["disk_type"] = "nvme" if protocol == "nvme" else "hdd" if (integer(raw.get("rotation_rate")) or 0) > 0 else "ssd" if raw.get("rotation_rate") == 0 or "Solid State" in str(raw.get("rotation_rate")) else "unknown"
    model = raw.get("model_name") or raw.get("scsi_model_name") or " ".join(str(raw[k]) for k in ("scsi_vendor", "scsi_product") if raw.get(k))
    for key, value in (("model_name", model), ("serial_number", raw.get("serial_number")),
                       ("firmware_version", raw.get("firmware_version") or raw.get("scsi_revision"))):
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()[:240]
    health = at(raw, "smart_status", "passed")
    if isinstance(health, bool):
        out["health_passed"] = int(health)
        out["health_available"] = 1
    elif code & 8:
        out["health_passed"] = 0  # explicit DISK FAILING bit, not an invented OK
        out["health_available"] = 1
    fields = {
        "temperature": at(raw, "temperature", "current"),
        "temperature_trip": at(raw, "temperature", "drive_trip"),
        "power_on_time": at(raw, "power_on_time", "hours"),
        "grown_defects": raw.get("scsi_grown_defect_list"),
        "non_medium_errors": raw.get("scsi_non_medium_error_count"),
        "sas_endurance_used": raw.get("scsi_percentage_used_endurance_indicator"),
    }
    for op in ("read", "write", "verify"):
        fields["sas_" + op + "_uncorrected"] = at(raw, "scsi_error_counter_log", op, "total_uncorrected_errors")
        fields["sas_" + op + "_corrected"] = at(raw, "scsi_error_counter_log", op, "total_errors_corrected")
    if protocol == "nvme":
        for dest, source in (("temperature", "temperature"), ("power_on_time", "power_on_hours"),
                             ("critical_warning", "critical_warning"), ("media_errors", "media_errors"),
                             ("percentage_used", "percentage_used"), ("available_spare", "available_spare"),
                             ("spare_threshold", "available_spare_threshold")):
            fields[dest] = at(raw, "nvme_smart_health_information_log", source)
    for key, value in fields.items():
        value = integer(value)
        if value is not None and (key != "temperature_trip" or 0 < value < 255):
            out[key] = value
    if 'temperature' not in out:
        out.pop('temperature_trip', None)  # do not compare a new trip to a stale temperature
    # Some smartctl 7.3 SCSI counters exist only in the original text output.
    text = "\n".join(str(x) for x in (at(raw, "smartctl", "output") or []) if isinstance(x, str))
    for key, pattern in (("non_medium_errors", r"Non-medium error count:\s*(\d+)"),
                         ("sas_endurance_used", r"Percentage used endurance indicator:\s*(\d+)")):
        match = re.search(pattern, text)
        if key not in out and match:
            out[key] = int(match.group(1))
    attrs = at(raw, "ata_smart_attributes", "table")
    out["attributes"] = {}
    if isinstance(attrs, list):
        for attr in attrs:
            name, value = attr.get("name"), integer(at(attr, "raw", "value"))
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+", name) and value is not None:
                out["attributes"][name.lower()] = value
    result, tests = test_result(raw)
    out.update(result)
    if "power_on_time" in out:
        extended = next((r for r in tests if r["type"] == 2 and integer(r["hours"]) is not None), None)
        if extended and out["power_on_time"] >= extended["hours"]:
            out["long_test_age_hours"] = out["power_on_time"] - extended["hours"]
    return out


def features(sample):
    tokens = {key for key, value in sample.items() if isinstance(value, (int, str)) and key not in {"error", "device_path", "device_type", "missing_metrics"}}
    tokens.update("attr_" + key for key in sample.get("attributes", {}))
    if "available_spare" in sample and "spare_threshold" in sample:
        tokens.add("spare_pair")
    if 'temperature' in sample and 'temperature_trip' in sample:
        tokens.add('thermal_pair')
    return tokens


def collect(args):
    cache, state = Path(args.cache_dir), Path(args.state_dir)
    cache.mkdir(parents=True, exist_ok=True, mode=0o750)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        now = int(time.time())
        registry_file = state / "registry.json"
        try:
            registry = json.loads(registry_file.read_text())
        except FileNotFoundError:
            registry = {"devices": {}, "scan_epoch": 0}
        # Do not silently replace a corrupt registry with an empty inventory.
        discovery_ok, discovery_error = 1, ""
        if args.rescan or now - registry.get("scan_epoch", 0) >= args.scan_interval:
            scan, rc, err = run_json([args.smartctl, "--scan-open", "-j"], args.timeout * 2)
            entries = scan.get("devices") if isinstance(scan, dict) else None
            if not isinstance(entries, list) or not entries:
                discovery_ok, discovery_error = 0, err or "Scan returned no devices; retained previous inventory"
            else:
                try:
                    scanned = []
                    for entry in entries:
                        dev = descriptor(entry)
                        if dev['type'] in ('auto','sat','scsi','nvme'):
                            dev = descriptor({'name':canonical_path(dev['path']),'type':dev['type']})
                        scanned.append(dev)
                    for dev in scanned:
                        old = registry["devices"].get(dev["id"], {})
                        registry["devices"][dev["id"]] = {**old, **dev}
                    if rc == 0:
                        registry["scan_epoch"] = now
                    else:
                        discovery_ok, discovery_error = 0, "Scan returned exit status %s; retained previous devices" % rc
                except ValueError as exc:
                    discovery_ok, discovery_error = 0, str(exc)
        samples = {}

        def query(dev):
            raw, rc, err = run_json([args.smartctl, "-a", "--json=o", "-d", dev["type"], dev["path"]], args.timeout)
            try:
                sample = normalize(raw, rc, dev, int(time.time()), err)
            except (ValueError, TypeError, AttributeError, KeyError) as exc:
                sample = normalize(None, None, dev, int(time.time()), "Unexpected SMART structure: " + str(exc))
            return dev, sample

        devices = list(registry["devices"].values())
        # Refresh labels even between hourly scans, including an existing registry.
        # Keep name/path/type/id unchanged: filters, item keys and history use them.
        for dev in devices:
            dev['display_name'] = display_name(dev)
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            for dev, sample in pool.map(query, devices):
                old_features = set(dev.get("features", []))
                serial = sample.get("serial_number")
                if serial and dev.get("serial") and serial != dev["serial"]:
                    old_features = set()  # different disk: establish new capabilities
                current_features = features(sample)
                if sample["collection_ok"]:
                    ignored = {"collector_version", "attempt_epoch", "schema_version", "coverage_ok", "collection_ok", "health_available", "sample_epoch"}
                    missing = sorted(old_features - current_features - ignored)
                    sample["coverage_ok"] = int(not missing)
                    sample["missing_metrics"] = ", ".join(missing)[:2000]
                if serial:
                    dev["serial"] = serial
                dev["features"] = sorted(old_features | current_features)
                samples[dev["id"]] = sample
                atomic_json(cache / (dev["id"] + ".json"), sample)
        discovery = [{"{#NAME}": dev["name"], "{#DISPLAYNAME}": dev['display_name'], "{#NOCID}": dev["id"],
                      "{#FEATURES}": " ".join(dev.get("features", []))} for dev in devices]
        try:
            atomic_json(cache / "discovery.json", discovery)
        except ValueError as exc:
            discovery_ok, discovery_error = 0, str(exc)
        atomic_json(registry_file, registry, 0o600)
        status = {"generated_at": int(time.time()), "version": VERSION,
                  "discovery_ok": discovery_ok, "discovery_error": discovery_error,
                  "devices_total": len(devices),
                  "devices_ok": sum(s["collection_ok"] for s in samples.values()),
                  "devices_failed": sum(not s["collection_ok"] for s in samples.values())}
        atomic_json(cache / "status.json", status)
        return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--smartctl", default="/usr/sbin/smartctl")
    p.add_argument("--cache-dir", default="/run/zabbix-smart-noc")
    p.add_argument("--state-dir", default="/var/lib/smart-noc")
    p.add_argument("--timeout", type=int, default=15)
    p.add_argument("--workers", type=int, choices=range(1, 9), default=2)
    p.add_argument("--scan-interval", type=int, default=3600)
    p.add_argument("--rescan", action="store_true")
    args = p.parse_args()
    if not 1 <= args.timeout <= 60 or args.scan_interval < 60:
        p.error("timeout must be 1..60 and scan-interval must be at least 60")
    try:
        return collect(args)
    except Exception as exc:
        print("SMART NOC collector failed: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
