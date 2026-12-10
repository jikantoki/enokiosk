#!/usr/bin/env python3
"""ENOKIOSK server monitor: zero-dependency Linux system dashboard.

Serves a display-only Web UI plus a JSON API.
Default: http://127.0.0.1:6000  (CORS: * )
Configure via config.json, environment variables, or CLI flags.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 6000,
    "cors_origins": ["*"],
    "refresh_ms": 1000,
    "history_seconds": 300,
    "title": "ENOKIOSK",
    "storage_mounts": [],          # e.g. ["/", "/data"]; empty = auto-detect
    "network_interfaces": [],      # e.g. ["eth0"]; empty = all except lo
    "show": {"cpu": True, "memory": True, "storage": True, "gpu": True,
             "network": True, "temperatures": True, "cores": True},
}


def load_config(path: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if path.exists():
        try:
            user = json.loads(path.read_text(encoding="utf-8"))
            for k, v in user.items():
                if k == "show" and isinstance(v, dict):
                    cfg["show"].update(v)
                else:
                    cfg[k] = v
        except Exception as e:  # keep running on a broken config
            print(f"[warn] config {path}: {e}; using defaults")
    # Environment overrides
    if os.environ.get("KIOSK_HOST"):
        cfg["host"] = os.environ["KIOSK_HOST"]
    if os.environ.get("KIOSK_PORT"):
        cfg["port"] = int(os.environ["KIOSK_PORT"])
    if os.environ.get("KIOSK_CORS"):
        cfg["cors_origins"] = [s.strip() for s in os.environ["KIOSK_CORS"].split(",") if s.strip()]
    return cfg


# ---------------------------------------------------------------- helpers
def read_text(p) -> str:
    try:
        return Path(p).read_text(errors="ignore").strip()
    except Exception:
        return ""


def read_int(p):
    try:
        return int(Path(p).read_text().strip())
    except Exception:
        return None


def run(cmd, timeout=2.5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


# ---------------------------------------------------------------- fastfetch
def _find(obj, *key_parts):
    """Recursively find a value whose key contains all given fragments."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            lk = k.lower()
            if all(p in lk for p in key_parts) and not isinstance(v, (dict, list)):
                return v
        for v in obj.values():
            r = _find(v, *key_parts)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, *key_parts)
            if r is not None:
                return r
    return None


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?[\d.]+", str(v))
    return float(m.group()) if m else None


class Fastfetch:
    """Static-ish system info from fastfetch (if installed), refreshed slowly.

    Provides OS/kernel/host names, a clean CPU name + temperature, and GPU
    names/temperatures/usage that sysfs alone cannot always supply.
    Dynamic load numbers still come from /proc, /sys and nvidia-smi.
    """

    def __init__(self):
        self.available = bool(shutil.which("fastfetch"))
        self.info = {}
        self._lock = threading.Lock()
        if self.available:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self._refresh()
            time.sleep(60)

    def _refresh(self):
        cfg = ROOT / "fastfetch.jsonc"
        cmd = ["fastfetch", "--format", "json"]
        if cfg.exists():
            cmd += ["-c", str(cfg)]
        else:
            cmd += ["-s", "os:kernel:host:cpu:gpu"]
        out = run(cmd, timeout=10)
        try:
            data = json.loads(out)
        except Exception:
            return
        info = {"gpus": []}
        for entry in data if isinstance(data, list) else []:
            if not isinstance(entry, dict) or "result" not in entry:
                continue
            typ, res = str(entry.get("type", "")).lower(), entry["result"]
            if typ == "os" and isinstance(res, dict):
                info["os"] = _find(res, "name") or _find(res, "pretty")
            elif typ == "kernel" and isinstance(res, dict):
                info["kernel"] = _find(res, "release") or _find(res, "name")
            elif typ == "host" and isinstance(res, dict):
                info["host"] = _find(res, "name") or _find(res, "family")
            elif typ == "cpu" and isinstance(res, dict):
                info["cpu_name"] = _find(res, "name") or _find(res, "cpu")
                info["cpu_temp"] = _num(_find(res, "temperature"))
                info["cores_physical"] = _num(_find(res, "physical"))
                freq = _num(_find(res, "frequency", "max")) or _num(_find(res, "freq", "max"))
                if freq:
                    info["cpu_freq_max_mhz"] = freq * 1000 if freq < 100 else freq
            elif typ == "gpu" and isinstance(res, list):
                for g in res:
                    if not isinstance(g, dict):
                        continue
                    dedicated = g.get("dedicated") if isinstance(g.get("dedicated"), dict) else {}
                    info["gpus"].append({
                        "name": _find(g, "name"),
                        "vendor": _find(g, "vendor"),
                        "temp": _num(_find(g, "temperature")),
                        "usage": _num(_find(g, "core", "usage")) or _num(_find(g, "usage")),
                        "vram_used": _num(dedicated.get("used")) or _num(_find(g, "dedicated", "used")),
                        "vram_total": _num(dedicated.get("total")) or _num(_find(g, "dedicated", "total")),
                        "clock_mhz": _num(_find(g, "frequency")),
                    })
        with self._lock:
            self.info = info

    def get(self):
        with self._lock:
            return dict(self.info)


