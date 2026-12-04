#!/usr/bin/env python3
"""
AzurOptMod Hardware Telemetry Recorder & A/B Benchmark Comparator
Samples AzurPromilia.exe CPU, RAM (RSS/Private), and NVIDIA GPU/VRAM/Power/Clock/Temp
at 2 Hz via native NVML (ctypes, ~2.5 ms/sample, zero subprocess overhead) + psutil,
then aligns samples with MJLog pure open-world timestamps and Player.log engine stats.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import datetime
import json
import os
import pathlib
import re
import signal
import statistics
import struct
import subprocess
import sys
import time
from typing import Any

import psutil

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
GAME_ROOT = SCRIPT_DIR.parent
BENCH_DIR = SCRIPT_DIR / "benchmarks"
MJLOG_DIR = GAME_ROOT / "PersistentDataPath" / "Log"

sys.path.insert(0, str(SCRIPT_DIR))
import mod_tool  # noqa: E402

PROCESS_NAME = "azurpromilia.exe"
CSV_FIELDS = [
    "ts_epoch",
    "ts_local",
    "elapsed_s",
    "proc_cpu_pct",
    "proc_cpu_threads_eq",
    "sys_cpu_pct",
    "proc_rss_mib",
    "proc_private_mib",
    "sys_ram_used_gib",
    "proc_threads",
    "gpu_util_pct",
    "gpu_mem_ctrl_pct",
    "gpu_vram_used_mib",
    "gpu_vram_delta_mib",
    "gpu_power_w",
    "gpu_clock_mhz",
    "gpu_temp_c",
    "other_cpu_pct",
    "top_other_proc",
    "top_other_cpu_pct",
    "top_other_detail",
]
CSV_STR_FIELDS = {"ts_local", "top_other_proc", "top_other_detail"}


class SystemProcessCpuTracker:
    """Low-overhead per-process CPU% attribution using NtQuerySystemInformation (no admin needed)."""

    _IDLE_NAMES = {"system idle process", "idle"}

    def __init__(self, logical_cpus: int) -> None:
        self.logical_cpus = max(1, logical_cpus)
        self._is_x64 = ctypes.sizeof(ctypes.c_void_p) == 8
        self._ntdll = getattr(ctypes, "windll", None)
        self._ntdll = self._ntdll.ntdll if self._ntdll is not None else None
        self._buf_size = 512 * 1024
        self._prev_times: dict[int, tuple[str, float]] = {}
        self._prev_perf: float = 0.0
        self.prime()

    def _query_nt(self) -> dict[int, tuple[str, float]] | None:
        if not self._is_x64 or self._ntdll is None:
            return None
        for _ in range(6):
            buf = ctypes.create_string_buffer(self._buf_size)
            ret_len = ctypes.c_ulong(0)
            status = self._ntdll.NtQuerySystemInformation(5, buf, self._buf_size, ctypes.byref(ret_len))
            if status == 0:
                raw = buf.raw
                base_addr = ctypes.addressof(buf)
                out: dict[int, tuple[str, float]] = {}
                off = 0
                raw_len = len(raw)
                while off + 0x58 <= raw_len:
                    next_off = struct.unpack_from("<I", raw, off)[0]
                    user_t, kern_t = struct.unpack_from("<QQ", raw, off + 0x28)
                    name_len, _, name_ptr = struct.unpack_from("<HH4xQ", raw, off + 0x38)
                    pid = struct.unpack_from("<Q", raw, off + 0x50)[0]
                    if name_len > 0 and name_ptr != 0:
                        name_off = name_ptr - base_addr
                        if 0 <= name_off and name_off + name_len <= raw_len:
                            name = raw[name_off : name_off + name_len].decode("utf-16-le", errors="ignore")
                        else:
                            name = ctypes.wstring_at(name_ptr, name_len // 2)
                    else:
                        name = "System Idle Process" if pid == 0 else "System"
                    out[int(pid)] = (name, (user_t + kern_t) * 1e-7)
                    if next_off == 0:
                        break
                    off += next_off
                return out
            if (status & 0xFFFFFFFF) == 0xC0000004:
                self._buf_size = max(int(ret_len.value) + 65536, self._buf_size * 2)
                continue
            return None
        return None

    def _query_psutil(self) -> dict[int, tuple[str, float]]:
        out: dict[int, tuple[str, float]] = {}
        for proc in psutil.process_iter(["pid", "name", "cpu_times"]):
            try:
                ct = proc.info["cpu_times"]
                if ct is None:
                    continue
                name = proc.info["name"] or f"pid_{proc.info['pid']}"
                out[int(proc.info["pid"])] = (name, float(ct.user + ct.system))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return out

    def _snapshot(self) -> dict[int, tuple[str, float]]:
        res = self._query_nt()
        if res is not None:
            return res
        return self._query_psutil()

    def prime(self) -> None:
        self._prev_times = self._snapshot()
        self._prev_perf = time.perf_counter()

    def sample(self, exclude_pids: set[int]) -> tuple[str, float, str]:
        cur = self._snapshot()
        now = time.perf_counter()
        dt = now - self._prev_perf
        prev = self._prev_times
        self._prev_times = cur
        self._prev_perf = now
        if dt <= 0.05 or not prev:
            return "", 0.0, ""

        denom = dt * self.logical_cpus
        by_name: dict[str, tuple[str, float]] = {}
        for pid, (name, cur_t) in cur.items():
            if pid == 0 or pid in exclude_pids:
                continue
            key = name.lower()
            if key in self._IDLE_NAMES or key == PROCESS_NAME:
                continue
            old = prev.get(pid)
            if old is None:
                continue
            delta = cur_t - old[1]
            if delta <= 0.0:
                continue
            pct = min(100.0, (delta / denom) * 100.0)
            if key in by_name:
                by_name[key] = (by_name[key][0], min(100.0, by_name[key][1] + pct))
            else:
                by_name[key] = (name, pct)

        ranked = sorted(by_name.values(), key=lambda x: x[1], reverse=True)
        if not ranked or ranked[0][1] < 0.3:
            return "", 0.0, ""
        top_name, top_pct = ranked[0]
        detail = "|".join(f"{nm}:{val:.1f}%" for nm, val in ranked[:3] if val >= 1.0)
        if not detail:
            detail = f"{top_name}:{top_pct:.1f}%"
        return top_name, round(top_pct, 2), detail


class _NvmlUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMem(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class GpuSampler:
    """Low-overhead NVIDIA GPU telemetry sampler via nvml.dll with nvidia-smi fallback."""

    def __init__(self) -> None:
        self._nvml = None
        self._handle = ctypes.c_void_p()
        self.gpu_name = "Unknown GPU"
        self.vram_total_mib = 0.0
        self._init_nvml()

    def _init_nvml(self) -> None:
        candidates = [
            r"C:\Windows\System32\nvml.dll",
            r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll",
        ]
        dll_path = next((p for p in candidates if os.path.exists(p)), None)
        if not dll_path:
            return
        try:
            lib = ctypes.CDLL(dll_path)
            if lib.nvmlInit_v2() != 0:
                return
            handle = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                lib.nvmlShutdown()
                return
            self._nvml = lib
            self._handle = handle
            name_buf = ctypes.create_string_buffer(128)
            if lib.nvmlDeviceGetName(handle, name_buf, 128) == 0:
                self.gpu_name = name_buf.value.decode("utf-8", errors="ignore").strip()
            mem = _NvmlMem()
            if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
                self.vram_total_mib = mem.total / 1048576.0
        except Exception:
            self._nvml = None

    def sample(self) -> dict[str, float]:
        if self._nvml is not None:
            try:
                util = _NvmlUtil()
                mem = _NvmlMem()
                pwr = ctypes.c_uint(0)
                clk = ctypes.c_uint(0)
                temp = ctypes.c_uint(0)
                rc_u = self._nvml.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util))
                rc_m = self._nvml.nvmlDeviceGetMemoryInfo(self._handle, ctypes.byref(mem))
                rc_p = self._nvml.nvmlDeviceGetPowerUsage(self._handle, ctypes.byref(pwr))
                rc_c = self._nvml.nvmlDeviceGetClockInfo(self._handle, 0, ctypes.byref(clk))
                rc_t = self._nvml.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(temp))
                return {
                    "gpu_util_pct": float(util.gpu) if rc_u == 0 else -1.0,
                    "gpu_mem_ctrl_pct": float(util.memory) if rc_u == 0 else -1.0,
                    "gpu_vram_used_mib": round(mem.used / 1048576.0, 1) if rc_m == 0 else -1.0,
                    "gpu_power_w": round(pwr.value / 1000.0, 1) if rc_p == 0 else -1.0,
                    "gpu_clock_mhz": float(clk.value) if rc_c == 0 else -1.0,
                    "gpu_temp_c": float(temp.value) if rc_t == 0 else -1.0,
                }
            except Exception:
                pass
        return self._sample_smi_fallback()

    def _sample_smi_fallback(self) -> dict[str, float]:
        try:
            r = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=utilization.gpu,utilization.memory,memory.used,power.draw,clocks.gr,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if r.returncode == 0 and r.stdout.strip():
                parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
                if len(parts) >= 6:
                    return {
                        "gpu_util_pct": float(parts[0]),
                        "gpu_mem_ctrl_pct": float(parts[1]),
                        "gpu_vram_used_mib": float(parts[2]),
                        "gpu_power_w": float(parts[3]),
                        "gpu_clock_mhz": float(parts[4]),
                        "gpu_temp_c": float(parts[5]),
                    }
        except Exception:
            pass
        return {
            "gpu_util_pct": -1.0,
            "gpu_mem_ctrl_pct": -1.0,
            "gpu_vram_used_mib": -1.0,
            "gpu_power_w": -1.0,
            "gpu_clock_mhz": -1.0,
            "gpu_temp_c": -1.0,
        }

    def close(self) -> None:
        if self._nvml is not None:
            try:
                self._nvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml = None


def detect_live_profile() -> str:
    try:
        loaded = mod_tool.load_and_verify_backup()
        if loaded is None:
            return "stock"
        meta, orig_boot, orig_ggm = loaded
        state_data = None
        if mod_tool.STATE_FILE.exists():
            try:
                state_data = json.loads(mod_tool.STATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                state_data = None
        info = mod_tool.classify_live_files(
            meta,
            orig_boot,
            orig_ggm,
            GAME_ROOT / mod_tool.BOOT_CONFIG_REL,
            GAME_ROOT / mod_tool.GGM_REL,
            state_data,
        )
        overall = info.get("overall", "unknown")
        if overall == "stock":
            return "stock"
        if overall.startswith("profile:"):
            return overall.split(":", 1)[1]
        return overall.replace(":", "_")
    except Exception:
        return "unknown"


def find_game_process() -> psutil.Process | None:
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name == PROCESS_NAME:
                return proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def _hms_to_sec(hms: str) -> float:
    h, m, s = hms.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(len(ordered) - 1, lo + 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _summarize_series(rows: list[dict[str, float]], key: str) -> dict[str, float]:
    vals = [r[key] for r in rows if r.get(key, -1.0) >= 0.0]
    if not vals:
        return {"mean": 0.0, "p95": 0.0, "max": 0.0, "min": 0.0}
    return {
        "mean": round(statistics.fmean(vals), 2),
        "p95": round(_percentile(vals, 95.0), 2),
        "max": round(max(vals), 2),
        "min": round(min(vals), 2),
    }


def _find_matching_mjlog(start_epoch: float, end_epoch: float) -> pathlib.Path | None:
    if not MJLOG_DIR.exists():
        return None
    candidates = sorted(
        MJLOG_DIR.glob("MJLog_*.log"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for p in candidates[:8]:
        mt = p.stat().st_mtime
        if start_epoch - 15 <= mt <= end_epoch + 30:
            return p
    return None


def parse_engine_logs(start_epoch: float, end_epoch: float) -> dict[str, Any]:
    """Parse Player.log and matching MJLog for FPS, load time, allocator stats, and pure open-world intervals."""
    out: dict[str, Any] = {
        "player_log_matched": False,
        "mjlog_name": None,
        "allocator": None,
        "async_pso": None,
        "load_time_ms": None,
        "pure_world_dt_s": 0.0,
        "pure_world_frames": 0,
        "pure_world_fps": None,
        "pure_world_segments": [],
        "unload_count": 0,
        "unload_avg_ms": None,
        "unload_max_ms": None,
        "max_loaded_objects": None,
        "bucket_used_blocks": None,
        "bucket_failed": None,
        "cache_main_blocks": None,
        "cache_main_overflow": None,
        "temp_main_peak_mb": None,
        "temp_main_overflow": None,
        "mimalloc_purged": None,
        "mimalloc_commits": None,
        "mimalloc_peak_rss": None,
    }

    pl_path = mod_tool.PLAYER_LOG
    if not pl_path.exists():
        return out
    pl_mtime = pl_path.stat().st_mtime
    if not (start_epoch - 15 <= pl_mtime <= end_epoch + 30):
        return out

    out["player_log_matched"] = True
    pl_text = pl_path.read_text(encoding="utf-8", errors="ignore")
    pl_lines = pl_text.splitlines()

    for line in pl_lines[:60]:
        if "Player Main Allocator:" in line:
            m = re.search(r"Player Main Allocator:\s*(\S+)", line)
            if m:
                out["allocator"] = m.group(1)
        elif "D3D11 Shader Runtime Async PSO:" in line:
            m = re.search(r"D3D11 Shader Runtime Async PSO:\s*(\w+)", line)
            if m:
                out["async_pso"] = m.group(1)

    m_def = re.search(r"\[ALLOC_DEFAULT_MAIN\]\s+Peak usage frame count:\s*([^\r\n]+)", pl_text)
    total_frames = (
        sum(int(x) for x in re.findall(r":\s*(\d+)\s*frames", m_def.group(1)))
        if m_def
        else 0
    )

    unloads = [
        float(x)
        for x in re.findall(r"Total:\s+(\d+(?:\.\d+)?)\s+ms\s+\(FindLiveObjects:", pl_text)
    ]
    if unloads:
        out["unload_count"] = len(unloads)
        out["unload_avg_ms"] = round(statistics.fmean(unloads), 1)
        out["unload_max_ms"] = round(max(unloads), 1)

    los = [int(x) for x in re.findall(r"Loaded Objects now:\s*(\d+)", pl_text)]
    if los:
        out["max_loaded_objects"] = max(los)

    sections, buckets = mod_tool.parse_allocator_sections(pl_lines)
    if buckets:
        body = "\n".join(buckets[0][1])
        mb = re.search(r"Used Block count\s+(\d+)", body)
        fails = sum(int(x) for x in re.findall(r"Failed count:\s+(\d+)", body))
        out["bucket_used_blocks"] = int(mb.group(1)) if mb else None
        out["bucket_failed"] = fails

    if "ALLOC_CACHEOBJECTS_MAIN" in sections:
        cbody = "\n".join(sections["ALLOC_CACHEOBJECTS_MAIN"])
        mb = re.search(r"Peak Block count\s+(\d+)", cbody)
        ml = re.search(r"Peak Large allocation bytes\s+([^\r\n]+)", cbody)
        out["cache_main_blocks"] = int(mb.group(1)) if mb else None
        out["cache_main_overflow"] = ml.group(1).strip() if ml else None

    if "ALLOC_TEMP_MAIN" in sections:
        tbody = "\n".join(sections["ALLOC_TEMP_MAIN"])
        mp = re.search(r"Peak Allocated Bytes\s+([\d.]+)\s*(KB|MB|GB|B)", tbody)
        mo = re.search(r"Overflow Count\s+(\d+)", tbody)
        if mp:
            val = float(mp.group(1))
            unit = mp.group(2)
            mult = {"B": 1 / 1048576, "KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}[unit]
            out["temp_main_peak_mb"] = round(val * mult, 1)
        out["temp_main_overflow"] = int(mo.group(1)) if mo else None

    if "ALLOC_DEFAULT_MAIN" in sections:
        dbody = "\n".join(sections["ALLOC_DEFAULT_MAIN"])
        mp = re.search(r"purged\s*:\s*([^\r\n]+)", dbody)
        mc = re.search(r"commits\s*:\s*([^\r\n]+)", dbody)
        mr = re.search(r"peak rss:\s*([^,\r\n]+)", dbody)
        if mp:
            out["mimalloc_purged"] = mp.group(1).strip()
        if mc:
            out["mimalloc_commits"] = mc.group(1).strip()
        if mr:
            out["mimalloc_peak_rss"] = mr.group(1).strip()

    mj_path = _find_matching_mjlog(start_epoch, end_epoch)
    if mj_path:
        out["mjlog_name"] = mj_path.name
        mj_lines = mj_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        loads = [l for l in mj_lines if "切换场景流程完成" in l]
        quits = [
            re.match(r"^\[(\d\d:\d\d:\d\d\.\d+)\]", l).group(1)
            for l in mj_lines
            if "game quitting" in l and re.match(r"^\[(\d\d:\d\d:\d\d\.\d+)\]", l)
        ]
        if loads and quits and total_frames > 0:
            last_load = loads[-1]
            ml_ts = re.match(r"^\[(\d\d:\d\d:\d\d\.\d+)\]", last_load)
            ml_fr = re.search(r"\[帧:(\d+)\]", last_load)
            ml_ms = re.search(r"总计加载时长:(\d+)ms", last_load)
            if ml_ms:
                out["load_time_ms"] = int(ml_ms.group(1))
            if ml_ts and ml_fr:
                lt = ml_ts.group(1)
                lf = int(ml_fr.group(1))
                quit_t = quits[-1]
                segs: list[dict[str, Any]] = []
                cur_start = (lt, _hms_to_sec(lt), lf)
                world_visible = True
                for line in mj_lines:
                    mt = re.match(r"^\[(\d\d:\d\d:\d\d\.\d+)\]", line)
                    if not mt:
                        continue
                    ts = mt.group(1)
                    sec = _hms_to_sec(ts)
                    if sec <= _hms_to_sec(lt):
                        continue
                    if "BRGRequest scene=unity_forestfield_art, target=False" in line and world_visible:
                        mf = re.search(r"frame=(\d+)", line)
                        if mf:
                            segs.append(
                                {
                                    "start": cur_start[0],
                                    "end": ts,
                                    "dt_s": round(sec - cur_start[1], 2),
                                    "frames": int(mf.group(1)) - cur_start[2],
                                }
                            )
                            world_visible = False
                    elif "BRGRequest scene=unity_forestfield_art, target=True" in line and not world_visible:
                        mf = re.search(r"frame=(\d+)", line)
                        if mf:
                            cur_start = (ts, sec, int(mf.group(1)))
                            world_visible = True
                if world_visible:
                    dt_end = _hms_to_sec(quit_t) - cur_start[1]
                    if dt_end < 0:
                        dt_end += 86400.0
                    segs.append(
                        {
                            "start": cur_start[0],
                            "end": quit_t,
                            "dt_s": round(dt_end, 2),
                            "frames": total_frames - cur_start[2],
                        }
                    )
                pure_dt = sum(s["dt_s"] for s in segs if s["dt_s"] > 0)
                pure_df = sum(s["frames"] for s in segs if s["dt_s"] > 0)
                out["pure_world_segments"] = segs
                out["pure_world_dt_s"] = round(pure_dt, 2)
                out["pure_world_frames"] = pure_df
                if pure_dt > 0:
                    out["pure_world_fps"] = round(pure_df / pure_dt, 2)
    return out


def filter_open_world_samples(
    rows: list[dict[str, Any]], segments: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if not segments:
        return rows
    ranges = [(_hms_to_sec(s["start"]), _hms_to_sec(s["end"])) for s in segments if s["dt_s"] > 0]
    filtered = []
    for row in rows:
        t_sec = _hms_to_sec(row["ts_local"])
        for s0, s1 in ranges:
            if s0 <= s1:
                if s0 <= t_sec <= s1:
                    filtered.append(row)
                    break
            else:
                if t_sec >= s0 or t_sec <= s1:
                    filtered.append(row)
                    break
    return filtered if len(filtered) >= 5 else rows


def compute_hw_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    num_rows = []
    for r in rows:
        item: dict[str, float] = {}
        for k in CSV_FIELDS:
            if k in CSV_STR_FIELDS:
                continue
            val = r.get(k)
            if val is None or val == "":
                if k == "other_cpu_pct":
                    item[k] = round(max(0.0, float(r.get("sys_cpu_pct", 0.0)) - float(r.get("proc_cpu_pct", 0.0))), 2)
                else:
                    item[k] = 0.0
            else:
                item[k] = float(val)
        num_rows.append(item)

    # Aggregate external background CPU consumers across all samples in this window
    proc_agg: dict[str, dict[str, Any]] = {}
    spike_events: list[dict[str, Any]] = []
    n_rows = max(1, len(rows))
    for r, nr in zip(rows, num_rows):
        other_pct = nr["other_cpu_pct"]
        gpu_u = nr["gpu_util_pct"]
        is_spike = other_pct >= 25.0
        is_dip = 0.0 <= gpu_u <= 40.0
        top_name = str(r.get("top_other_proc") or "").strip()
        detail = str(r.get("top_other_detail") or "").strip()

        parsed_entries: list[tuple[str, float]] = []
        if detail:
            for part in detail.split("|"):
                if ":" in part:
                    nm, pv = part.rsplit(":", 1)
                    try:
                        parsed_entries.append((nm.strip(), float(pv.rstrip("%"))))
                    except ValueError:
                        pass
        elif top_name:
            parsed_entries.append((top_name, nr["top_other_cpu_pct"]))

        for idx, (nm, pct) in enumerate(parsed_entries):
            if not nm:
                continue
            key = nm.lower()
            rec = proc_agg.setdefault(
                key,
                {
                    "name": nm,
                    "top1_samples": 0,
                    "seen_samples": 0,
                    "spike_samples": 0,
                    "gpu_dip_samples": 0,
                    "sum_pct": 0.0,
                    "peak_pct": 0.0,
                },
            )
            rec["seen_samples"] += 1
            if idx == 0:
                rec["top1_samples"] += 1
            if is_spike:
                rec["spike_samples"] += 1
            if is_dip:
                rec["gpu_dip_samples"] += 1
            rec["sum_pct"] += pct
            if pct > rec["peak_pct"]:
                rec["peak_pct"] = pct

        if (is_spike or (is_dip and other_pct >= 15.0)) and (top_name or detail):
            spike_events.append(
                {
                    "ts_local": r.get("ts_local", ""),
                    "elapsed_s": nr["elapsed_s"],
                    "other_cpu_pct": round(other_pct, 1),
                    "gpu_util_pct": round(gpu_u, 0),
                    "top_other_detail": detail or f"{top_name}:{nr['top_other_cpu_pct']:.1f}%",
                }
            )

    top_consumers = []
    for rec in sorted(
        proc_agg.values(),
        key=lambda x: (x["spike_samples"], x["sum_pct"], x["peak_pct"]),
        reverse=True,
    )[:5]:
        top_consumers.append(
            {
                "name": rec["name"],
                "top1_samples": rec["top1_samples"],
                "seen_samples": rec["seen_samples"],
                "spike_samples": rec["spike_samples"],
                "gpu_dip_samples": rec["gpu_dip_samples"],
                "mean_pct": round(rec["sum_pct"] / n_rows, 2),
                "peak_pct": round(rec["peak_pct"], 1),
            }
        )
    spike_events.sort(key=lambda x: (-x["other_cpu_pct"], x["gpu_util_pct"]))

    return {
        "samples": len(num_rows),
        "proc_cpu_pct": _summarize_series(num_rows, "proc_cpu_pct"),
        "proc_cpu_threads_eq": _summarize_series(num_rows, "proc_cpu_threads_eq"),
        "sys_cpu_pct": _summarize_series(num_rows, "sys_cpu_pct"),
        "other_cpu_pct": _summarize_series(num_rows, "other_cpu_pct"),
        "proc_rss_mib": _summarize_series(num_rows, "proc_rss_mib"),
        "proc_private_mib": _summarize_series(num_rows, "proc_private_mib"),
        "sys_ram_used_gib": _summarize_series(num_rows, "sys_ram_used_gib"),
        "gpu_util_pct": _summarize_series(num_rows, "gpu_util_pct"),
        "gpu_mem_ctrl_pct": _summarize_series(num_rows, "gpu_mem_ctrl_pct"),
        "gpu_vram_used_mib": _summarize_series(num_rows, "gpu_vram_used_mib"),
        "gpu_vram_delta_mib": _summarize_series(num_rows, "gpu_vram_delta_mib"),
        "gpu_power_w": _summarize_series(num_rows, "gpu_power_w"),
        "gpu_clock_mhz": _summarize_series(num_rows, "gpu_clock_mhz"),
        "gpu_temp_c": _summarize_series(num_rows, "gpu_temp_c"),
        "top_other_consumers": top_consumers,
        "top_other_spikes": spike_events[:8],
    }


def print_run_summary(summary: dict[str, Any]) -> None:
    profile = summary["profile"]
    label = summary["label"]
    hw = summary["hw_open_world"] if summary["hw_open_world"]["samples"] > 0 else summary["hw_full"]
    scope = "纯大世界时段" if summary["used_open_world_window"] else "全程运行"
    eng = summary["engine"]

    print(f"\n==================== 采集汇总: {label} ({profile}) ====================")
    print(f"  统计范围       : {scope} ({hw['samples']} 采样点, 间隔 {summary['interval_s']}s)")
    print(f"  硬件环境       : {summary['cpu_threads']} 逻辑核 / {summary['ram_total_gib']:.1f} GiB RAM / {summary['gpu_name']}")
    if eng.get("pure_world_fps") is not None:
        print(
            f"  引擎性能       : 大世界均帧 {eng['pure_world_fps']:.2f} FPS "
            f"({eng['pure_world_dt_s']}s), 进图加载 {eng.get('load_time_ms')} ms, "
            f"Unload峰值 {eng.get('unload_max_ms')} ms"
        )
        print(
            f"  分配器健康     : Allocator={eng.get('allocator')}, Bucket失败={eng.get('bucket_failed')}, "
            f"CacheMain溢出={eng.get('cache_main_overflow')}, TempMain溢出={eng.get('temp_main_overflow')}"
        )
    print(
        f"  CPU (游戏进程) : 均值 {hw['proc_cpu_pct']['mean']:.1f}% ({hw['proc_cpu_threads_eq']['mean']:.2f} 核) "
        f"| P95 {hw['proc_cpu_pct']['p95']:.1f}% | 峰值 {hw['proc_cpu_pct']['max']:.1f}%"
    )
    print(
        f"  CPU (整机)     : 均值 {hw['sys_cpu_pct']['mean']:.1f}% | P95 {hw['sys_cpu_pct']['p95']:.1f}% | 峰值 {hw['sys_cpu_pct']['max']:.1f}%"
    )
    if "other_cpu_pct" in hw:
        print(
            f"  CPU (非游戏后台): 均值 {hw['other_cpu_pct']['mean']:.1f}% | P95 {hw['other_cpu_pct']['p95']:.1f}% | 峰值 {hw['other_cpu_pct']['max']:.1f}%"
        )
    consumers = hw.get("top_other_consumers") or []
    if consumers:
        print("  后台高占用 Top5:")
        for c in consumers:
            print(
                f"    - {c['name']:24s} 均 {c['mean_pct']:4.1f}% | 峰 {c['peak_pct']:4.1f}% "
                f"| 登顶 {c['top1_samples']:3d}次 | 尖峰(>25%) {c['spike_samples']:3d}次 | GPU谷底(<=40%) {c['gpu_dip_samples']:3d}次"
            )
    print(
        f"  内存 (物理RSS) : 均值 {hw['proc_rss_mib']['mean']/1024:.2f} GiB | P95 {hw['proc_rss_mib']['p95']/1024:.2f} GiB | 峰值 {hw['proc_rss_mib']['max']/1024:.2f} GiB"
    )
    print(
        f"  内存 (专用提交): 均值 {hw['proc_private_mib']['mean']/1024:.2f} GiB | 峰值 {hw['proc_private_mib']['max']/1024:.2f} GiB "
        f"| 整机峰值 {hw['sys_ram_used_gib']['max']:.2f} GiB"
    )
    print(
        f"  GPU 核心占用   : 均值 {hw['gpu_util_pct']['mean']:.1f}% | P95 {hw['gpu_util_pct']['p95']:.1f}% | 峰值 {hw['gpu_util_pct']['max']:.1f}% "
        f"(显存控制器均值 {hw['gpu_mem_ctrl_pct']['mean']:.1f}%)"
    )
    print(
        f"  GPU 显存占用   : 总显存均值 {hw['gpu_vram_used_mib']['mean']:.0f} MiB (峰值 {hw['gpu_vram_used_mib']['max']:.0f} MiB) "
        f"| 游戏净增量均值 {hw['gpu_vram_delta_mib']['mean']:.0f} MiB (峰值 {hw['gpu_vram_delta_mib']['max']:.0f} MiB)"
    )
    print(
        f"  GPU 功耗/频率  : 功耗均值 {hw['gpu_power_w']['mean']:.1f} W (峰值 {hw['gpu_power_w']['max']:.1f} W) "
        f"| 频率均值 {hw['gpu_clock_mhz']['mean']:.0f} MHz | 温度均值 {hw['gpu_temp_c']['mean']:.1f} °C"
    )
    print(f"  数据已保存     : {summary['summary_path']}")


def cmd_record(label: str | None, interval: float, max_seconds: float | None = None) -> int:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    profile = detect_live_profile()
    run_label = label.strip() if label else profile
    logical_cpus = psutil.cpu_count(logical=True) or 1
    ram_total_gib = psutil.virtual_memory().total / 1073741824.0

    gpu = GpuSampler()
    stop_flag = False

    def _on_sigint(_sig: int, _frame: Any) -> None:
        nonlocal stop_flag
        stop_flag = True

    signal.signal(signal.SIGINT, _on_sigint)

    try:
        proc = find_game_process()
        idle_vram_samples: list[float] = []
        if proc is None:
            print(f"[Monitor] 当前磁盘实测 Mod 状态: {profile} (本次标签: {run_label})")
            print(f"[Monitor] 检测到显卡: {gpu.gpu_name} ({gpu.vram_total_mib:.0f} MiB), {logical_cpus} 逻辑核, {ram_total_gib:.1f} GiB 内存")
            for _ in range(3):
                g = gpu.sample()
                if g["gpu_vram_used_mib"] >= 0:
                    idle_vram_samples.append(g["gpu_vram_used_mib"])
                time.sleep(0.15)
            idle_vram_mib = round(statistics.fmean(idle_vram_samples), 1) if idle_vram_samples else 0.0
            print(f"[Monitor] 空闲基线显存: {idle_vram_mib:.0f} MiB。现在请启动游戏，检测到 AzurPromilia.exe 后自动开始采集（Ctrl+C 取消）...")
            while proc is None and not stop_flag:
                time.sleep(0.5)
                proc = find_game_process()
            if proc is None:
                print("[Monitor] 已取消等待。")
                return 1
        else:
            idle_vram_mib = 0.0
            print(f"[Monitor] 游戏已在运行 (PID={proc.pid}, Mod状态={profile})，立即附着开始采集（Ctrl+C 手动结束）...")

        start_epoch = time.time()
        stamp = datetime.datetime.fromtimestamp(start_epoch).strftime("%Y%m%d_%H%M%S")
        safe_label = re.sub(r"[^A-Za-z0-9_\-]+", "_", run_label).strip("_") or profile
        base_name = f"{stamp}_{safe_label}"
        csv_path = BENCH_DIR / f"{base_name}.csv"
        summary_path = BENCH_DIR / f"{base_name}.summary.json"

        print(f"[Monitor] 已附着 AzurPromilia.exe (PID={proc.pid}) -> 正在每 {interval:.1f}s 采集一次，游戏退出后自动生成报告...")

        psutil.cpu_percent(interval=None)
        try:
            proc.cpu_percent(interval=None)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        proc_tracker = SystemProcessCpuTracker(logical_cpus)
        exclude_pids = {proc.pid, os.getpid()}

        rows: list[dict[str, Any]] = []
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            writer.writeheader()
            next_tick = time.perf_counter() + interval
            tick_count = 0

            while not stop_flag:
                now_perf = time.perf_counter()
                sleep_s = next_tick - now_perf
                if sleep_s > 0:
                    time.sleep(sleep_s)
                next_tick += interval

                try:
                    if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                        break
                    raw_cpu = proc.cpu_percent(interval=None)
                    mem_info = proc.memory_info()
                    num_threads = proc.num_threads()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    break

                now_epoch = time.time()
                elapsed = now_epoch - start_epoch
                sys_cpu = psutil.cpu_percent(interval=None)
                proc_cpu_pct = round(raw_cpu / logical_cpus, 2)
                other_cpu_pct = round(max(0.0, sys_cpu - proc_cpu_pct), 2)
                top_other_proc, top_other_cpu_pct, top_other_detail = proc_tracker.sample(exclude_pids)
                vm = psutil.virtual_memory()
                g = gpu.sample()
                vram_used = g["gpu_vram_used_mib"]
                vram_delta = (
                    round(max(0.0, vram_used - idle_vram_mib), 1)
                    if (vram_used >= 0 and idle_vram_mib > 0)
                    else vram_used
                )

                row = {
                    "ts_epoch": round(now_epoch, 3),
                    "ts_local": datetime.datetime.fromtimestamp(now_epoch).strftime("%H:%M:%S.%f")[:-3],
                    "elapsed_s": round(elapsed, 2),
                    "proc_cpu_pct": proc_cpu_pct,
                    "proc_cpu_threads_eq": round(raw_cpu / 100.0, 2),
                    "sys_cpu_pct": round(sys_cpu, 2),
                    "proc_rss_mib": round(mem_info.rss / 1048576.0, 1),
                    "proc_private_mib": round(getattr(mem_info, "private", mem_info.vms) / 1048576.0, 1),
                    "sys_ram_used_gib": round(vm.used / 1073741824.0, 2),
                    "proc_threads": num_threads,
                    "gpu_util_pct": g["gpu_util_pct"],
                    "gpu_mem_ctrl_pct": g["gpu_mem_ctrl_pct"],
                    "gpu_vram_used_mib": vram_used,
                    "gpu_vram_delta_mib": vram_delta,
                    "gpu_power_w": g["gpu_power_w"],
                    "gpu_clock_mhz": g["gpu_clock_mhz"],
                    "gpu_temp_c": g["gpu_temp_c"],
                    "other_cpu_pct": other_cpu_pct,
                    "top_other_proc": top_other_proc,
                    "top_other_cpu_pct": top_other_cpu_pct,
                    "top_other_detail": top_other_detail,
                }
                rows.append(row)
                writer.writerow(row)
                tick_count += 1
                if tick_count % 10 == 0:
                    fh.flush()
                    extra_bg = (
                        f" 后台={row['other_cpu_pct']:.0f}%({row['top_other_proc']} {row['top_other_cpu_pct']:.0f}%)"
                        if row["other_cpu_pct"] >= 15.0 and row["top_other_proc"]
                        else ""
                    )
                    print(
                        f"  [{row['elapsed_s']:6.1f}s] CPU={row['proc_cpu_pct']:4.1f}%({row['proc_cpu_threads_eq']:.1f}核) "
                        f"RAM={row['proc_rss_mib']/1024:.2f}GiB(私{row['proc_private_mib']/1024:.2f}G) "
                        f"GPU={row['gpu_util_pct']:4.0f}% VRAM={row['gpu_vram_used_mib']:.0f}MiB {row['gpu_power_w']:.0f}W{extra_bg}",
                        flush=True,
                    )
                if max_seconds is not None and elapsed >= max_seconds:
                    break
            fh.flush()

        end_epoch = time.time()
        print("\n[Monitor] 检测到游戏已退出，等待 2 秒待 Player.log / MJLog 落盘后自动汇总...")
        time.sleep(2.0)

        engine = parse_engine_logs(start_epoch, end_epoch)
        ow_rows = filter_open_world_samples(rows, engine.get("pure_world_segments", []))
        used_ow = bool(engine.get("pure_world_segments")) and len(ow_rows) >= 5 and len(ow_rows) < len(rows)

        summary = {
            "version": 1,
            "run_id": base_name,
            "label": run_label,
            "profile": profile,
            "start_iso": datetime.datetime.fromtimestamp(start_epoch).isoformat(timespec="seconds"),
            "end_iso": datetime.datetime.fromtimestamp(end_epoch).isoformat(timespec="seconds"),
            "duration_s": round(end_epoch - start_epoch, 2),
            "interval_s": interval,
            "cpu_threads": logical_cpus,
            "ram_total_gib": round(ram_total_gib, 2),
            "gpu_name": gpu.gpu_name,
            "gpu_vram_total_mib": round(gpu.vram_total_mib, 1),
            "idle_vram_mib": idle_vram_mib,
            "csv_path": str(csv_path),
            "summary_path": str(summary_path),
            "used_open_world_window": used_ow,
            "engine": engine,
            "hw_full": compute_hw_stats(rows),
            "hw_open_world": compute_hw_stats(ow_rows),
        }
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print_run_summary(summary)
        return 0
    finally:
        gpu.close()


def load_all_summaries() -> list[dict[str, Any]]:
    if not BENCH_DIR.exists():
        return []
    out = []
    for p in sorted(BENCH_DIR.glob("*.summary.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    return out


def cmd_list() -> int:
    runs = load_all_summaries()
    if not runs:
        print(f"[List] 尚未在 {BENCH_DIR} 找到任何采集记录。请先双击「性能监控采集.bat」跑一轮。")
        return 0
    print(f"=== 已保存的性能采集记录 ({len(runs)} 条) ===")
    for r in runs:
        hw = r["hw_open_world"] if r.get("used_open_world_window") else r["hw_full"]
        fps = r["engine"].get("pure_world_fps")
        fps_str = f"{fps:.1f} FPS" if fps is not None else "N/A"
        print(
            f"  {r['run_id']:28s} | profile={r['profile']:10s} | {fps_str:10s} | "
            f"CPU={hw['proc_cpu_pct']['mean']:4.1f}% | RAM={hw['proc_rss_mib']['mean']/1024:.2f}GiB | "
            f"GPU={hw['gpu_util_pct']['mean']:4.1f}% | VRAM={hw['gpu_vram_used_mib']['mean']:.0f}MiB"
        )
    return 0


def _resolve_run(runs: list[dict[str, Any]], token: str) -> dict[str, Any]:
    for r in reversed(runs):
        if r["run_id"] == token or r["label"] == token or r["profile"] == token or token in r["run_id"]:
            return r
    raise SystemExit(f"[错误] 未找到匹配的采集记录: {token}")


def _load_csv_rows(csv_path: str) -> list[dict[str, float]]:
    out = []
    p = pathlib.Path(csv_path)
    if not p.exists():
        return out
    with p.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            parsed: dict[str, float] = {}
            for k in CSV_FIELDS:
                if k in CSV_STR_FIELDS:
                    continue
                val = row.get(k)
                parsed[k] = float(val) if (val is not None and val != "") else 0.0
            out.append(parsed)
    return out


def generate_comparison_chart(run_a: dict[str, Any], run_b: dict[str, Any], out_png: pathlib.Path) -> pathlib.Path | None:
    try:
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        import numpy as np
    except ImportError:
        return None

    for fp in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(fp):
            font_manager.fontManager.addfont(fp)
    plt.rcParams["font.family"] = "Microsoft YaHei"
    plt.rcParams["axes.unicode_minus"] = False

    BG, CARD, BORDER, TEXT, MUTED = "#0F172A", "#1E293B", "#334155", "#F8FAFC", "#94A3B8"
    COL_A, COL_B, COL_A2, COL_B2 = "#F43F5E", "#10B981", "#FB923C", "#38BDF8"

    hw_a = run_a["hw_open_world"] if run_a.get("used_open_world_window") else run_a["hw_full"]
    hw_b = run_b["hw_open_world"] if run_b.get("used_open_world_window") else run_b["hw_full"]
    rows_a = _load_csv_rows(run_a["csv_path"])
    rows_b = _load_csv_rows(run_b["csv_path"])

    name_a = f"{run_a['label']} ({run_a['profile']})"
    name_b = f"{run_b['label']} ({run_b['profile']})"

    fig, axes = plt.subplots(2, 2, figsize=(15, 9.2), dpi=180)
    fig.patch.set_facecolor(BG)
    fig.suptitle(
        f"实机同路线硬件占用对比：{name_a}  vs  {name_b}",
        fontsize=15.5,
        fontweight="bold",
        color=TEXT,
        y=0.965,
    )
    fps_a = run_a["engine"].get("pure_world_fps")
    fps_b = run_b["engine"].get("pure_world_fps")
    subtitle = f"GPU: {run_b['gpu_name']}  |  CPU: {run_b['cpu_threads']} 线程  |  RAM: {run_b['ram_total_gib']:.0f} GiB"
    if fps_a is not None and fps_b is not None:
        subtitle += f"  |  大世界均帧: {fps_a:.1f} → {fps_b:.1f} FPS ({fps_b - fps_a:+.1f} FPS)"
    fig.text(0.5, 0.928, subtitle, ha="center", va="center", fontsize=10, color=MUTED)

    def style_ax(ax: Any, title: str, ylabel: str) -> None:
        ax.set_facecolor(CARD)
        ax.set_title(title, color=TEXT, fontsize=11.5, fontweight="bold", pad=10)
        ax.set_ylabel(ylabel, color=MUTED, fontsize=9.5)
        ax.tick_params(colors=MUTED, labelsize=8.8)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            ax.spines[sp].set_color(BORDER)
        ax.grid(axis="y", color=BORDER, linestyle="--", alpha=0.4)

    ax1 = axes[0, 0]
    style_ax(ax1, "① 核心均值对比（纯大世界窗口）", "数值")
    cats = ["进程CPU%", "GPU占用%", "物理内存\n(GiB)", "专用提交\n(GiB)", "总显存\n(GiB)"]
    va = [
        hw_a["proc_cpu_pct"]["mean"],
        hw_a["gpu_util_pct"]["mean"],
        hw_a["proc_rss_mib"]["mean"] / 1024.0,
        hw_a["proc_private_mib"]["mean"] / 1024.0,
        hw_a["gpu_vram_used_mib"]["mean"] / 1024.0,
    ]
    vb = [
        hw_b["proc_cpu_pct"]["mean"],
        hw_b["gpu_util_pct"]["mean"],
        hw_b["proc_rss_mib"]["mean"] / 1024.0,
        hw_b["proc_private_mib"]["mean"] / 1024.0,
        hw_b["gpu_vram_used_mib"]["mean"] / 1024.0,
    ]
    x = np.arange(len(cats))
    w = 0.36
    ba = ax1.bar(x - w / 2, va, width=w, color=COL_A, label=name_a, zorder=3)
    bb = ax1.bar(x + w / 2, vb, width=w, color=COL_B, label=name_b, zorder=3)
    ax1.set_xticks(x)
    ax1.set_xticklabels(cats, color=MUTED, fontsize=8.8)
    ax1.legend(facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=8.5)
    for bars, col in ((ba, "#FDA4AF"), (bb, "#6EE7B7")):
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                h + 1.2,
                f"{h:.1f}",
                ha="center",
                va="bottom",
                fontsize=8.2,
                fontweight="bold",
                color=col,
            )

    ax2 = axes[0, 1]
    style_ax(ax2, "② 游戏进程 CPU 占用曲线 (%)", "CPU 占用 (%)")
    if rows_a:
        ax2.plot([r["elapsed_s"] for r in rows_a], [r["proc_cpu_pct"] for r in rows_a], color=COL_A, lw=1.6, alpha=0.9, label=f"{name_a} (均{hw_a['proc_cpu_pct']['mean']:.1f}%)")
    if rows_b:
        ax2.plot([r["elapsed_s"] for r in rows_b], [r["proc_cpu_pct"] for r in rows_b], color=COL_B, lw=1.6, alpha=0.9, label=f"{name_b} (均{hw_b['proc_cpu_pct']['mean']:.1f}%)")
    ax2.set_xlabel("运行时间 (s)", color=MUTED, fontsize=9)
    ax2.legend(facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=8.5)

    ax3 = axes[1, 0]
    style_ax(ax3, "③ 游戏内存占用曲线（物理 RSS 与专用提交 Private）", "内存 (GiB)")
    if rows_a:
        ta = [r["elapsed_s"] for r in rows_a]
        ax3.plot(ta, [r["proc_rss_mib"] / 1024.0 for r in rows_a], color=COL_A, lw=1.8, label=f"{name_a} RSS (峰{hw_a['proc_rss_mib']['max']/1024:.2f}G)")
        ax3.plot(ta, [r["proc_private_mib"] / 1024.0 for r in rows_a], color=COL_A2, lw=1.2, ls="--", alpha=0.8, label=f"{name_a} Private")
    if rows_b:
        tb = [r["elapsed_s"] for r in rows_b]
        ax3.plot(tb, [r["proc_rss_mib"] / 1024.0 for r in rows_b], color=COL_B, lw=1.8, label=f"{name_b} RSS (峰{hw_b['proc_rss_mib']['max']/1024:.2f}G)")
        ax3.plot(tb, [r["proc_private_mib"] / 1024.0 for r in rows_b], color=COL_B2, lw=1.2, ls="--", alpha=0.8, label=f"{name_b} Private")
    ax3.set_xlabel("运行时间 (s)", color=MUTED, fontsize=9)
    ax3.legend(facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=8.0, ncol=2)

    ax4 = axes[1, 1]
    style_ax(ax4, "④ GPU 核心占用 (%) 与总显存曲线 (GiB)", "GPU 占用 (%)")
    ax4_r = ax4.twinx()
    ax4_r.set_ylabel("总显存 (GiB)", color=MUTED, fontsize=9.5)
    ax4_r.tick_params(colors=MUTED, labelsize=8.8)
    ax4_r.spines["top"].set_visible(False)
    ax4_r.spines["right"].set_color(BORDER)
    lines = []
    if rows_a:
        ta = [r["elapsed_s"] for r in rows_a]
        lines += ax4.plot(ta, [r["gpu_util_pct"] for r in rows_a], color=COL_A, lw=1.6, label=f"{name_a} GPU% (均{hw_a['gpu_util_pct']['mean']:.0f}%)")
        lines += ax4_r.plot(ta, [r["gpu_vram_used_mib"] / 1024.0 for r in rows_a], color=COL_A2, lw=1.2, ls=":", label=f"{name_a} VRAM (峰{hw_a['gpu_vram_used_mib']['max']/1024:.1f}G)")
    if rows_b:
        tb = [r["elapsed_s"] for r in rows_b]
        lines += ax4.plot(tb, [r["gpu_util_pct"] for r in rows_b], color=COL_B, lw=1.6, label=f"{name_b} GPU% (均{hw_b['gpu_util_pct']['mean']:.0f}%)")
        lines += ax4_r.plot(tb, [r["gpu_vram_used_mib"] / 1024.0 for r in rows_b], color=COL_B2, lw=1.2, ls=":", label=f"{name_b} VRAM (峰{hw_b['gpu_vram_used_mib']['max']/1024:.1f}G)")
    ax4.set_xlabel("运行时间 (s)", color=MUTED, fontsize=9)
    ax4.legend(lines, [l.get_label() for l in lines], facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=8.0, loc="lower right")

    plt.subplots_adjust(left=0.06, right=0.94, top=0.88, bottom=0.07, hspace=0.30, wspace=0.22)
    fig.savefig(out_png, facecolor=BG)
    plt.close(fig)
    return out_png


def cmd_compare(run_a_arg: str | None, run_b_arg: str | None, make_chart: bool) -> int:
    runs = load_all_summaries()
    if len(runs) < 2:
        print(f"[Compare] 需要至少 2 条采集记录才能对比（当前仅有 {len(runs)} 条）。")
        print("  请先在原版与开启 Mod 状态下各运行一次「性能监控采集.bat」。")
        return 1

    if run_a_arg and run_b_arg:
        run_a = _resolve_run(runs, run_a_arg)
        run_b = _resolve_run(runs, run_b_arg)
    else:
        stock_runs = [r for r in runs if r["profile"] == "stock"]
        mod_runs = [r for r in runs if r["profile"] != "stock"]
        if stock_runs and mod_runs:
            run_a = stock_runs[-1]
            run_b = mod_runs[-1]
        else:
            run_a, run_b = runs[-2], runs[-1]

    hw_a = run_a["hw_open_world"] if run_a.get("used_open_world_window") else run_a["hw_full"]
    hw_b = run_b["hw_open_world"] if run_b.get("used_open_world_window") else run_b["hw_full"]
    eng_a, eng_b = run_a["engine"], run_b["engine"]

    print("\n================================================================================")
    print(f"  对比 A (基线): {run_a['run_id']}  [profile={run_a['profile']}]")
    print(f"  对比 B (目标): {run_b['run_id']}  [profile={run_b['profile']}]")
    print("================================================================================")

    def fmt_row(name: str, va: float | None, vb: float | None, unit: str) -> None:
        if va is None or vb is None:
            print(f"  {name:24s} | {str(va):>12s} | {str(vb):>12s} | N/A")
            return
        diff = vb - va
        pct = f" ({diff/va*100:+.1f}%)" if abs(va) > 1e-6 else ""
        sign = "+" if diff > 0 else ""
        print(f"  {name:24s} | {va:9.2f} {unit:3s} | {vb:9.2f} {unit:3s} | {sign}{diff:.2f} {unit}{pct}")

    print(f"  {'指标':24s} | {'基线 A':>13s} | {'目标 B':>13s} | 差值 (B - A)")
    print("  " + "-" * 74)
    fmt_row("大世界均帧 FPS", eng_a.get("pure_world_fps"), eng_b.get("pure_world_fps"), "FPS")
    fmt_row("进图加载耗时", eng_a.get("load_time_ms"), eng_b.get("load_time_ms"), "ms")
    fmt_row("UnloadUnused峰值", eng_a.get("unload_max_ms"), eng_b.get("unload_max_ms"), "ms")
    print("  " + "-" * 74)
    fmt_row("游戏进程 CPU 均值", hw_a["proc_cpu_pct"]["mean"], hw_b["proc_cpu_pct"]["mean"], "%")
    fmt_row("游戏进程 CPU P95", hw_a["proc_cpu_pct"]["p95"], hw_b["proc_cpu_pct"]["p95"], "%")
    fmt_row("游戏进程 CPU 峰值", hw_a["proc_cpu_pct"]["max"], hw_b["proc_cpu_pct"]["max"], "%")
    fmt_row("游戏占用逻辑核均值", hw_a["proc_cpu_threads_eq"]["mean"], hw_b["proc_cpu_threads_eq"]["mean"], "核")
    fmt_row("整机 CPU 均值", hw_a["sys_cpu_pct"]["mean"], hw_b["sys_cpu_pct"]["mean"], "%")
    other_a = (hw_a.get("other_cpu_pct") or {}).get(
        "mean", max(0.0, hw_a["sys_cpu_pct"]["mean"] - hw_a["proc_cpu_pct"]["mean"])
    )
    other_b = (hw_b.get("other_cpu_pct") or {}).get(
        "mean", max(0.0, hw_b["sys_cpu_pct"]["mean"] - hw_b["proc_cpu_pct"]["mean"])
    )
    fmt_row("非游戏后台 CPU 均值", other_a, other_b, "%")
    print("  " + "-" * 74)
    fmt_row("游戏物理内存 RSS 均值", hw_a["proc_rss_mib"]["mean"] / 1024, hw_b["proc_rss_mib"]["mean"] / 1024, "GiB")
    fmt_row("游戏物理内存 RSS 峰值", hw_a["proc_rss_mib"]["max"] / 1024, hw_b["proc_rss_mib"]["max"] / 1024, "GiB")
    fmt_row("游戏专用提交 Private均值", hw_a["proc_private_mib"]["mean"] / 1024, hw_b["proc_private_mib"]["mean"] / 1024, "GiB")
    fmt_row("游戏专用提交 Private峰值", hw_a["proc_private_mib"]["max"] / 1024, hw_b["proc_private_mib"]["max"] / 1024, "GiB")
    fmt_row("整机内存占用峰值", hw_a["sys_ram_used_gib"]["max"], hw_b["sys_ram_used_gib"]["max"], "GiB")
    print("  " + "-" * 74)
    fmt_row("GPU 核心占用均值", hw_a["gpu_util_pct"]["mean"], hw_b["gpu_util_pct"]["mean"], "%")
    fmt_row("GPU 核心占用 P95", hw_a["gpu_util_pct"]["p95"], hw_b["gpu_util_pct"]["p95"], "%")
    fmt_row("GPU 显存控制器均值", hw_a["gpu_mem_ctrl_pct"]["mean"], hw_b["gpu_mem_ctrl_pct"]["mean"], "%")
    fmt_row("GPU 总显存均值", hw_a["gpu_vram_used_mib"]["mean"], hw_b["gpu_vram_used_mib"]["mean"], "MiB")
    fmt_row("GPU 总显存峰值", hw_a["gpu_vram_used_mib"]["max"], hw_b["gpu_vram_used_mib"]["max"], "MiB")
    fmt_row("游戏净显存增量均值", hw_a["gpu_vram_delta_mib"]["mean"], hw_b["gpu_vram_delta_mib"]["mean"], "MiB")
    fmt_row("GPU 功耗均值", hw_a["gpu_power_w"]["mean"], hw_b["gpu_power_w"]["mean"], "W")
    fmt_row("GPU 核心频率均值", hw_a["gpu_clock_mhz"]["mean"], hw_b["gpu_clock_mhz"]["mean"], "MHz")
    fmt_row("GPU 温度均值", hw_a["gpu_temp_c"]["mean"], hw_b["gpu_temp_c"]["mean"], "C")
    print("  " + "-" * 74)
    print(
        f"  分配器对比               | Bucket失败={eng_a.get('bucket_failed')}, Temp溢出={eng_a.get('temp_main_overflow')} "
        f"| Bucket失败={eng_b.get('bucket_failed')}, Temp溢出={eng_b.get('temp_main_overflow')}"
    )
    for tag, hw in (("基线 A 后台 Top3", hw_a), ("目标 B 后台 Top3", hw_b)):
        cons = hw.get("top_other_consumers") or []
        if cons:
            brief = ", ".join(f"{c['name']}(均{c['mean_pct']:.1f}%/峰{c['peak_pct']:.1f}%/尖峰{c['spike_samples']}次)" for c in cons[:3])
            print(f"  {tag:24s} | {brief}")

    if make_chart:
        chart_path = BENCH_DIR / f"compare_{run_a['profile']}_vs_{run_b['profile']}.png"
        saved = generate_comparison_chart(run_a, run_b, chart_path)
        if saved:
            print(f"\n[Compare] 已生成可视化对比图表: {saved}")
    return 0


def main() -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--game-dir",
        default=None,
        help="显式指定游戏根目录（不指定则自动检查本地目录与 Windows 注册表）",
    )

    parser = argparse.ArgumentParser(description="AzurOptMod CPU/RAM/GPU 硬件监控与对比工具", parents=[common])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", parents=[common], help="监控 AzurPromilia.exe 直至退出并保存 CSV + 汇总")
    p_rec.add_argument("--label", default=None, help="自定义标签（默认自动识别当前 Mod 状态）")
    p_rec.add_argument("--interval", type=float, default=0.5, help="采样间隔（秒，默认 0.5）")
    p_rec.add_argument("--max-seconds", type=float, default=None, help="可选最大采样秒数")

    sub.add_parser("list", parents=[common], help="列出已保存的采集记录")

    p_cmp = sub.add_parser("compare", parents=[common], help="对比两次采集记录的 CPU/内存/GPU/FPS 表现")
    p_cmp.add_argument("run_a", nargs="?", default=None, help="基线 run_id 或 profile（默认最新 stock）")
    p_cmp.add_argument("run_b", nargs="?", default=None, help="目标 run_id 或 profile（默认最新 Mod）")
    p_cmp.add_argument("--no-chart", action="store_true", help="不生成 PNG 对比图表")

    args = parser.parse_args()
    if args.cmd == "record":
        game_root, source = mod_tool.resolve_game_root(explicit_dir=args.game_dir, allow_interactive=False)
        mod_tool.configure_game_root(game_root, source)
        global GAME_ROOT, MJLOG_DIR
        GAME_ROOT = game_root
        MJLOG_DIR = GAME_ROOT / "PersistentDataPath" / "Log"
        print(f"[GameDir] 已定位游戏目录: {GAME_ROOT} ({source})")
    if args.cmd == "record":
        return cmd_record(args.label, args.interval, args.max_seconds)
    if args.cmd == "list":
        return cmd_list()
    if args.cmd == "compare":
        return cmd_compare(args.run_a, args.run_b, make_chart=not args.no_chart)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