# ---------------------------------------------------------------- collectors
class Collector:
    def __init__(self, cfg):
        self.cfg = cfg
        self.prev_cpu = None        # (total, idle, [per-core (total,idle)])
        self.prev_net = None        # (time, {iface:(rx,tx)})
        self.cpu_name = self._cpu_name()
        self.gpu_names_pci = self._pci_gpu_names()
        self.fastfetch = Fastfetch()

    # ---- CPU
    def _cpu_name(self):
        for line in read_text("/proc/cpuinfo").splitlines():
            if line.lower().startswith("model name"):
                return re.sub(r"\s+", " ", line.split(":", 1)[1]).strip()
        return read_text("/proc/device-tree/model") or platform_machine()

    def cpu(self):
        lines = [l for l in read_text("/proc/stat").splitlines() if l.startswith("cpu")]
        parsed = []
        for l in lines:
            parts = l.split()
            vals = [int(x) for x in parts[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            parsed.append((parts[0], sum(vals), idle))
        total_row, core_rows = parsed[0], parsed[1:]

        def pct(cur, prev):
            if not prev:
                return 0.0
            dt, di = cur[0] - prev[0], cur[1] - prev[1]
            return round(100.0 * (1 - di / dt), 1) if dt > 0 else 0.0

        prev = self.prev_cpu
        usage = pct((total_row[1], total_row[2]), prev[0] if prev else None)
        cores = []
        for i, (_, t, idle) in enumerate(core_rows):
            p = prev[1][i] if prev and i < len(prev[1]) else None
            cores.append(pct((t, idle), p))
        self.prev_cpu = ((total_row[1], total_row[2]),
                         [(t, idle) for _, t, idle in core_rows])

        # frequency: cpufreq sysfs preferred, else /proc/cpuinfo MHz
        freqs = []
        for p in sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq")):
            v = read_int(p)
            if v:
                freqs.append(v / 1000.0)  # kHz -> MHz
        if not freqs:
            freqs = [float(m) for m in re.findall(r"cpu MHz\s*:\s*([\d.]+)", read_text("/proc/cpuinfo"))]
        load = [float(x) for x in read_text("/proc/loadavg").split()[:3]] or [0, 0, 0]
        return {
            "name": self.cpu_name,
            "usage": usage,
            "cores": cores,
            "core_count": len(core_rows) or os.cpu_count() or 0,
            "freq_mhz": round(sum(freqs) / len(freqs)) if freqs else None,
            "freq_max_mhz": round(max(freqs)) if freqs else None,
            "load": load,
        }

    # ---- Memory
    def memory(self):
        info = {}
        for line in read_text("/proc/meminfo").splitlines():
            m = re.match(r"(\w+):\s+(\d+)", line)
            if m:
                info[m.group(1)] = int(m.group(2)) * 1024
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        used = max(total - avail, 0)
        swap_total, swap_free = info.get("SwapTotal", 0), info.get("SwapFree", 0)
        return {
            "total": total, "used": used, "available": avail,
            "usage": round(100.0 * used / total, 1) if total else 0.0,
            "cached": info.get("Cached", 0) + info.get("Buffers", 0),
            "swap_total": swap_total, "swap_used": max(swap_total - swap_free, 0),
            "swap_usage": round(100.0 * (swap_total - swap_free) / swap_total, 1) if swap_total else 0.0,
        }

    # ---- Storage
    def storage(self):
        wanted = self.cfg.get("storage_mounts") or []
        real_fs = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "vfat",
                   "exfat", "ntfs", "ntfs3", "fuseblk", "overlay", "apfs"}
        mounts, seen_dev = [], set()
        for line in read_text("/proc/mounts").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            dev, mount, fstype = parts[0], parts[1].replace("\\040", " "), parts[2]
            if wanted:
                if mount not in wanted:
                    continue
            else:
                if fstype not in real_fs or dev in seen_dev:
                    continue
                if mount.startswith(("/snap", "/var/lib/docker", "/run", "/sys", "/proc", "/dev")):
                    continue
            seen_dev.add(dev)
            try:
                st = os.statvfs(mount)
            except Exception:
                continue
            total = st.f_blocks * st.f_frsize
            if total == 0:
                continue
            free = st.f_bavail * st.f_frsize
            used = total - st.f_bfree * st.f_frsize
            mounts.append({
                "mount": mount, "device": dev, "fstype": fstype,
                "total": total, "used": used, "free": free,
                "usage": round(100.0 * used / total, 1),
            })
        mounts.sort(key=lambda m: (m["mount"] != "/", -m["total"]))
        return mounts[:8]

    # ---- Network
    def network(self):
        wanted = self.cfg.get("network_interfaces") or []
        now = time.monotonic()
        cur = {}
        for line in read_text("/proc/net/dev").splitlines()[2:]:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            name = name.strip()
            if name == "lo" or (wanted and name not in wanted):
                continue
            if not wanted and name.startswith(("br-", "veth", "docker", "virbr")):
                continue  # container/VM bridges would double-count traffic
            f = rest.split()
            cur[name] = (int(f[0]), int(f[8]))  # rx_bytes, tx_bytes
        ifaces = []
        tot_rx = tot_tx = 0.0
        for name, (rx, tx) in sorted(cur.items()):
            rx_rate = tx_rate = 0.0
            if self.prev_net and name in self.prev_net[1]:
                dt = now - self.prev_net[0]
                if dt > 0:
                    prx, ptx = self.prev_net[1][name]
                    rx_rate = max(rx - prx, 0) / dt
                    tx_rate = max(tx - ptx, 0) / dt
            tot_rx += rx_rate
            tot_tx += tx_rate
            speed = read_int(f"/sys/class/net/{name}/speed")
            ifaces.append({
                "name": name, "rx_rate": rx_rate, "tx_rate": tx_rate,
                "rx_total": rx, "tx_total": tx,
                "state": read_text(f"/sys/class/net/{name}/operstate") or "unknown",
                "speed_mbps": speed if speed and speed > 0 else None,
            })
        self.prev_net = (now, cur)
        return {"down_rate": tot_rx, "up_rate": tot_tx, "interfaces": ifaces}

    # ---- Temperatures
    def temperatures(self):
        temps, seen = [], set()
        for hw in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
            chip = read_text(hw / "name") or hw.name
            for inp in sorted(hw.glob("temp*_input")):
                milli = read_int(inp)
                if milli is None:
                    continue
                label = read_text(str(inp).replace("_input", "_label")) or inp.stem
                key = (chip, label)
                if key in seen:
                    continue
                seen.add(key)
                temps.append({"label": f"{chip} · {label}", "chip": chip,
                              "name": label, "celsius": round(milli / 1000.0, 1)})
        if not temps:  # fallback: thermal zones (Raspberry Pi etc.)
            for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
                milli = read_int(zone / "temp")
                if milli is not None:
                    temps.append({"label": read_text(zone / "type") or zone.name,
                                  "chip": "thermal", "name": read_text(zone / "type"),
                                  "celsius": round(milli / 1000.0, 1)})
        # hottest first, but keep CPU-ish sensors prominent
        temps.sort(key=lambda t: -t["celsius"])
        return temps[:12]

    # ---- GPU
    def _pci_gpu_names(self):
        names = []
        out = run(["lspci"], timeout=2) if shutil.which("lspci") else ""
        for line in out.splitlines():
            if re.search(r"VGA compatible controller|3D controller|Display controller", line):
                name = line.split(": ", 1)[-1]
                name = re.sub(r"\s*\(rev [^)]+\)$", "", name).strip()
                names.append(name)
        return names

    def gpus(self):
        gpus, covered_vendors = [], set()

        # NVIDIA via nvidia-smi
        if shutil.which("nvidia-smi"):
            out = run(["nvidia-smi",
                       "--query-gpu=name,utilization.gpu,memory.used,memory.total,"
                       "temperature.gpu,power.draw,clocks.sm,fan.speed,power.limit,"
                       "utilization.memory,driver_version",
                       "--format=csv,noheader,nounits"])
            for line in out.splitlines():
                f = [x.strip() for x in line.split(",")]
                if len(f) < 7:
                    continue
                f += [""] * (11 - len(f))
                def num(x):
                    try:
                        return float(x)
                    except Exception:
                        return None
                used, total = num(f[2]), num(f[3])
                gpus.append({
                    "name": f[0], "vendor": "NVIDIA", "usage": num(f[1]),
                    "vram_used": int(used * 1024 * 1024) if used is not None else None,
                    "vram_total": int(total * 1024 * 1024) if total is not None else None,
                    "vram_usage": round(100.0 * used / total, 1) if used and total else None,
                    "temp": num(f[4]), "power_w": num(f[5]), "clock_mhz": num(f[6]),
                    "fan_percent": num(f[7]), "power_limit_w": num(f[8]),
                    "mem_usage": num(f[9]), "driver": f[10] or None,
                })
            if gpus:
                covered_vendors.add("0x10de")

        # AMD via rocm-smi
        if shutil.which("rocm-smi"):
            out = run(["rocm-smi", "--showuse", "--showmeminfo", "vram",
                       "--showtemp", "--showpower", "--showproductname", "--json"], timeout=4)
            try:
                data = json.loads(out)
                for card, v in data.items():
                    if not isinstance(v, dict):
                        continue
                    def find(*keys):
                        for k, val in v.items():
                            if any(s in k.lower() for s in keys):
                                m = re.search(r"[\d.]+", str(val))
                                if m:
                                    return float(m.group())
                        return None
                    used, total = find("vram total used"), find("vram total memory")
                    name = next((str(val) for k, val in v.items()
                                 if "card series" in k.lower() or "card model" in k.lower()), "AMD GPU")
                    gpus.append({
                        "name": name, "vendor": "AMD", "usage": find("gpu use"),
                        "vram_used": int(used) if used else None,
                        "vram_total": int(total) if total else None,
                        "vram_usage": round(100.0 * used / total, 1) if used and total else None,
                        "temp": find("temperature"), "power_w": find("average graphics package power", "power"),
                        "clock_mhz": None,
                    })
                if gpus:
                    covered_vendors.add("0x1002")
            except Exception:
                pass

        # Generic DRM sysfs (AMD / Intel / others not covered above)
        vendor_names = {"0x1002": "AMD", "0x8086": "Intel", "0x10de": "NVIDIA", "0x1a03": "ASPEED"}
        pci_idx = 0
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
            dev = card / "device"
            vendor = read_text(dev / "vendor").lower()
            if not vendor or vendor in covered_vendors:
                continue
            usage = read_int(dev / "gpu_busy_percent")            # AMD
            vram_used = read_int(dev / "mem_info_vram_used")      # AMD
            vram_total = read_int(dev / "mem_info_vram_total")
            temp = None
            for hw in (dev / "hwmon").glob("hwmon*") if (dev / "hwmon").exists() else []:
                milli = read_int(hw / "temp1_input")
                if milli is not None:
                    temp = round(milli / 1000.0, 1)
            name = None
            for cand in self.gpu_names_pci:
                if vendor_names.get(vendor, "").lower() in cand.lower() or vendor == "0x8086":
                    name = cand
                    break
            if not name and pci_idx < len(self.gpu_names_pci):
                name = self.gpu_names_pci[pci_idx]
            pci_idx += 1
            gpus.append({
                "name": name or f"{vendor_names.get(vendor, 'GPU')} GPU",
                "vendor": vendor_names.get(vendor, "GPU"),
                "usage": float(usage) if usage is not None else None,
                "vram_used": vram_used, "vram_total": vram_total,
                "vram_usage": round(100.0 * vram_used / vram_total, 1)
                              if vram_used is not None and vram_total else None,
                "temp": temp, "power_w": None, "clock_mhz": None,
            })
        return gpus

    # ---- snapshot
    def snapshot(self):
        uptime = float(read_text("/proc/uptime").split()[0]) if read_text("/proc/uptime") else 0
        cpu, mem = self.cpu(), self.memory()
        storage, net = self.storage(), self.network()
        gpus, temps = self.gpus(), self.temperatures()
        ff = self.fastfetch.get()
        if ff.get("cpu_name") and len(ff["cpu_name"]) > len(cpu["name"]):
            cpu["name"] = ff["cpu_name"]  # /proc name is often more specific
        if ff.get("cores_physical"):
            cpu["cores_physical"] = int(ff["cores_physical"])
        if ff.get("cpu_freq_max_mhz") and not cpu.get("freq_max_mhz"):
            cpu["freq_max_mhz"] = round(ff["cpu_freq_max_mhz"])
        if ff.get("cpu_temp") is not None and not any(
                "cpu" in (t["label"] + t["chip"]).lower() or "k10temp" in t["chip"]
                or "coretemp" in t["chip"] for t in temps):
            temps.insert(0, {"label": "CPU", "chip": "fastfetch", "name": "CPU",
                             "celsius": round(ff["cpu_temp"], 1)})
        # Enrich / supplement GPUs with fastfetch data (names, temps, usage)
        ff_gpus = [g for g in ff.get("gpus", []) if g.get("name")]
        if gpus:
            for i, g in enumerate(gpus):
                match = next((x for x in ff_gpus
                              if x["name"].lower() in g["name"].lower()
                              or g["name"].lower() in x["name"].lower()), None)
                if match is None and i < len(ff_gpus):
                    match = ff_gpus[i]
                if match:
                    if g["usage"] is None:
                        g["usage"] = match.get("usage")
                    if g["temp"] is None:
                        g["temp"] = match.get("temp")
                    if not g.get("vram_total") and match.get("vram_total"):
                        g["vram_used"], g["vram_total"] = match["vram_used"], match["vram_total"]
                        if match["vram_used"] is not None:
                            g["vram_usage"] = round(100.0 * match["vram_used"] / match["vram_total"], 1)
                    if "GPU" == g["name"].split()[-1] and len(g["name"]) < 20:
                        g["name"] = match["name"]
        elif ff_gpus:
            for x in ff_gpus:
                gpus.append({
                    "name": x["name"], "vendor": x.get("vendor") or "GPU",
                    "usage": x.get("usage"), "temp": x.get("temp"),
                    "vram_used": x.get("vram_used"), "vram_total": x.get("vram_total"),
                    "vram_usage": round(100.0 * x["vram_used"] / x["vram_total"], 1)
                                  if x.get("vram_used") is not None and x.get("vram_total") else None,
                    "power_w": None, "clock_mhz": x.get("clock_mhz"),
                })
        cpu_temp = None
        for keys in (("package",), ("tctl",), ("cpu",), ("coretemp",), ("k10temp",), ("zenpower",)):
            hit = next((t for t in temps
                        if any(k in (t["label"] + " " + t["chip"]).lower() for k in keys)), None)
            if hit:
                cpu_temp = {"celsius": hit["celsius"], "label": hit["label"]}
                break
        return {
            "time": time.time(),
            "cpu_temperature": cpu_temp,
            "hostname": socket.gethostname(),
            "system": {"os": ff.get("os"), "kernel": ff.get("kernel"),
                       "host": ff.get("host"), "fastfetch": self.fastfetch.available},
            "uptime": uptime,
            "cpu": cpu, "memory": mem, "storage": storage,
            "network": net, "gpus": gpus, "temperatures": temps,
        }


def platform_machine():
    import platform
    return platform.machine() or "CPU"


# ---------------------------------------------------------------- sampler
class Sampler(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.collector = Collector(cfg)
        self.latest = None
        self.history = deque(maxlen=max(int(cfg["history_seconds"]), 10))
        self.lock = threading.Lock()

    def run(self):
        interval = max(self.cfg["refresh_ms"], 250) / 1000.0
        while True:
            t0 = time.monotonic()
            try:
                snap = self.collector.snapshot()
                gpu_usage = [g["usage"] for g in snap["gpus"] if g["usage"] is not None]
                point = {
                    "t": snap["time"],
                    "cpu": snap["cpu"]["usage"],
                    "memory": snap["memory"]["usage"],
                    "storage": max((s["usage"] for s in snap["storage"]), default=None),
                    "gpu": max(gpu_usage) if gpu_usage else None,
                    "down": snap["network"]["down_rate"],
                    "up": snap["network"]["up_rate"],
                }
                with self.lock:
                    self.latest = snap
                    self.history.append(point)
            except Exception as e:
                print(f"[warn] sample failed: {e}")
            time.sleep(max(interval - (time.monotonic() - t0), 0.05))


# ---------------------------------------------------------------- HTTP
def make_handler(cfg, sampler):
    cors = cfg.get("cors_origins") or ["*"]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # quiet kiosk
            pass

        def _cors_headers(self):
            origin = self.headers.get("Origin", "")
            if "*" in cors:
                allow = "*"
            elif origin in cors:
                allow = origin
            else:
                allow = cors[0] if cors else "*"
            self.send_header("Access-Control-Allow-Origin", allow)
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Vary", "Origin")

        def _send(self, code, body: bytes, ctype):
            self.send_response(code)
            self._cors_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_OPTIONS(self):
            self._send(204, b"", "text/plain")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/api", "/api/"):
                # Browsers get the API page; programs (curl/fetch) get current JSON.
                accept = self.headers.get("Accept", "")
                if "text/html" in accept:
                    f = WEB / "api.html"
                    if f.exists():
                        return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
                path = "/api/stats"
            if path in ("/api/stats", "/api/current", "/api.json", "/stats.json"):
                with sampler.lock:
                    data = sampler.latest
                if data is None:
                    return self._send(503, b'{"error":"warming up"}', "application/json")
                payload = dict(data)
                payload["config"] = {"title": cfg["title"], "refresh_ms": cfg["refresh_ms"],
                                     "history_seconds": cfg["history_seconds"], "show": cfg["show"]}
                return self._send(200, json.dumps(payload).encode(), "application/json")
            if path == "/api/history":
                with sampler.lock:
                    hist = list(sampler.history)
                return self._send(200, json.dumps(hist).encode(), "application/json")
            if path == "/healthz":
                return self._send(200, b'{"ok":true}', "application/json")
            # static files (whitelist, no directory traversal)
            name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
            if name in ("index.html", "api.html", "style.css", "app.js", "favicon.svg"):
                f = WEB / name
                if f.exists():
                    ctype = {"index.html": "text/html; charset=utf-8",
                             "api.html": "text/html; charset=utf-8",
                             "style.css": "text/css; charset=utf-8",
                             "app.js": "text/javascript; charset=utf-8",
                             "favicon.svg": "image/svg+xml"}[name]
                    return self._send(200, f.read_bytes(), ctype)
            self._send(404, b'{"error":"not found"}', "application/json")

        do_HEAD = do_GET

    return Handler


def main():
    ap = argparse.ArgumentParser(description="ENOKIOSK server monitor")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    args = ap.parse_args()

    cfg = load_config(Path(args.config))
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port

    sampler = Sampler(cfg)
    sampler.start()
    server = ThreadingHTTPServer((cfg["host"], int(cfg["port"])), make_handler(cfg, sampler))
    print(f"ENOKIOSK: http://{cfg['host']}:{cfg['port']}  (CORS: {cfg['cors_origins']})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
