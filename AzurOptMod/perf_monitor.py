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
import ctypes.wintypes as wt
import datetime
import json
import math
import os
import pathlib
import re
import signal
import statistics
import struct
import subprocess
import sys
import threading
import time
from typing import Any

import psutil

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
GAME_ROOT = SCRIPT_DIR.parent
BENCH_DIR = SCRIPT_DIR / "benchmarks"
MJLOG_DIR = GAME_ROOT / "PersistentDataPath" / "Log"

sys.path.insert(0, str(SCRIPT_DIR))
import mod_tool  # noqa: E402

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
    "inst_fps",
    "p99_ft_ms",
]
CSV_STR_FIELDS = {"ts_local", "top_other_proc", "top_other_detail"}
GPU_METRIC_FIELDS = (
    "gpu_util_pct",
    "gpu_mem_ctrl_pct",
    "gpu_vram_used_mib",
    "gpu_vram_delta_mib",
    "gpu_power_w",
    "gpu_clock_mhz",
    "gpu_temp_c",
)


# ---------------------------------------------------------------------------
# Per-frame Frametime Collectors (1% Low / 0.1% Low FPS, zero DLL injection)
# Engine 1: Windows Native ETW (Microsoft-Windows-DXGI Present, needs admin)
# Engine 2: RTSS Shared Memory v2 (dwStatFrameTimeBuf[1024], no admin needed)
# ---------------------------------------------------------------------------

class _RtssAppEntry(ctypes.Structure):
    """Exact prefix of RTSS_SHARED_MEMORY_APP_ENTRY (v2.5+) up to dwStatFrameTimeBufPos."""

    _fields_ = [
        ("dwProcessID", wt.DWORD),
        ("szName", ctypes.c_char * 260),
        ("dwFlags", wt.DWORD),
        ("dwTime0", wt.DWORD),
        ("dwTime1", wt.DWORD),
        ("dwFrames", wt.DWORD),
        ("dwFrameTime", wt.DWORD),
        ("dwStatFlags", wt.DWORD),
        ("dwStatTime0", wt.DWORD),
        ("dwStatTime1", wt.DWORD),
        ("dwStatFrames", wt.DWORD),
        ("dwStatCount", wt.DWORD),
        ("dwStatFramerateMin", wt.DWORD),
        ("dwStatFramerateAvg", wt.DWORD),
        ("dwStatFramerateMax", wt.DWORD),
        ("dwOSDX", wt.DWORD),
        ("dwOSDY", wt.DWORD),
        ("dwOSDPixel", wt.DWORD),
        ("dwOSDColor", wt.DWORD),
        ("dwOSDFrame", wt.DWORD),
        ("dwScreenCaptureFlags", wt.DWORD),
        ("szScreenCapturePath", ctypes.c_char * 260),
        ("dwOSDBgndColor", wt.DWORD),
        ("dwVideoCaptureFlags", wt.DWORD),
        ("szVideoCapturePath", ctypes.c_char * 260),
        ("dwVideoFramerate", wt.DWORD),
        ("dwVideoFramesize", wt.DWORD),
        ("dwVideoFormat", wt.DWORD),
        ("dwVideoQuality", wt.DWORD),
        ("dwVideoCaptureThreads", wt.DWORD),
        ("dwScreenCaptureQuality", wt.DWORD),
        ("dwScreenCaptureThreads", wt.DWORD),
        ("dwAudioCaptureFlags", wt.DWORD),
        ("dwVideoCaptureFlagsEx", wt.DWORD),
        ("dwAudioCaptureFlags2", wt.DWORD),
        ("dwStatFrameTimeMin", wt.DWORD),
        ("dwStatFrameTimeAvg", wt.DWORD),
        ("dwStatFrameTimeMax", wt.DWORD),
        ("dwStatFrameTimeCount", wt.DWORD),
        ("dwStatFrameTimeBuf", wt.DWORD * 1024),
        ("dwStatFrameTimeBufPos", wt.DWORD),
        ("dwStatFrameTimeBufFramerate", wt.DWORD),
    ]


class _MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wt.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


class RtssFrameTimeCollector:
    """Read-only consumer of RTSSSharedMemoryV2 microsecond frametime ring buffer."""

    _FILE_MAP_READ = 0x0004
    _RTSS_SIG = 0x52545353  # 'RTSS'

    def __init__(self) -> None:
        self._k32 = ctypes.windll.kernel32
        self._k32.OpenFileMappingW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
        self._k32.OpenFileMappingW.restype = wt.HANDLE
        self._k32.MapViewOfFile.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
        self._k32.MapViewOfFile.restype = ctypes.c_void_p
        self._k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        self._k32.UnmapViewOfFile.restype = wt.BOOL
        self._k32.CloseHandle.argtypes = [wt.HANDLE]
        self._k32.CloseHandle.restype = wt.BOOL
        self._k32.VirtualQuery.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_MEMORY_BASIC_INFORMATION),
            ctypes.c_size_t,
        ]
        self._k32.VirtualQuery.restype = ctypes.c_size_t
        self._prev_pos: int | None = None
        self._attached_pid: int | None = None
        self.available: bool = False

    def _open_view(self) -> tuple[Any, int, int, int, int, int, int] | None:
        hmap = self._k32.OpenFileMappingW(self._FILE_MAP_READ, False, "RTSSSharedMemoryV2")
        if not hmap:
            return None
        view = self._k32.MapViewOfFile(hmap, self._FILE_MAP_READ, 0, 0, 0)
        if not view:
            self._k32.CloseHandle(hmap)
            return None

        # MapViewOfFile(..., 0) maps the whole section, but a malformed / tiny
        # shared memory section must never be dereferenced past its real region.
        mbi = _MEMORY_BASIC_INFORMATION()
        q = self._k32.VirtualQuery(ctypes.c_void_p(view), ctypes.byref(mbi), ctypes.sizeof(mbi))
        region_size = int(mbi.RegionSize) if q else 0
        header_size = 8 * ctypes.sizeof(wt.DWORD)
        if region_size < header_size:
            self._k32.UnmapViewOfFile(view)
            self._k32.CloseHandle(hmap)
            return None

        hdr_raw = ctypes.string_at(view, header_size)
        sig, ver, app_sz, app_off, app_cnt = struct.unpack_from("<5I", hdr_raw, 0)
        entry_size = ctypes.sizeof(_RtssAppEntry)

        # RTSS_SHARED_MEMORY header is 8 DWORDs; the application table follows
        # it. Validate every offset/size against the *actual* mapped region.
        if (
            sig != self._RTSS_SIG
            or ver < 0x00020005
            or app_sz < entry_size
            or app_off < header_size
            or app_off > region_size
            or app_cnt == 0
        ):
            self._k32.UnmapViewOfFile(view)
            self._k32.CloseHandle(hmap)
            return None

        max_entries = (region_size - app_off) // app_sz
        if max_entries <= 0:
            self._k32.UnmapViewOfFile(view)
            self._k32.CloseHandle(hmap)
            return None
        usable_cnt = min(int(app_cnt), int(max_entries), 256)
        if app_off + entry_size > region_size:
            self._k32.UnmapViewOfFile(view)
            self._k32.CloseHandle(hmap)
            return None
        return hmap, view, int(app_sz), int(app_off), usable_cnt, int(ver), region_size

    def _close_view(self, hmap: Any, view: int) -> None:
        if view:
            self._k32.UnmapViewOfFile(view)
        if hmap:
            self._k32.CloseHandle(hmap)

    def probe(self) -> bool:
        opened = self._open_view()
        if opened is None:
            self.available = False
            return False
        self._close_view(opened[0], opened[1])
        self.available = True
        return True

    def poll(self, target_pid: int, now_epoch: float) -> list[tuple[float, float]]:
        opened = self._open_view()
        if opened is None:
            return []
        hmap, view, app_sz, app_off, app_cnt, _, region_size = opened
        frames_out: list[tuple[float, float]] = []
        try:
            self.available = True
            entry: _RtssAppEntry | None = None
            entry_size = ctypes.sizeof(_RtssAppEntry)
            for idx in range(app_cnt):
                off = app_off + idx * app_sz
                if off + entry_size > region_size:
                    break
                # Copy the fixed-size prefix into Python-owned memory before
                # touching any field, so every access is bounds-checked.
                cand = _RtssAppEntry.from_buffer_copy(ctypes.string_at(view + off, entry_size))
                if cand.dwProcessID == target_pid:
                    entry = cand
                    break
            if entry is None:
                return []

            cur_pos = int(entry.dwStatFrameTimeBufPos) & 1023
            if self._attached_pid != target_pid or self._prev_pos is None:
                self._attached_pid = target_pid
                self._prev_pos = cur_pos
                return []

            delta = (cur_pos - self._prev_pos) & 1023
            if delta == 0:
                return []

            raw_fts: list[float] = []
            pos = self._prev_pos
            for _ in range(delta):
                us = int(entry.dwStatFrameTimeBuf[pos])
                pos = (pos + 1) & 1023
                # Keep real multi-second hitches (up to 30 s) instead of
                # silently discarding them as if they were invalid samples.
                if 250 <= us <= 30_000_000:
                    raw_fts.append(us / 1000.0)
            self._prev_pos = cur_pos

            if not raw_fts:
                return []

            total_s = sum(raw_fts) / 1000.0
            cursor_ts = now_epoch - total_s
            for ft_ms in raw_fts:
                cursor_ts += ft_ms / 1000.0
                frames_out.append((cursor_ts, round(ft_ms, 3)))
            return frames_out
        finally:
            self._close_view(hmap, view)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WNODE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", wt.ULONG),
        ("ProviderId", wt.ULONG),
        ("HistoricalContext", ctypes.c_uint64),
        ("TimeStamp", ctypes.c_int64),
        ("Guid", _GUID),
        ("ClientContext", wt.ULONG),
        ("Flags", wt.ULONG),
    ]


class _EVENT_TRACE_PROPERTIES(ctypes.Structure):
    _fields_ = [
        ("Wnode", _WNODE_HEADER),
        ("BufferSize", wt.ULONG),
        ("MinimumBuffers", wt.ULONG),
        ("MaximumBuffers", wt.ULONG),
        ("MaximumFileSize", wt.ULONG),
        ("LogFileMode", wt.ULONG),
        ("FlushTimer", wt.ULONG),
        ("EnableFlags", wt.ULONG),
        ("AgeLimit", wt.LONG),
        ("NumberOfBuffers", wt.ULONG),
        ("FreeBuffers", wt.ULONG),
        ("EventsLost", wt.ULONG),
        ("BuffersWritten", wt.ULONG),
        ("LogBuffersLost", wt.ULONG),
        ("RealTimeBuffersLost", wt.ULONG),
        ("LoggerThreadId", wt.HANDLE),
        ("LogFileNameOffset", wt.ULONG),
        ("LoggerNameOffset", wt.ULONG),
    ]


class _EVENT_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("Id", wt.USHORT),
        ("Version", ctypes.c_ubyte),
        ("Channel", ctypes.c_ubyte),
        ("Level", ctypes.c_ubyte),
        ("Opcode", ctypes.c_ubyte),
        ("Task", wt.USHORT),
        ("Keyword", ctypes.c_uint64),
    ]


class _EVENT_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", wt.USHORT),
        ("HeaderType", wt.USHORT),
        ("Flags", wt.USHORT),
        ("EventProperty", wt.USHORT),
        ("ThreadId", wt.ULONG),
        ("ProcessId", wt.ULONG),
        ("TimeStamp", ctypes.c_int64),
        ("ProviderId", _GUID),
        ("EventDescriptor", _EVENT_DESCRIPTOR),
        ("KernelTime", wt.ULONG),
        ("UserTime", wt.ULONG),
        ("ActivityId", _GUID),
    ]


class _ETW_BUFFER_CONTEXT(ctypes.Structure):
    _fields_ = [
        ("ProcessorNumber", ctypes.c_ubyte),
        ("Alignment", ctypes.c_ubyte),
        ("LoggerId", wt.USHORT),
    ]


class _EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("EventHeader", _EVENT_HEADER),
        ("BufferContext", _ETW_BUFFER_CONTEXT),
        ("ExtendedDataCount", wt.USHORT),
        ("UserDataLength", wt.USHORT),
        ("ExtendedData", ctypes.c_void_p),
        ("UserData", ctypes.c_void_p),
        ("UserContext", ctypes.c_void_p),
    ]


class _EVENT_TRACE_LOGFILEW(ctypes.Structure):
    _fields_ = [
        ("LogFileName", wt.LPWSTR),
        ("LoggerName", wt.LPWSTR),
        ("CurrentTime", ctypes.c_int64),
        ("BuffersRead", wt.ULONG),
        ("ProcessTraceMode", wt.ULONG),
        ("CurrentEvent", ctypes.c_byte * 88),
        ("LogfileHeader", ctypes.c_byte * 280),
        ("BufferCallback", ctypes.c_void_p),
        ("BufferSize", wt.ULONG),
        ("Filled", wt.ULONG),
        ("EventsLost", wt.ULONG),
        ("EventRecordCallback", ctypes.c_void_p),
        ("IsKernelTrace", wt.ULONG),
        ("Context", ctypes.c_void_p),
    ]


_FILETIME_UNIX_EPOCH_OFFSET_S = 11644473600.0


def _filetime_to_epoch(ts_100ns: int) -> float:
    """Convert a Windows FILETIME (100 ns since 1601-01-01 UTC) to Unix epoch."""
    return ts_100ns / 10_000_000.0 - _FILETIME_UNIX_EPOCH_OFFSET_S


def _filetime_delta_ms(cur_ts_100ns: int, prev_ts_100ns: int) -> float:
    """Convert a FILETIME delta to milliseconds (FILETIME ticks are 100 ns)."""
    return (cur_ts_100ns - prev_ts_100ns) / 10_000.0


class EtwDxgiFrameTimeCollector:
    """Zero-injection ETW listener on Microsoft-Windows-DXGI Present events (requires Admin/PerfLog)."""

    _SESSION_NAME_PREFIX = "AzurOptMod_DXGI_ETW"
    _DXGI_GUID = _GUID(0xCA11C036, 0x0102, 0x4A2D, (ctypes.c_ubyte * 8)(0xA6, 0xAD, 0xF0, 0x3C, 0xFE, 0xD5, 0xD3, 0xC9))
    _WNODE_FLAG_TRACED_GUID = 0x00020000
    _EVENT_TRACE_REAL_TIME_MODE = 0x00000100
    _PROCESS_TRACE_MODE_REAL_TIME = 0x00000100
    _PROCESS_TRACE_MODE_EVENT_RECORD = 0x10000000
    _EVENT_CONTROL_CODE_ENABLE_PROVIDER = 1
    _EVENT_TRACE_CONTROL_STOP = 1
    # Microsoft-Windows-DXGI event IDs (matching PresentMon's public header):
    # 42 = Present_Start, 55 (0x37) = PresentMultiplaneOverlay_Start.
    _EVENT_PRESENT_START = 42
    _EVENT_PRESENT_MPO_START = 55

    def __init__(self, target_pid: int) -> None:
        self.target_pid = target_pid
        self.session_name = f"{self._SESSION_NAME_PREFIX}_{os.getpid()}"
        self._adv = ctypes.windll.advapi32
        self._k32 = ctypes.windll.kernel32
        self._session_handle = ctypes.c_uint64(0)
        self._trace_handle = ctypes.c_uint64(0xFFFFFFFFFFFFFFFF)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        # Per-swapchain frame lists and per-swapchain previous timestamp keep
        # independent swapchains from inventing fake sub-millisecond frames.
        self._frames_by_chain: dict[tuple[int, int], list[tuple[float, float]]] = {}
        self._last_ts_by_chain: dict[tuple[int, int], int] = {}
        self._cb_ref: Any = None
        self.active = False
        self.error_code = 0
        self._stopping = False
        self._worker_started = False
        self._worker_running = False
        self._worker_error: str | None = None
        self._process_trace_rc: int | None = None
        self.worker_failed = False

    def _build_props_buffer(self) -> ctypes.Array:
        name_bytes = (self.session_name + "\0").encode("utf-16-le")
        prop_sz = ctypes.sizeof(_EVENT_TRACE_PROPERTIES)
        total_sz = prop_sz + len(name_bytes) + 64
        buf = ctypes.create_string_buffer(total_sz)
        props = _EVENT_TRACE_PROPERTIES.from_buffer(buf)
        props.Wnode.BufferSize = total_sz
        props.Wnode.ClientContext = 1  # QPC timestamps
        props.Wnode.Flags = self._WNODE_FLAG_TRACED_GUID
        props.LogFileMode = self._EVENT_TRACE_REAL_TIME_MODE
        props.FlushTimer = 1
        props.LoggerNameOffset = prop_sz
        ctypes.memmove(ctypes.addressof(buf) + prop_sz, name_bytes, len(name_bytes))
        return buf

    def start(self) -> bool:
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            return False
        try:
            # Stop any stale session with the same name first
            stop_buf = self._build_props_buffer()
            self._adv.ControlTraceW(
                ctypes.c_uint64(0),
                ctypes.c_wchar_p(self.session_name),
                ctypes.byref(stop_buf),
                wt.ULONG(self._EVENT_TRACE_CONTROL_STOP),
            )

            start_buf = self._build_props_buffer()
            h_sess = ctypes.c_uint64(0)
            rc = self._adv.StartTraceW(
                ctypes.byref(h_sess),
                ctypes.c_wchar_p(self.session_name),
                ctypes.byref(start_buf),
            )
            if rc != 0:
                self.error_code = int(rc)
                return False
            self._session_handle = h_sess

            rc_en = self._adv.EnableTraceEx2(
                self._session_handle,
                ctypes.byref(self._DXGI_GUID),
                wt.ULONG(self._EVENT_CONTROL_CODE_ENABLE_PROVIDER),
                ctypes.c_ubyte(4),  # TRACE_LEVEL_INFORMATION
                ctypes.c_uint64(0xFFFFFFFFFFFFFFFF),
                ctypes.c_uint64(0),
                wt.ULONG(0),
                None,
            )
            if rc_en != 0:
                self.error_code = int(rc_en)
                self.stop()
                return False

            cb_type = ctypes.WINFUNCTYPE(None, ctypes.POINTER(_EVENT_RECORD))

            def _on_event(rec_ptr: Any) -> None:
                try:
                    rec = rec_ptr.contents
                    hdr = rec.EventHeader
                    if hdr.ProcessId != self.target_pid:
                        return
                    ev_id = hdr.EventDescriptor.Id
                    if ev_id not in (self._EVENT_PRESENT_START, self._EVENT_PRESENT_MPO_START):
                        return
                    swapchain = 0
                    ud_len = int(rec.UserDataLength)
                    if ud_len >= 8 and rec.UserData:
                        swapchain = struct.unpack_from("<Q", ctypes.string_at(rec.UserData, 8), 0)[0]
                    chain_key = (int(hdr.ProcessId), int(swapchain))

                    # The session uses Wnode.ClientContext = 1 (QPC) for the
                    # kernel-side clock, but this consumer does NOT set
                    # PROCESS_TRACE_MODE_RAW_TIMESTAMP. Windows therefore
                    # converts EventHeader.TimeStamp to a precise 100 ns
                    # system FILETIME before invoking us. Do NOT divide this
                    # value by the machine's QPC frequency: on non-10 MHz QPC
                    # hardware that produces completely wrong frame times.
                    ts_100ns = int(hdr.TimeStamp)
                    prev_ts = self._last_ts_by_chain.get(chain_key)
                    if prev_ts is not None:
                        dt_ms = _filetime_delta_ms(ts_100ns, prev_ts)
                        # Keep genuine 2-5 s hitches; only reject obviously
                        # impossible values (e.g. suspend/resume gaps).
                        if 0.25 <= dt_ms <= 30_000.0:
                            event_epoch = _filetime_to_epoch(ts_100ns)
                            with self._lock:
                                self._frames_by_chain.setdefault(chain_key, []).append(
                                    (event_epoch, round(dt_ms, 3))
                                )
                    self._last_ts_by_chain[chain_key] = ts_100ns
                except Exception:
                    pass

            self._cb_ref = cb_type(_on_event)
            logfile = _EVENT_TRACE_LOGFILEW()
            logfile.LoggerName = self.session_name
            logfile.ProcessTraceMode = self._PROCESS_TRACE_MODE_REAL_TIME | self._PROCESS_TRACE_MODE_EVENT_RECORD
            logfile.EventRecordCallback = ctypes.cast(self._cb_ref, ctypes.c_void_p)

            self._adv.OpenTraceW.restype = ctypes.c_uint64
            h_trace = self._adv.OpenTraceW(ctypes.byref(logfile))
            if h_trace == 0xFFFFFFFFFFFFFFFF:
                self.stop()
                return False
            self._trace_handle = ctypes.c_uint64(h_trace)
            self.active = True

            def _worker() -> None:
                self._worker_started = True
                self._worker_running = True
                arr = (ctypes.c_uint64 * 1)(self._trace_handle.value)
                try:
                    rc_pt = int(self._adv.ProcessTrace(arr, wt.ULONG(1), None, None))
                    self._process_trace_rc = rc_pt
                    # ERROR_SUCCESS / ERROR_CANCELLED are normal shutdown
                    # results; anything else while not explicitly stopping is
                    # a real consumer failure and is surfaced by the tracker.
                    if not self._stopping and rc_pt not in (0, 1223):
                        self.worker_failed = True
                        self.error_code = rc_pt
                except Exception as exc:
                    self._worker_error = repr(exc)
                    self.worker_failed = True
                finally:
                    self._worker_running = False

            self._thread = threading.Thread(target=_worker, name="etw_dxgi_frametime", daemon=True)
            self._thread.start()
            return True
        except Exception:
            self.stop()
            return False

    def drain(self) -> list[tuple[float, float]]:
        with self._lock:
            if not self._frames_by_chain:
                return []
            # PresentMon-style multi-swapchain handling: use the swapchain
            # with the most pending frames as the primary one. This prevents
            # a helper overlay swapchain from double-counting frames.
            primary = max(self._frames_by_chain, key=lambda k: len(self._frames_by_chain[k]))
            batch = self._frames_by_chain.pop(primary, [])
            self._frames_by_chain.clear()
            return batch

    def stop(self) -> None:
        self._stopping = True
        self.active = False
        if self._session_handle.value:
            try:
                stop_buf = self._build_props_buffer()
                self._adv.ControlTraceW(
                    self._session_handle,
                    ctypes.c_wchar_p(self.session_name),
                    ctypes.byref(stop_buf),
                    wt.ULONG(self._EVENT_TRACE_CONTROL_STOP),
                )
            except Exception:
                pass
            self._session_handle = ctypes.c_uint64(0)
        if self._trace_handle.value != 0xFFFFFFFFFFFFFFFF:
            try:
                self._adv.CloseTrace(self._trace_handle)
            except Exception:
                pass
            self._trace_handle = ctypes.c_uint64(0xFFFFFFFFFFFFFFFF)
        if self._thread is not None and self._thread.is_alive():
            # Join AFTER stopping/closing: ProcessTrace returns only once all
            # kernel buffers have been delivered to the callback. The caller
            # then performs the final drain(), capturing the tail frames.
            self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                self.worker_failed = True
                self._worker_error = "ProcessTrace consumer thread did not exit"


class FrameTimeTracker:
    """Dual-engine per-frame tracker: ETW DXGI (Admin, standalone) -> RTSS SharedMemory (no Admin)."""

    def __init__(self, target_pid: int, retain_frames: bool = True) -> None:
        self.target_pid = target_pid
        self._etw: EtwDxgiFrameTimeCollector | None = None
        self._rtss = RtssFrameTimeCollector()
        self.retain_frames = retain_frames
        self.source: str = "none"
        self.frames: list[tuple[float, float]] = []  # (ts_epoch, frametime_ms)
        self.frame_count = 0
        self.last_batch: list[tuple[float, float]] = []
        self._closed = False

        etw = EtwDxgiFrameTimeCollector(target_pid)
        if etw.start():
            self._etw = etw
            self.source = "etw_dxgi"
        elif self._rtss.probe():
            self.source = "rtss_shm"
        else:
            self.source = "none"

    def _accept(self, batch: list[tuple[float, float]]) -> None:
        self.last_batch = batch
        if batch:
            self.frame_count += len(batch)
            if self.retain_frames:
                self.frames.extend(batch)

    def _etw_dead_unexpectedly(self) -> bool:
        if self._etw is None:
            return False
        e = self._etw
        if e.worker_failed:
            return True
        # A worker that exited with a non-success ProcessTrace result (or
        # raised) while the session was not being stopped is a hard failure.
        return bool(e._worker_started and not e._worker_running and not e._stopping and e.active)

    def poll(self, now_epoch: float) -> tuple[float, float]:
        """Collect new frames since last poll; returns (window_avg_fps, window_p99_ft_ms)."""
        batch: list[tuple[float, float]] = []
        if self._etw is not None and self._etw_dead_unexpectedly():
            # Surface the failed ETW consumer and fall back to RTSS rather
            # than silently returning zero FPS forever.
            self._etw.stop()
            tail = self._etw.drain()
            self._etw = None
            if tail:
                batch.extend(tail)
            if self._rtss.probe():
                self.source = "rtss_shm"
                batch.extend(self._rtss.poll(self.target_pid, now_epoch))
            else:
                self.source = "none"
        elif self._etw is not None and self._etw.active:
            batch = self._etw.drain()
            if not batch and self._rtss.probe():
                # Fallback to RTSS dynamically only if ETW hasn't seen any frames yet
                if self.frame_count == 0:
                    rtss_batch = self._rtss.poll(self.target_pid, now_epoch)
                    if rtss_batch:
                        self._etw.stop()
                        tail = self._etw.drain()
                        self._etw = None
                        self.source = "rtss_shm"
                        batch = tail + rtss_batch
        else:
            batch = self._rtss.poll(self.target_pid, now_epoch)
            if batch and self.source == "none":
                self.source = "rtss_shm"

        self._accept(batch)
        if batch:
            fts = sorted(ft for _, ft in batch)
            avg_ft = statistics.fmean(fts)
            p99_ft = _percentile(fts, 99.0)
            return (round(1000.0 / avg_ft, 2) if avg_ft > 0 else 0.0), round(p99_ft, 2)
        return 0.0, 0.0

    def close(self) -> list[tuple[float, float]]:
        if self._closed:
            return []
        self._closed = True
        final: list[tuple[float, float]] = []
        if self._etw is not None:
            self._etw.stop()
            # Critical ordering: stop/close/join first, then drain the tail
            # frames that were delivered to the callback during shutdown.
            final = self._etw.drain()
            self._etw = None
        else:
            try:
                final = self._rtss.poll(self.target_pid, time.time())
            except Exception:
                final = []
        self._accept(final)
        return final


def _segment_epoch_range(seg: dict[str, Any]) -> tuple[float, float] | None:
    se = seg.get("start_epoch")
    ee = seg.get("end_epoch")
    if not isinstance(se, (int, float)) or not isinstance(ee, (int, float)):
        return None
    se_f, ee_f = float(se), float(ee)
    if not (math.isfinite(se_f) and math.isfinite(ee_f)) or ee_f < se_f:
        return None
    return se_f, ee_f


def _segment_epoch_ranges(segments: list[dict[str, Any]]) -> list[tuple[float, float]] | None:
    ranges: list[tuple[float, float]] = []
    for seg in segments:
        if seg.get("dt_s", 0) <= 0:
            continue
        r = _segment_epoch_range(seg)
        if r is None:
            return None
        ranges.append(r)
    return ranges or None


def _unwrapped_hms_ranges(segments: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """Build a midnight-safe time-of-day timeline for legacy summaries.

    Segments are expanded monotonically; each segment whose start jumps
    backwards by more than 12 h is assumed to have crossed midnight.
    """
    ranges: list[tuple[float, float]] = []
    day_offset = 0.0
    prev_end: float | None = None
    for seg in segments:
        if seg.get("dt_s", 0) <= 0:
            continue
        start_sec = _hms_to_sec(seg["start"])
        end_sec = _hms_to_sec(seg["end"])
        if prev_end is not None and start_sec + 1.0 < prev_end - 43200.0:
            day_offset += 86400.0
        start_sec += day_offset
        end_sec += day_offset
        if end_sec < start_sec:
            end_sec += 86400.0
        ranges.append((start_sec, end_sec))
        prev_end = end_sec
    return ranges


def _hms_in_ranges(t_sec: float, ranges: list[tuple[float, float]]) -> bool:
    for shift in (-86400.0, 0.0, 86400.0):
        shifted = t_sec + shift
        if any(s <= shifted <= e for s, e in ranges):
            return True
    return False


def compute_frametime_stats(
    frames: list[tuple[float, float]],
    segments: list[dict[str, Any]] | None = None,
    source: str = "none",
) -> dict[str, Any]:
    """Compute Avg FPS, 1% Low FPS, 0.1% Low FPS, P99/P99.9 ms & stutter counts."""
    if segments:
        epoch_ranges = _segment_epoch_ranges(segments)
        if epoch_ranges is not None:
            # Absolute epoch ranges are inherently midnight-safe.
            filtered = [
                ft_ms
                for ts_ep, ft_ms in frames
                if any(w0 - 1e-3 <= ts_ep <= w1 + 1e-3 for w0, w1 in epoch_ranges)
            ]
        else:
            # Legacy summaries have no start_epoch/end_epoch. Unwrap the
            # time-of-day segments monotonically and compare against the
            # frame's local time-of-day (allowing a +/-1 day shift).
            legacy_ranges = _unwrapped_hms_ranges(segments)
            filtered = []
            for ts_ep, ft_ms in frames:
                hms = datetime.datetime.fromtimestamp(ts_ep).strftime("%H:%M:%S.%f")[:-3]
                if _hms_in_ranges(_hms_to_sec(hms), legacy_ranges):
                    filtered.append(ft_ms)
    else:
        filtered = [ft_ms for _, ft_ms in frames]

    # A genuine 2-5 s freeze is still a frame; keep it in max/P99/stutter
    # counts instead of discarding it as an invalid sample.
    valid = [ft for ft in filtered if 0.25 <= ft <= 30_000.0]
    if len(valid) < 20:
        return {"available": False, "source": source, "frame_count": len(valid)}

    valid_asc = sorted(valid)
    valid_desc = valid_asc[::-1]
    n = len(valid_desc)
    avg_ft = statistics.fmean(valid_asc)
    k_1pct = max(1, int(round(n * 0.01)))
    k_01pct = max(1, int(round(n * 0.001)))
    low1_ft = statistics.fmean(valid_desc[:k_1pct])
    low01_ft = statistics.fmean(valid_desc[:k_01pct])
    p99_ft = _percentile(valid_asc, 99.0)
    p999_ft = _percentile(valid_asc, 99.9)

    return {
        "available": True,
        "source": source,
        "frame_count": n,
        "avg_fps": round(1000.0 / avg_ft, 2),
        "low_1pct_fps": round(1000.0 / low1_ft, 2),
        "low_01pct_fps": round(1000.0 / low01_ft, 2),
        "p99_fps": round(1000.0 / p99_ft, 2) if p99_ft > 0 else 0.0,
        "avg_ft_ms": round(avg_ft, 2),
        "p99_ft_ms": round(p99_ft, 2),
        "p999_ft_ms": round(p999_ft, 2),
        "max_ft_ms": round(valid_desc[0], 2),
        "stutter_33ms": sum(1 for ft in valid_asc if ft > 33.33),
        "stutter_50ms": sum(1 for ft in valid_asc if ft > 50.0),
        "stutter_100ms": sum(1 for ft in valid_asc if ft > 100.0),
        "extreme_stall_2000ms": sum(1 for ft in valid_asc if ft > 2000.0),
    }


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


class _NvmlProcessInfoV1(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
    ]


class _NvmlProcessInfoV2(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
        ("gpuInstanceId", ctypes.c_uint),
        ("computeInstanceId", ctypes.c_uint),
    ]


class GpuSampler:
    """Low-overhead NVIDIA GPU telemetry sampler via nvml.dll with nvidia-smi fallback."""

    def __init__(self, preferred_index: int | None = None, target_pid: int | None = None) -> None:
        self._nvml = None
        self._handle = ctypes.c_void_p()
        self.gpu_name = "Unknown GPU"
        self.vram_total_mib = 0.0
        self.gpu_index = 0
        self.valid_samples = 0
        self._smi_unavailable = False
        self._init_nvml(preferred_index, target_pid)

    @staticmethod
    def _na_sample() -> dict[str, float]:
        return {
            "gpu_util_pct": -1.0,
            "gpu_mem_ctrl_pct": -1.0,
            "gpu_vram_used_mib": -1.0,
            "gpu_power_w": -1.0,
            "gpu_clock_mhz": -1.0,
            "gpu_temp_c": -1.0,
        }

    @staticmethod
    def _handle_for_index(lib: Any, index: int) -> ctypes.c_void_p | None:
        handle = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(handle)) == 0:
            return handle
        return None

    @staticmethod
    def _gpu_running_pids(lib: Any, handle: ctypes.c_void_p) -> set[int]:
        pids: set[int] = set()
        variants = (
            ("nvmlDeviceGetGraphicsRunningProcesses_v2", _NvmlProcessInfoV2),
            ("nvmlDeviceGetGraphicsRunningProcesses", _NvmlProcessInfoV1),
            ("nvmlDeviceGetComputeRunningProcesses_v2", _NvmlProcessInfoV2),
            ("nvmlDeviceGetComputeRunningProcesses", _NvmlProcessInfoV1),
        )
        for fn_name, struct_type in variants:
            fn = getattr(lib, fn_name, None)
            if fn is None:
                continue
            arr = (struct_type * 256)()
            count = ctypes.c_uint(256)
            try:
                rc = fn(handle, ctypes.byref(count), arr)
            except Exception:
                continue
            if rc == 0:
                for idx in range(min(int(count.value), 256)):
                    pids.add(int(arr[idx].pid))
        return pids

    def _choose_index(
        self,
        lib: Any,
        device_count: int,
        preferred_index: int | None,
        target_pid: int | None,
    ) -> int:
        if preferred_index is not None:
            if 0 <= preferred_index < device_count:
                return preferred_index
            print(f"[Monitor] --gpu-index {preferred_index} 超出范围 0..{device_count - 1}，回退自动选择。")

        if target_pid is not None:
            for idx in range(device_count):
                handle = self._handle_for_index(lib, idx)
                if handle is not None and target_pid in self._gpu_running_pids(lib, handle):
                    return idx

        # Prefer the display-active (primary) NVIDIA GPU, then index 0.
        for idx in range(device_count):
            handle = self._handle_for_index(lib, idx)
            if handle is None:
                continue
            state = ctypes.c_uint(0)
            try:
                rc = lib.nvmlDeviceGetDisplayActive(handle, ctypes.byref(state))
            except Exception:
                rc = -1
            if rc == 0 and int(state.value) != 0:
                return idx
        return 0

    def _init_nvml(self, preferred_index: int | None, target_pid: int | None) -> None:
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
            count = ctypes.c_uint(0)
            if lib.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or count.value == 0:
                lib.nvmlShutdown()
                return
            index = self._choose_index(lib, int(count.value), preferred_index, target_pid)
            handle = self._handle_for_index(lib, index)
            if handle is None:
                lib.nvmlShutdown()
                return
            self._nvml = lib
            self._handle = handle
            self.gpu_index = index
            name_buf = ctypes.create_string_buffer(128)
            if lib.nvmlDeviceGetName(handle, name_buf, 128) == 0:
                self.gpu_name = name_buf.value.decode("utf-8", errors="ignore").strip()
            mem = _NvmlMem()
            if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
                self.vram_total_mib = mem.total / 1048576.0
        except Exception:
            self._nvml = None

    def sample(self) -> dict[str, float]:
        result: dict[str, float]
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
                result = {
                    "gpu_util_pct": float(util.gpu) if rc_u == 0 else -1.0,
                    "gpu_mem_ctrl_pct": float(util.memory) if rc_u == 0 else -1.0,
                    "gpu_vram_used_mib": round(mem.used / 1048576.0, 1) if rc_m == 0 else -1.0,
                    "gpu_power_w": round(pwr.value / 1000.0, 1) if rc_p == 0 else -1.0,
                    "gpu_clock_mhz": float(clk.value) if rc_c == 0 else -1.0,
                    "gpu_temp_c": float(temp.value) if rc_t == 0 else -1.0,
                }
                if any(v >= 0.0 for v in result.values()):
                    self.valid_samples += 1
                return result
            except Exception:
                pass
        result = self._sample_smi_fallback()
        if any(v >= 0.0 for v in result.values()):
            self.valid_samples += 1
        return result

    def _sample_smi_fallback(self) -> dict[str, float]:
        if self._smi_unavailable:
            return self._na_sample()
        try:
            r = subprocess.run(
                [
                    "nvidia-smi",
                    "-i",
                    str(self.gpu_index),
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
            # Permanent for this recording session: avoid repeatedly paying
            # the nvidia-smi timeout when the backend is not usable.
            self._smi_unavailable = True
        except Exception:
            self._smi_unavailable = True
        return self._na_sample()

    def close(self) -> None:
        if self._nvml is not None:
            try:
                self._nvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml = None


def detect_live_profile() -> tuple[str, bool]:
    """Return (profile_name, verified).

    `stock` is only reported when the original backup can be loaded and the
    live files genuinely verify as stock. If no trustworthy backup exists we
    deliberately return `unverified` instead of silently claiming stock.
    """
    try:
        loaded = mod_tool.load_and_verify_backup()
        if loaded is None:
            return "unverified", False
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
            return "stock", True
        if overall.startswith("profile:"):
            return overall.split(":", 1)[1], True
        return overall.replace(":", "_"), False
    except Exception:
        return "unknown", False


def _exe_under_root(exe: str, game_root: pathlib.Path) -> bool:
    if not exe:
        return False
    try:
        exe_norm = os.path.normcase(os.path.realpath(exe))
        root_norm = os.path.normcase(os.path.realpath(str(game_root)))
        return exe_norm == root_norm or exe_norm.startswith(root_norm + os.sep)
    except OSError:
        return False


def find_game_process(game_root: pathlib.Path | None = None) -> psutil.Process | None:
    matches: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name == mod_tool.GAME_EXE_NAME.lower():
                matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if not matches:
        return None
    if game_root is not None:
        rooted = [p for p in matches if _exe_under_root(p.info.get("exe") or "", game_root)]
        if rooted:
            return rooted[0]
        print(f"[Monitor] 发现 {len(matches)} 个 {mod_tool.GAME_EXE_NAME}，均不在指定游戏目录 {game_root} 下，已忽略。")
        return None
    return matches[0]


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
    vals = [
        float(r[key])
        for r in rows
        if isinstance(r.get(key), (int, float)) and float(r[key]) >= 0.0
    ]
    if not vals:
        return {
            "available": False,
            "valid_samples": 0,
            "mean": 0.0,
            "p95": 0.0,
            "max": 0.0,
            "min": 0.0,
        }
    return {
        "available": True,
        "valid_samples": len(vals),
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


_LOG_TS_RE = re.compile(r"^\[(\d\d:\d\d:\d\d\.\d+)\]")
_MJLOG_NAME_RE = re.compile(r"MJLog_(\d{4})_(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})")


class _LogTimeline:
    """Expand time-of-day log stamps into a monotonic, date-aware timeline."""

    def __init__(self, anchor_date: datetime.date) -> None:
        self._base_epoch = datetime.datetime.combine(anchor_date, datetime.time.min).timestamp()
        self._day_offset = 0
        self._last_sec: float | None = None

    def epoch(self, hms: str) -> float:
        sec = _hms_to_sec(hms)
        if self._last_sec is not None and sec + 1.0 < self._last_sec - 43200.0:
            self._day_offset += 1
        self._last_sec = sec
        return self._base_epoch + self._day_offset * 86400.0 + sec


def _mjlog_anchor_date(path: pathlib.Path, fallback_epoch: float) -> datetime.date:
    m = _MJLOG_NAME_RE.search(path.name)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime.date(year, month, day)
        except ValueError:
            pass
    return datetime.date.fromtimestamp(fallback_epoch)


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
        timeline = _LogTimeline(_mjlog_anchor_date(mj_path, start_epoch))
        parsed_lines: list[tuple[float, str, str]] = []
        for line in mj_lines:
            mt = _LOG_TS_RE.match(line)
            if not mt:
                continue
            ts = mt.group(1)
            try:
                ep = timeline.epoch(ts)
            except ValueError:
                continue
            parsed_lines.append((ep, ts, line))

        loads = [item for item in parsed_lines if "切换场景流程完成" in item[2]]
        quits = [item for item in parsed_lines if "game quitting" in item[2]]
        if loads:
            last_load_ep, _last_load_ts, last_load_line = loads[-1]
            ml_fr = re.search(r"\[帧:(\d+)\]", last_load_line)
            ml_ms = re.search(r"总计加载时长:(\d+)ms", last_load_line)
            # Load time is useful even when the user stops manually or the log
            # has no clean "game quitting" line.
            if ml_ms:
                out["load_time_ms"] = int(ml_ms.group(1))
            if ml_fr:
                lf = int(ml_fr.group(1))
                if quits:
                    end_ep, quit_ts, _ = quits[-1]
                else:
                    end_ep = end_epoch
                    quit_ts = datetime.datetime.fromtimestamp(end_epoch).strftime("%H:%M:%S.%f")[:-3]
                segs: list[dict[str, Any]] = []
                cur_start = (_last_load_ts, last_load_ep, lf)
                world_visible = True
                if end_ep > last_load_ep:
                    for ep, ts, line in parsed_lines:
                        if ep <= last_load_ep + 1e-6:
                            continue
                        if ep > end_ep + 1e-6:
                            break
                        if "BRGRequest scene=unity_forestfield_art, target=False" in line and world_visible:
                            mf = re.search(r"frame=(\d+)", line)
                            if mf:
                                segs.append(
                                    {
                                        "start": cur_start[0],
                                        "end": ts,
                                        "start_epoch": round(cur_start[1], 6),
                                        "end_epoch": round(ep, 6),
                                        "dt_s": round(ep - cur_start[1], 2),
                                        "frames": int(mf.group(1)) - cur_start[2],
                                    }
                                )
                                world_visible = False
                        elif "BRGRequest scene=unity_forestfield_art, target=True" in line and not world_visible:
                            mf = re.search(r"frame=(\d+)", line)
                            if mf:
                                cur_start = (ts, ep, int(mf.group(1)))
                                world_visible = True
                    if world_visible:
                        segs.append(
                            {
                                "start": cur_start[0],
                                "end": quit_ts,
                                "start_epoch": round(cur_start[1], 6),
                                "end_epoch": round(end_ep, 6),
                                "dt_s": round(end_ep - cur_start[1], 2),
                                "frames": max(0, total_frames - cur_start[2]) if total_frames > 0 else 0,
                            }
                        )
                pure_dt = sum(s["dt_s"] for s in segs if s["dt_s"] > 0)
                pure_df = sum(s["frames"] for s in segs if s["dt_s"] > 0)
                out["pure_world_segments"] = segs
                out["pure_world_dt_s"] = round(pure_dt, 2)
                out["pure_world_frames"] = pure_df
                if pure_dt > 0 and pure_df > 0:
                    out["pure_world_fps"] = round(pure_df / pure_dt, 2)
    return out


def filter_open_world_samples(
    rows: list[dict[str, Any]], segments: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], bool]:
    """Filter hardware rows to open-world intervals.

    Returns (rows, matched). `matched` is False when the window could not be
    applied (no segments, or fewer than 5 samples landed inside it), so the
    caller never mistakes a full-run fallback for a genuine OW window.
    """
    if not segments:
        return rows, False

    epoch_ranges = _segment_epoch_ranges(segments)
    filtered: list[dict[str, Any]] = []
    if epoch_ranges is not None:
        day_start = datetime.datetime.combine(
            datetime.date.fromtimestamp(epoch_ranges[0][0]), datetime.time.min
        ).timestamp()
        for row in rows:
            ts_epoch = row.get("ts_epoch")
            if isinstance(ts_epoch, (int, float)):
                cand = float(ts_epoch)
                if any(s - 1e-3 <= cand <= e + 1e-3 for s, e in epoch_ranges):
                    filtered.append(row)
            else:
                ts_local = str(row.get("ts_local") or "")
                if not ts_local:
                    continue
                cand = day_start + _hms_to_sec(ts_local)
                if any(
                    s - 1e-3 <= cand + shift <= e + 1e-3
                    for s, e in epoch_ranges
                    for shift in (0.0, -86400.0, 86400.0)
                ):
                    filtered.append(row)
    else:
        legacy_ranges = _unwrapped_hms_ranges(segments)
        for row in rows:
            ts_local = str(row.get("ts_local") or "")
            if not ts_local:
                continue
            if _hms_in_ranges(_hms_to_sec(ts_local), legacy_ranges):
                filtered.append(row)

    if len(filtered) >= 5:
        return filtered, True
    return rows, False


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
                elif k.startswith("gpu_"):
                    # GPU fields use -1 as the "missing / failed sample"
                    # sentinel so summary aggregation can distinguish a real
                    # 0 W / 0 % from no data at all.
                    item[k] = -1.0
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
    gpu_valid_samples = sum(
        1
        for nr in num_rows
        if any(nr.get(key, -1.0) >= 0.0 for key in GPU_METRIC_FIELDS)
    )

    return {
        "samples": len(num_rows),
        "gpu_available": gpu_valid_samples > 0,
        "gpu_valid_samples": gpu_valid_samples,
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

    def stat(section: dict[str, Any], key: str, field: str, fmt: str, scale: float = 1.0) -> str:
        data = section.get(key) or {}
        if not data.get("available", True):
            return "N/A"
        return fmt.format(float(data.get(field, 0.0)) * scale)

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
    ft = summary.get("frametime_open_world") if summary.get("used_open_world_window") else summary.get("frametime_full")
    if ft and ft.get("available"):
        print(
            f"  逐帧帧率统计   : Avg {ft['avg_fps']:.1f} FPS | 1% Low {ft['low_1pct_fps']:.1f} FPS "
            f"| 0.1% Low {ft['low_01pct_fps']:.1f} FPS | P99 {ft['p99_ft_ms']:.1f} ms | Max {ft['max_ft_ms']:.1f} ms"
        )
        print(
            f"  卡顿帧统计     : >33.3ms(30fps)={ft['stutter_33ms']} 帧 | >50ms={ft['stutter_50ms']} 帧 "
            f"| >100ms={ft['stutter_100ms']} 帧 | >2s={ft.get('extreme_stall_2000ms', 0)} 帧 "
            f"(共 {ft['frame_count']} 帧, 来源={ft['source']})"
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
    if not hw.get("gpu_available", True):
        print("  GPU 数据       : N/A（本次全部 GPU 采样失败，未伪装成 0）")
    else:
        print(
            f"  GPU 核心占用   : 均值 {stat(hw, 'gpu_util_pct', 'mean', '{:.1f}')}% "
            f"| P95 {stat(hw, 'gpu_util_pct', 'p95', '{:.1f}')}% | 峰值 {stat(hw, 'gpu_util_pct', 'max', '{:.1f}')}% "
            f"(显存控制器均值 {stat(hw, 'gpu_mem_ctrl_pct', 'mean', '{:.1f}')}%)"
        )
        delta_available = (
            summary.get("vram_baseline_available", True)
            and (hw.get("gpu_vram_delta_mib") or {}).get("available", True)
        )
        delta_text = (
            f"游戏净增量均值 {stat(hw, 'gpu_vram_delta_mib', 'mean', '{:.0f}')} MiB "
            f"(峰值 {stat(hw, 'gpu_vram_delta_mib', 'max', '{:.0f}')} MiB)"
            if delta_available
            else "游戏净增量 N/A（未采集到启动前空闲显存基线）"
        )
        print(
            f"  GPU 显存占用   : 总显存均值 {stat(hw, 'gpu_vram_used_mib', 'mean', '{:.0f}')} MiB "
            f"(峰值 {stat(hw, 'gpu_vram_used_mib', 'max', '{:.0f}')} MiB) | {delta_text}"
        )
        print(
            f"  GPU 功耗/频率  : 功耗均值 {stat(hw, 'gpu_power_w', 'mean', '{:.1f}')} W "
            f"(峰值 {stat(hw, 'gpu_power_w', 'max', '{:.1f}')} W) "
            f"| 频率均值 {stat(hw, 'gpu_clock_mhz', 'mean', '{:.0f}')} MHz "
            f"| 温度均值 {stat(hw, 'gpu_temp_c', 'mean', '{:.1f}')} °C"
        )
    print(f"  数据已保存     : {summary['summary_path']}")


class FrametimeStreamWriter:
    """Append per-frame samples to disk in small batches during recording."""

    def __init__(self, path: pathlib.Path) -> None:
        self.path = path
        self.count = 0
        self._fh: Any = None
        self._writer: Any = None
        self._last_flush_count = 0
        self._last_flush_time = time.monotonic()

    @property
    def wrote_any(self) -> bool:
        return self.count > 0

    def write_batch(self, batch: list[tuple[float, float]]) -> None:
        if not batch:
            return
        if self._fh is None:
            self._fh = self.path.open("w", newline="", encoding="utf-8")
            self._writer = csv.writer(self._fh)
            self._writer.writerow(["ts_epoch", "ts_local", "frametime_ms"])
        for ts_ep, ft_ms in batch:
            self._writer.writerow(
                [
                    round(ts_ep, 4),
                    datetime.datetime.fromtimestamp(ts_ep).strftime("%H:%M:%S.%f")[:-3],
                    ft_ms,
                ]
            )
        self.count += len(batch)
        now = time.monotonic()
        if self.count - self._last_flush_count >= 120 or now - self._last_flush_time >= 1.0:
            self._fh.flush()
            self._last_flush_count = self.count
            self._last_flush_time = now

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
            finally:
                self._fh.close()
                self._fh = None


def _load_frametime_rows(path: pathlib.Path) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    try:
        with path.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                try:
                    out.append((float(row["ts_epoch"]), float(row["frametime_ms"])))
                except (KeyError, TypeError, ValueError):
                    continue
    except OSError:
        return []
    return out


def _run_summary_dir(run: dict[str, Any]) -> pathlib.Path:
    raw = run.get("_summary_file") or run.get("summary_path")
    if raw:
        p = pathlib.Path(str(raw))
        return p.parent if p.suffix == ".json" or p.name.endswith(".summary.json") else p
    return BENCH_DIR


def _resolve_run_asset(run: dict[str, Any], filename_key: str, path_key: str) -> pathlib.Path | None:
    base = _run_summary_dir(run)
    filename = run.get(filename_key)
    if isinstance(filename, str) and filename:
        for cand in (base / filename, BENCH_DIR / filename):
            if cand.exists():
                return cand
    raw = run.get(path_key)
    if isinstance(raw, str) and raw:
        p = pathlib.Path(raw)
        if p.exists():
            return p
        for cand in (base / p.name, BENCH_DIR / p.name):
            if cand.exists():
                return cand
    return None


def cmd_record(
    label: str | None,
    interval: float,
    max_seconds: float | None = None,
    game_root: pathlib.Path | None = None,
    gpu_index: int | None = None,
) -> int:
    if not math.isfinite(interval) or interval < 0.05:
        raise SystemExit("[错误] --interval 必须为不小于 0.05 的有限正数。")
    if max_seconds is not None and (not math.isfinite(max_seconds) or max_seconds <= 0):
        raise SystemExit("[错误] --max-seconds 必须为有限正数。")

    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    profile, profile_verified = detect_live_profile()
    run_label = label.strip() if label else profile
    logical_cpus = psutil.cpu_count(logical=True) or 1
    ram_total_gib = psutil.virtual_memory().total / 1073741824.0

    stop_flag = False
    gpu: GpuSampler | None = None
    ft_tracker: FrameTimeTracker | None = None
    ft_writer: FrametimeStreamWriter | None = None

    def _on_sigint(_sig: int, _frame: Any) -> None:
        nonlocal stop_flag
        stop_flag = True

    signal.signal(signal.SIGINT, _on_sigint)

    try:
        proc = find_game_process(game_root)
        gpu = GpuSampler(gpu_index, proc.pid if proc is not None else None)
        state_text = f"{profile} ({'已验证' if profile_verified else '未验证'})"
        idle_vram_samples: list[float] = []
        if proc is None:
            print(f"[Monitor] 当前磁盘实测 Mod 状态: {state_text} (本次标签: {run_label})")
            print(f"[Monitor] 检测到显卡: {gpu.gpu_name} (index={gpu.gpu_index}, {gpu.vram_total_mib:.0f} MiB), "
                  f"{logical_cpus} 逻辑核, {ram_total_gib:.1f} GiB 内存")
            for _ in range(3):
                g = gpu.sample()
                if g["gpu_vram_used_mib"] >= 0:
                    idle_vram_samples.append(g["gpu_vram_used_mib"])
                time.sleep(0.15)
            vram_baseline_available = bool(idle_vram_samples)
            idle_vram_mib = (
                round(statistics.fmean(idle_vram_samples), 1) if vram_baseline_available else None
            )
            if idle_vram_mib is not None:
                print(f"[Monitor] 空闲基线显存: {idle_vram_mib:.0f} MiB。现在请启动游戏，"
                      f"检测到 {mod_tool.GAME_EXE_NAME} 后自动开始采集（Ctrl+C 取消）...")
            else:
                print("[Monitor] 未能采集到空闲显存基线；本轮游戏净显存增量将记为 N/A。"
                      f"现在请启动游戏，检测到 {mod_tool.GAME_EXE_NAME} 后自动开始采集（Ctrl+C 取消）...")
            while proc is None and not stop_flag:
                time.sleep(0.5)
                proc = find_game_process(game_root)
            if proc is None:
                print("[Monitor] 已取消等待。")
                return 1
        else:
            vram_baseline_available = False
            idle_vram_mib = None
            print(f"[Monitor] 游戏已在运行 (PID={proc.pid}, Mod状态={state_text})，立即附着开始采集"
                  "（Ctrl+C 手动结束）。未采集到启动前空闲显存基线，净增量记为 N/A。")

        start_epoch = time.time()
        stamp = datetime.datetime.fromtimestamp(start_epoch).strftime("%Y%m%d_%H%M%S")
        safe_label = re.sub(r"[^A-Za-z0-9_\-]+", "_", run_label).strip("_") or profile
        base_name = f"{stamp}_{safe_label}"
        csv_path = BENCH_DIR / f"{base_name}.csv"
        summary_path = BENCH_DIR / f"{base_name}.summary.json"
        ft_csv_path_obj = BENCH_DIR / f"{base_name}.frametimes.csv"

        print(f"[Monitor] 已附着 {mod_tool.GAME_EXE_NAME} (PID={proc.pid}) -> 正在每 {interval:.2f}s 采集一次，"
              "游戏退出或手动停止后自动生成报告...")

        psutil.cpu_percent(interval=None)
        try:
            proc.cpu_percent(interval=None)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        proc_tracker = SystemProcessCpuTracker(logical_cpus)
        exclude_pids = {proc.pid, os.getpid()}
        ft_tracker = FrameTimeTracker(proc.pid, retain_frames=False)
        ft_writer = FrametimeStreamWriter(ft_csv_path_obj)
        if ft_tracker.source == "etw_dxgi":
            print("[Monitor] 逐帧 1% Low 引擎: 已启用原生 Windows ETW (Microsoft-Windows-DXGI)")
        elif ft_tracker.source == "rtss_shm":
            print("[Monitor] 逐帧 1% Low 引擎: 已连接 RTSS 共享内存 (RTSSSharedMemoryV2，免管理员)")
        else:
            print("[Monitor] 逐帧 1% Low 提示: 未检测到 RTSS 且非管理员权限（开启 RTSS 或以管理员运行即可采集 1% Low）")

        rows: list[dict[str, Any]] = []
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            writer.writeheader()
            next_tick = time.perf_counter() + interval
            tick_count = 0

            while not stop_flag:
                now_perf = time.perf_counter()
                if now_perf < next_tick:
                    time.sleep(next_tick - now_perf)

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
                inst_fps, p99_ft_ms = ft_tracker.poll(now_epoch)
                ft_writer.write_batch(ft_tracker.last_batch)
                vm = psutil.virtual_memory()
                g = gpu.sample()
                vram_used = g["gpu_vram_used_mib"]
                if vram_used < 0:
                    vram_delta: float | None = -1.0
                elif idle_vram_mib is not None:
                    vram_delta = round(max(0.0, vram_used - idle_vram_mib), 1)
                else:
                    vram_delta = None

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
                    "inst_fps": inst_fps,
                    "p99_ft_ms": p99_ft_ms,
                }
                rows.append(row)
                writer.writerow(row)
                tick_count += 1
                if tick_count % 10 == 0:
                    fh.flush()
                    extra_fps = f" FPS={row['inst_fps']:.0f}(P99:{row['p99_ft_ms']:.1f}ms)" if row["inst_fps"] > 0 else ""
                    extra_bg = (
                        f" 后台={row['other_cpu_pct']:.0f}%({row['top_other_proc']} {row['top_other_cpu_pct']:.0f}%)"
                        if row["other_cpu_pct"] >= 15.0 and row["top_other_proc"]
                        else ""
                    )
                    gpu_util_text = f"{row['gpu_util_pct']:4.0f}%" if row["gpu_util_pct"] >= 0 else " N/A"
                    vram_text = f"{row['gpu_vram_used_mib']:.0f}MiB" if row["gpu_vram_used_mib"] >= 0 else "N/A"
                    power_text = f"{row['gpu_power_w']:.0f}W" if row["gpu_power_w"] >= 0 else "N/A"
                    print(
                        f"  [{row['elapsed_s']:6.1f}s] CPU={row['proc_cpu_pct']:4.1f}%({row['proc_cpu_threads_eq']:.1f}核) "
                        f"RAM={row['proc_rss_mib']/1024:.2f}GiB(私{row['proc_private_mib']/1024:.2f}G) "
                        f"GPU={gpu_util_text} VRAM={vram_text} {power_text}{extra_fps}{extra_bg}",
                        flush=True,
                    )
                if max_seconds is not None and elapsed >= max_seconds:
                    break
                # Never try to "catch up" missed ticks after a slow sample
                # (e.g. nvidia-smi timeout), which would otherwise busy-loop.
                next_tick = max(next_tick + interval, time.perf_counter())
            fh.flush()

        final_batch = ft_tracker.close()
        ft_writer.write_batch(final_batch)
        ft_writer.close()
        end_epoch = time.time()
        print("\n[Monitor] 采集已结束，等待 2 秒待 Player.log / MJLog 落盘后自动汇总...")
        time.sleep(2.0)

        engine = parse_engine_logs(start_epoch, end_epoch)
        ow_rows, ow_matched = filter_open_world_samples(rows, engine.get("pure_world_segments", []))
        used_ow = ow_matched and len(ow_rows) >= 5

        ft_frames = _load_frametime_rows(ft_csv_path_obj) if ft_writer.wrote_any else []
        ft_csv_path = str(ft_csv_path_obj) if ft_writer.wrote_any else None
        ft_full = compute_frametime_stats(ft_frames, None, ft_tracker.source)
        ft_ow = (
            compute_frametime_stats(ft_frames, engine.get("pure_world_segments", []), ft_tracker.source)
            if used_ow
            else ft_full
        )
        gpu_valid_samples = gpu.valid_samples

        summary = {
            "version": 1,
            "run_id": base_name,
            "label": run_label,
            "profile": profile,
            "profile_verified": profile_verified,
            "start_iso": datetime.datetime.fromtimestamp(start_epoch).isoformat(timespec="seconds"),
            "end_iso": datetime.datetime.fromtimestamp(end_epoch).isoformat(timespec="seconds"),
            "duration_s": round(end_epoch - start_epoch, 2),
            "interval_s": interval,
            "cpu_threads": logical_cpus,
            "ram_total_gib": round(ram_total_gib, 2),
            "gpu_name": gpu.gpu_name,
            "gpu_index": gpu.gpu_index,
            "gpu_vram_total_mib": round(gpu.vram_total_mib, 1),
            "gpu_available": gpu_valid_samples > 0,
            "gpu_valid_samples": gpu_valid_samples,
            "vram_baseline_available": vram_baseline_available,
            "idle_vram_mib": idle_vram_mib,
            "csv_path": str(csv_path),
            "csv_file": csv_path.name,
            "frametimes_csv_path": ft_csv_path,
            "frametimes_csv_file": pathlib.Path(ft_csv_path).name if ft_csv_path else None,
            "summary_path": str(summary_path),
            "summary_file": summary_path.name,
            "used_open_world_window": used_ow,
            "engine": engine,
            "hw_full": compute_hw_stats(rows),
            "hw_open_world": compute_hw_stats(ow_rows),
            "frametime_full": ft_full,
            "frametime_open_world": ft_ow,
        }
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print_run_summary(summary)
        return 0
    finally:
        try:
            if ft_tracker is not None:
                tail = ft_tracker.close()
                if ft_writer is not None:
                    ft_writer.write_batch(tail)
        except Exception:
            pass
        try:
            if ft_writer is not None:
                ft_writer.close()
        except Exception:
            pass
        if gpu is not None:
            gpu.close()


def load_all_summaries() -> list[dict[str, Any]]:
    if not BENCH_DIR.exists():
        return []
    out = []
    for p in sorted(BENCH_DIR.glob("*.summary.json")):
        try:
            record = json.loads(p.read_text(encoding="utf-8"))
            # Keep the actual on-disk location (not the possibly stale
            # absolute path stored in an older record) for asset resolution.
            record["_summary_file"] = str(p.resolve())
            out.append(record)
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
        gpu_stat = hw.get("gpu_util_pct") or {}
        vram_stat = hw.get("gpu_vram_used_mib") or {}
        gpu_str = f"{gpu_stat['mean']:4.1f}%" if gpu_stat.get("available", True) else "    N/A"
        vram_str = f"{vram_stat['mean']:.0f}MiB" if vram_stat.get("available", True) else "N/A"
        scope = "OW" if r.get("used_open_world_window") else "ALL"
        print(
            f"  {r['run_id']:28s} | profile={r['profile']:10s} | scope={scope:3s} | {fps_str:10s} | "
            f"CPU={hw['proc_cpu_pct']['mean']:4.1f}% | RAM={hw['proc_rss_mib']['mean']/1024:.2f}GiB | "
            f"GPU={gpu_str} | VRAM={vram_str}"
        )
    return 0


def _resolve_run(runs: list[dict[str, Any]], token: str) -> dict[str, Any]:
    for r in reversed(runs):
        if r["run_id"] == token or r["label"] == token or r["profile"] == token or token in r["run_id"]:
            return r
    raise SystemExit(f"[错误] 未找到匹配的采集记录: {token}")


def _load_csv_rows(csv_path: str) -> list[dict[str, Any]]:
    out = []
    p = pathlib.Path(csv_path)
    if not p.exists():
        return out
    with p.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            parsed: dict[str, Any] = {}
            for k in CSV_FIELDS:
                if k in CSV_STR_FIELDS:
                    if k == "ts_local":
                        parsed[k] = row.get(k) or ""
                    continue
                val = row.get(k)
                parsed[k] = float(val) if (val is not None and val != "") else 0.0
            out.append(parsed)
    return out


def _rel_sec_from_hms(hms: str, anchor_sec: float) -> float:
    diff = _hms_to_sec(hms) - anchor_sec
    if diff < -43200.0:
        diff += 86400.0
    elif diff > 43200.0:
        diff -= 86400.0
    return diff


def _align_rows_to_open_world(
    run: dict[str, Any],
    rows: list[dict[str, Any]],
    pre_s: float = 10.0,
) -> tuple[list[float], list[dict[str, Any]], bool]:
    segs = [s for s in (run.get("engine", {}).get("pure_world_segments") or []) if s.get("dt_s", 0) > 0]
    if not rows or not run.get("used_open_world_window") or not segs:
        return [r["elapsed_s"] for r in rows], rows, False
    epoch_ranges = _segment_epoch_ranges(segs)
    if epoch_ranges is not None:
        t0_epoch = epoch_ranges[0][0]
        t_end_epoch = max(e for _, e in epoch_ranges)
        aligned_t: list[float] = []
        aligned_rows: list[dict[str, Any]] = []
        for r in rows:
            ts_epoch = r.get("ts_epoch")
            if not isinstance(ts_epoch, (int, float)):
                continue
            rt = float(ts_epoch) - t0_epoch
            if -pre_s <= rt <= (t_end_epoch - t0_epoch + 1.5):
                aligned_t.append(rt)
                aligned_rows.append(r)
        if len(aligned_rows) < 5:
            return [r["elapsed_s"] for r in rows], rows, False
        return aligned_t, aligned_rows, True

    t0_sec = _hms_to_sec(segs[0]["start"])
    t_end_rel = max(_rel_sec_from_hms(s["end"], t0_sec) for s in segs)
    aligned_t: list[float] = []
    aligned_rows: list[dict[str, Any]] = []
    for r in rows:
        ts_local = r.get("ts_local")
        if not ts_local:
            continue
        rt = _rel_sec_from_hms(ts_local, t0_sec)
        if -pre_s <= rt <= (t_end_rel + 1.5):
            aligned_t.append(rt)
            aligned_rows.append(r)
    if len(aligned_rows) < 5:
        return [r["elapsed_s"] for r in rows], rows, False
    return aligned_t, aligned_rows, True


def generate_comparison_chart(
    run_a: dict[str, Any], run_b: dict[str, Any], out_png: pathlib.Path
) -> tuple[pathlib.Path | None, str | None]:
    try:
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        import numpy as np
    except ImportError:
        return None, "未安装 matplotlib，无法生成图表（文本对比不受影响）。"

    for fp in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(fp):
            font_manager.fontManager.addfont(fp)
    plt.rcParams["font.family"] = "Microsoft YaHei"
    plt.rcParams["axes.unicode_minus"] = False

    BG, CARD, BORDER, TEXT, MUTED = "#0F172A", "#1E293B", "#334155", "#F8FAFC", "#94A3B8"
    COL_A, COL_B, COL_A2, COL_B2 = "#F43F5E", "#10B981", "#FB923C", "#38BDF8"

    hw_a = run_a["hw_open_world"] if run_a.get("used_open_world_window") else run_a["hw_full"]
    hw_b = run_b["hw_open_world"] if run_b.get("used_open_world_window") else run_b["hw_full"]
    csv_a = _resolve_run_asset(run_a, "csv_file", "csv_path")
    csv_b = _resolve_run_asset(run_b, "csv_file", "csv_path")
    rows_a = _load_csv_rows(str(csv_a)) if csv_a is not None else []
    rows_b = _load_csv_rows(str(csv_b)) if csv_b is not None else []
    if not rows_a and not rows_b:
        return None, "两轮采集均未找到可用的 CSV 数据，无法生成曲线图（文本对比不受影响）。"

    used_ow_a = bool(run_a.get("used_open_world_window"))
    used_ow_b = bool(run_b.get("used_open_world_window"))
    scope_a = "纯大世界窗口" if used_ow_a else "全程运行"
    scope_b = "纯大世界窗口" if used_ow_b else "全程运行"
    mixed_scope = used_ow_a != used_ow_b
    missing_csv_note = None
    if not rows_a or not rows_b:
        missing_csv_note = f"注意：{'A' if not rows_a else 'B'} 轮缺少 CSV，图中仅绘制另一轮曲线。"

    def metric_mean(section: dict[str, Any], key: str) -> float | None:
        data = section.get(key) or {}
        return float(data["mean"]) if data.get("available", True) else None

    ta_al, ra_al, ok_a = _align_rows_to_open_world(run_a, rows_a, pre_s=10.0)
    tb_al, rb_al, ok_b = _align_rows_to_open_world(run_b, rows_b, pre_s=10.0)
    aligned_ow = ok_a and ok_b
    if aligned_ow:
        ta, rows_a = ta_al, ra_al
        tb, rows_b = tb_al, rb_al
    else:
        ta = [r["elapsed_s"] for r in rows_a]
        tb = [r["elapsed_s"] for r in rows_b]

    name_a = f"{run_a['label']} ({run_a['profile']})"
    name_b = f"{run_b['label']} ({run_b['profile']})"

    fig, axes = plt.subplots(2, 2, figsize=(15, 9.2), dpi=180)
    fig.patch.set_facecolor(BG)
    chart_title = f"实机同路线硬件占用对比：{name_a}  vs  {name_b}"
    if mixed_scope:
        chart_title += f"\n注意：两轮统计口径不一致  A={scope_a} / B={scope_b}"
    fig.suptitle(
        chart_title,
        fontsize=15.5,
        fontweight="bold",
        color=TEXT,
        y=0.965,
    )
    fps_a = run_a["engine"].get("pure_world_fps")
    fps_b = run_b["engine"].get("pure_world_fps")
    subtitle = (
        f"口径: A={scope_a} / B={scope_b}  |  GPU: {run_b['gpu_name']}  |  "
        f"CPU: {run_b['cpu_threads']} 线程  |  RAM: {run_b['ram_total_gib']:.0f} GiB"
    )
    if fps_a is not None and fps_b is not None:
        subtitle += f"  |  大世界均帧: {fps_a:.1f} → {fps_b:.1f} FPS ({fps_b - fps_a:+.1f} FPS)"
    ft_a = run_a.get("frametime_open_world") if run_a.get("used_open_world_window") else run_a.get("frametime_full")
    ft_b = run_b.get("frametime_open_world") if run_b.get("used_open_world_window") else run_b.get("frametime_full")
    if ft_a and ft_b and ft_a.get("available") and ft_b.get("available"):
        subtitle += (
            f"  |  1% Low: {ft_a['low_1pct_fps']:.1f} → {ft_b['low_1pct_fps']:.1f} FPS"
            f"  |  0.1% Low: {ft_a['low_01pct_fps']:.1f} → {ft_b['low_01pct_fps']:.1f} FPS"
        )
    fig.text(0.5, 0.928, subtitle, ha="center", va="center", fontsize=10, color=MUTED)
    if mixed_scope:
        fig.text(
            0.5,
            0.902,
            f"⚠ 统计口径混用：A={scope_a}，B={scope_b}；请勿把差值当作同口径收益",
            ha="center",
            va="center",
            fontsize=10.5,
            color="#FCA5A5",
            fontweight="bold",
        )
    elif missing_csv_note:
        fig.text(0.5, 0.902, missing_csv_note, ha="center", va="center", fontsize=9.5, color="#FCD34D")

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

    xlabel_ts = "大世界对齐时间 (s)（t=0 为进图完成）" if aligned_ow else "运行时间 (s)"
    x_max_ts = max([t for t in (ta + tb)] or [1.0])

    def mark_ow_origin(ax: Any) -> None:
        if not aligned_ow:
            return
        ax.set_xlim(-10.0, x_max_ts + 1.5)
        ax.axvspan(-10.0, 0.0, color="#334155", alpha=0.22, zorder=0)
        ax.axvline(0.0, color="#CBD5E1", linestyle="--", linewidth=1.05, alpha=0.75, zorder=2)
        ax.text(
            0.8, 0.96, "进入大世界 (t=0s)",
            transform=ax.get_xaxis_transform(),
            color="#CBD5E1", fontsize=7.8, va="top", ha="left", alpha=0.9,
        )

    ax1 = axes[0, 0]
    if used_ow_a and used_ow_b:
        ax1_title = "① 核心均值对比（纯大世界窗口）"
    elif not used_ow_a and not used_ow_b:
        ax1_title = "① 核心均值对比（全程运行）"
    else:
        ax1_title = f"① 核心均值对比（口径 A={scope_a} / B={scope_b}）"
    style_ax(ax1, ax1_title, "数值")
    cats = ["进程CPU%", "GPU占用%", "物理内存\n(GiB)", "专用提交\n(GiB)", "总显存\n(GiB)"]
    va = [
        metric_mean(hw_a, "proc_cpu_pct"),
        metric_mean(hw_a, "gpu_util_pct"),
        (metric_mean(hw_a, "proc_rss_mib") or 0.0) / 1024.0 if metric_mean(hw_a, "proc_rss_mib") is not None else None,
        (metric_mean(hw_a, "proc_private_mib") or 0.0) / 1024.0 if metric_mean(hw_a, "proc_private_mib") is not None else None,
        (metric_mean(hw_a, "gpu_vram_used_mib") or 0.0) / 1024.0 if metric_mean(hw_a, "gpu_vram_used_mib") is not None else None,
    ]
    vb = [
        metric_mean(hw_b, "proc_cpu_pct"),
        metric_mean(hw_b, "gpu_util_pct"),
        (metric_mean(hw_b, "proc_rss_mib") or 0.0) / 1024.0 if metric_mean(hw_b, "proc_rss_mib") is not None else None,
        (metric_mean(hw_b, "proc_private_mib") or 0.0) / 1024.0 if metric_mean(hw_b, "proc_private_mib") is not None else None,
        (metric_mean(hw_b, "gpu_vram_used_mib") or 0.0) / 1024.0 if metric_mean(hw_b, "gpu_vram_used_mib") is not None else None,
    ]
    x = np.arange(len(cats))
    w = 0.36
    va_plot = [v if v is not None else 0.0 for v in va]
    vb_plot = [v if v is not None else 0.0 for v in vb]
    ba = ax1.bar(x - w / 2, va_plot, width=w, color=COL_A, label=name_a, zorder=3)
    bb = ax1.bar(x + w / 2, vb_plot, width=w, color=COL_B, label=name_b, zorder=3)
    ax1.set_xticks(x)
    ax1.set_xticklabels(cats, color=MUTED, fontsize=8.8)
    bar_top = max([v for v in va + vb if v is not None] or [100.0])
    ax1.set_ylim(0, bar_top * 1.18)
    ax1.legend(facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=8.5)
    for bars, vals, col in ((ba, va, "#FDA4AF"), (bb, vb, "#6EE7B7")):
        for bar, val in zip(bars, vals):
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                h + 1.2,
                f"{val:.1f}" if val is not None else "N/A",
                ha="center",
                va="bottom",
                fontsize=8.2,
                fontweight="bold",
                color=col,
            )

    ax2 = axes[0, 1]
    style_ax(ax2, "② 游戏进程 CPU 占用曲线 (%)" + ("（已对齐进图）" if aligned_ow else ""), "CPU 占用 (%)")
    if rows_a:
        ax2.plot(ta, [r["proc_cpu_pct"] for r in rows_a], color=COL_A, lw=1.6, alpha=0.9, label=f"{name_a} (均{hw_a['proc_cpu_pct']['mean']:.1f}%)")
    if rows_b:
        ax2.plot(tb, [r["proc_cpu_pct"] for r in rows_b], color=COL_B, lw=1.6, alpha=0.9, label=f"{name_b} (均{hw_b['proc_cpu_pct']['mean']:.1f}%)")
    mark_ow_origin(ax2)
    cpu_top = max([r["proc_cpu_pct"] for r in (rows_a + rows_b)] or [35.0])
    ax2.set_ylim(0, cpu_top * 1.22)
    ax2.set_xlabel(xlabel_ts, color=MUTED, fontsize=9)
    ax2.legend(facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=8.5, loc="upper right", framealpha=0.88)

    ax3 = axes[1, 0]
    style_ax(ax3, "③ 游戏内存占用曲线（物理 RSS 与专用提交 Private）", "内存 (GiB)")
    if rows_a:
        ax3.plot(ta, [r["proc_rss_mib"] / 1024.0 for r in rows_a], color=COL_A, lw=1.8, label=f"{name_a} RSS (峰{hw_a['proc_rss_mib']['max']/1024:.2f}G)")
        ax3.plot(ta, [r["proc_private_mib"] / 1024.0 for r in rows_a], color=COL_A2, lw=1.2, ls="--", alpha=0.8, label=f"{name_a} Private")
    if rows_b:
        ax3.plot(tb, [r["proc_rss_mib"] / 1024.0 for r in rows_b], color=COL_B, lw=1.8, label=f"{name_b} RSS (峰{hw_b['proc_rss_mib']['max']/1024:.2f}G)")
        ax3.plot(tb, [r["proc_private_mib"] / 1024.0 for r in rows_b], color=COL_B2, lw=1.2, ls="--", alpha=0.8, label=f"{name_b} Private")
    mark_ow_origin(ax3)
    mem_top = max([r["proc_private_mib"] / 1024.0 for r in (rows_a + rows_b)] or [14.0])
    ax3.set_ylim(0, mem_top * 1.16)
    ax3.set_xlabel(xlabel_ts, color=MUTED, fontsize=9)
    ax3.legend(facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=7.8, ncol=2, loc="lower right", framealpha=0.88)

    ax4 = axes[1, 1]
    style_ax(ax4, "④ GPU 核心占用 (%) 与总显存曲线 (GiB)", "GPU 占用 (%)")
    ax4_r = ax4.twinx()
    ax4_r.set_ylabel("总显存 (GiB)", color=MUTED, fontsize=9.5)
    ax4_r.tick_params(colors=MUTED, labelsize=8.8)
    ax4_r.spines["top"].set_visible(False)
    ax4_r.spines["right"].set_color(BORDER)
    lines = []
    gpu_a_mean = metric_mean(hw_a, "gpu_util_pct")
    gpu_b_mean = metric_mean(hw_b, "gpu_util_pct")
    vram_a_mean = metric_mean(hw_a, "gpu_vram_used_mib")
    vram_b_mean = metric_mean(hw_b, "gpu_vram_used_mib")
    if rows_a and gpu_a_mean is not None:
        lines += ax4.plot(
            ta,
            [r["gpu_util_pct"] if r["gpu_util_pct"] >= 0 else np.nan for r in rows_a],
            color=COL_A,
            lw=1.6,
            label=f"{name_a} GPU% (均{gpu_a_mean:.0f}%)",
        )
    if rows_a and vram_a_mean is not None:
        lines += ax4_r.plot(
            ta,
            [r["gpu_vram_used_mib"] / 1024.0 if r["gpu_vram_used_mib"] >= 0 else np.nan for r in rows_a],
            color=COL_A2,
            lw=1.2,
            ls=":",
            label=f"{name_a} VRAM (峰{hw_a['gpu_vram_used_mib']['max']/1024:.1f}G)",
        )
    if rows_b and gpu_b_mean is not None:
        lines += ax4.plot(
            tb,
            [r["gpu_util_pct"] if r["gpu_util_pct"] >= 0 else np.nan for r in rows_b],
            color=COL_B,
            lw=1.6,
            label=f"{name_b} GPU% (均{gpu_b_mean:.0f}%)",
        )
    if rows_b and vram_b_mean is not None:
        lines += ax4_r.plot(
            tb,
            [r["gpu_vram_used_mib"] / 1024.0 if r["gpu_vram_used_mib"] >= 0 else np.nan for r in rows_b],
            color=COL_B2,
            lw=1.2,
            ls=":",
            label=f"{name_b} VRAM (峰{hw_b['gpu_vram_used_mib']['max']/1024:.1f}G)",
        )
    if gpu_a_mean is None and gpu_b_mean is None:
        ax4.text(0.5, 0.5, "GPU 数据 N/A", transform=ax4.transAxes, ha="center", va="center",
                 color="#FCA5A5", fontsize=11, fontweight="bold")
    mark_ow_origin(ax4)
    ax4.set_ylim(0, 105)
    ax4.set_xlabel(xlabel_ts, color=MUTED, fontsize=9)
    if lines:
        ax4.legend(lines, [l.get_label() for l in lines], facecolor=BG, edgecolor=BORDER, labelcolor=TEXT, fontsize=7.6, ncol=2, loc="lower center", framealpha=0.90)

    plt.subplots_adjust(left=0.06, right=0.94, top=0.88, bottom=0.07, hspace=0.30, wspace=0.22)
    fig.savefig(out_png, facecolor=BG)
    plt.close(fig)
    return out_png, missing_csv_note


def cmd_compare(run_a_arg: str | None, run_b_arg: str | None, make_chart: bool) -> int:
    runs = load_all_summaries()
    if len(runs) < 2:
        print(f"[Compare] 需要至少 2 条采集记录才能对比（当前仅有 {len(runs)} 条）。")
        print("  请先在原版与开启 Mod 状态下各运行一次工具箱 [6] 性能监控采集。")
        return 1

    if run_a_arg and run_b_arg:
        run_a = _resolve_run(runs, run_a_arg)
        run_b = _resolve_run(runs, run_b_arg)
    else:
        known_profiles = set(getattr(mod_tool, "PROFILES", {}).keys()) | {"mimalloc", "mimalloc_lowcpu", "fps_max", "max_distance"}
        verified_runs = [r for r in runs if r.get("profile_verified") is True]
        stock_runs = [r for r in verified_runs if r["profile"] == "stock"]
        mod_runs = [r for r in verified_runs if r["profile"] in known_profiles]
        if stock_runs and mod_runs:
            run_a = stock_runs[-1]
            run_b = mod_runs[-1]
        else:
            print("[Compare] 自动 A/B 选择失败：未找到同时包含「已验证 stock」与「已验证优化预设」的记录。")
            print("  为避免把 unverified/unknown/partial 静默混入对比，请显式指定两个 run_id，例如：")
            print("  perf_monitor.py compare 20261204_113315_stock 20261204_113042_mimalloc --no-chart")
            return 1

    used_ow_a = bool(run_a.get("used_open_world_window"))
    used_ow_b = bool(run_b.get("used_open_world_window"))
    scope_a = "纯大世界" if used_ow_a else "全程"
    scope_b = "纯大世界" if used_ow_b else "全程"
    mixed_scope = used_ow_a != used_ow_b

    hw_a = run_a["hw_open_world"] if run_a.get("used_open_world_window") else run_a["hw_full"]
    hw_b = run_b["hw_open_world"] if run_b.get("used_open_world_window") else run_b["hw_full"]
    eng_a, eng_b = run_a["engine"], run_b["engine"]

    print("\n================================================================================")
    print(f"  对比 A (基线): {run_a['run_id']}  [profile={run_a['profile']}]")
    print(f"  对比 B (目标): {run_b['run_id']}  [profile={run_b['profile']}]")
    print(f"  统计口径     : A={scope_a} | B={scope_b}")
    if mixed_scope:
        print("  ⚠ 警告：两轮统计口径不一致（纯大世界 vs 全程），以下差值并非同口径收益！")
    print("================================================================================")

    def _mean(hw: dict[str, Any], key: str, enabled: bool = True) -> float | None:
        if not enabled:
            return None
        data = hw.get(key) or {}
        return float(data["mean"]) if data.get("available", True) else None

    def _peak(hw: dict[str, Any], key: str, enabled: bool = True) -> float | None:
        if not enabled:
            return None
        data = hw.get(key) or {}
        return float(data["max"]) if data.get("available", True) else None

    def _p95(hw: dict[str, Any], key: str, enabled: bool = True) -> float | None:
        if not enabled:
            return None
        data = hw.get(key) or {}
        return float(data["p95"]) if data.get("available", True) else None

    def _baseline_available(run: dict[str, Any]) -> bool:
        value = run.get("vram_baseline_available")
        if isinstance(value, bool):
            return value
        return float(run.get("idle_vram_mib") or 0.0) > 0.0

    def fmt_row(name: str, va: float | None, vb: float | None, unit: str) -> None:
        if va is None or vb is None:
            sa = "N/A" if va is None else f"{va:.2f} {unit}"
            sb = "N/A" if vb is None else f"{vb:.2f} {unit}"
            print(f"  {name:24s} | {sa:>13s} | {sb:>13s} | N/A")
            return
        diff = vb - va
        pct = f" ({diff/va*100:+.1f}%)" if abs(va) > 1e-6 else ""
        sign = "+" if diff > 0 else ""
        print(f"  {name:24s} | {va:9.2f} {unit:3s} | {vb:9.2f} {unit:3s} | {sign}{diff:.2f} {unit}{pct}")

    print(f"  {'指标':24s} | {'基线 A':>13s} | {'目标 B':>13s} | 差值 (B - A)")
    print("  " + "-" * 74)
    fmt_row("大世界均帧 FPS", eng_a.get("pure_world_fps"), eng_b.get("pure_world_fps"), "FPS")
    ft_a = run_a.get("frametime_open_world") if run_a.get("used_open_world_window") else run_a.get("frametime_full")
    ft_b = run_b.get("frametime_open_world") if run_b.get("used_open_world_window") else run_b.get("frametime_full")
    if (ft_a and ft_a.get("available")) or (ft_b and ft_b.get("available")):
        fmt_row("逐帧均帧 Avg FPS", ft_a.get("avg_fps") if ft_a else None, ft_b.get("avg_fps") if ft_b else None, "FPS")
        fmt_row("1% Low FPS", ft_a.get("low_1pct_fps") if ft_a else None, ft_b.get("low_1pct_fps") if ft_b else None, "FPS")
        fmt_row("0.1% Low FPS", ft_a.get("low_01pct_fps") if ft_a else None, ft_b.get("low_01pct_fps") if ft_b else None, "FPS")
        fmt_row("P99 帧时间", ft_a.get("p99_ft_ms") if ft_a else None, ft_b.get("p99_ft_ms") if ft_b else None, "ms")
        fmt_row("最大单帧耗时", ft_a.get("max_ft_ms") if ft_a else None, ft_b.get("max_ft_ms") if ft_b else None, "ms")
        fmt_row("卡顿帧 (>33.3ms)", ft_a.get("stutter_33ms") if ft_a else None, ft_b.get("stutter_33ms") if ft_b else None, "帧")
        fmt_row("重卡顿帧 (>50ms)", ft_a.get("stutter_50ms") if ft_a else None, ft_b.get("stutter_50ms") if ft_b else None, "帧")
        fmt_row("极长卡顿帧 (>2000ms)", ft_a.get("extreme_stall_2000ms") if ft_a else None,
                ft_b.get("extreme_stall_2000ms") if ft_b else None, "帧")
    fmt_row("进图加载耗时", eng_a.get("load_time_ms"), eng_b.get("load_time_ms"), "ms")
    fmt_row("UnloadUnused峰值", eng_a.get("unload_max_ms"), eng_b.get("unload_max_ms"), "ms")
    print("  " + "-" * 74)
    fmt_row("游戏进程 CPU 均值", _mean(hw_a, "proc_cpu_pct"), _mean(hw_b, "proc_cpu_pct"), "%")
    fmt_row("游戏进程 CPU P95", _p95(hw_a, "proc_cpu_pct"), _p95(hw_b, "proc_cpu_pct"), "%")
    fmt_row("游戏进程 CPU 峰值", _peak(hw_a, "proc_cpu_pct"), _peak(hw_b, "proc_cpu_pct"), "%")
    fmt_row("游戏占用逻辑核均值", _mean(hw_a, "proc_cpu_threads_eq"), _mean(hw_b, "proc_cpu_threads_eq"), "核")
    fmt_row("整机 CPU 均值", _mean(hw_a, "sys_cpu_pct"), _mean(hw_b, "sys_cpu_pct"), "%")
    other_a = (hw_a.get("other_cpu_pct") or {}).get(
        "mean", max(0.0, hw_a["sys_cpu_pct"]["mean"] - hw_a["proc_cpu_pct"]["mean"])
    )
    other_b = (hw_b.get("other_cpu_pct") or {}).get(
        "mean", max(0.0, hw_b["sys_cpu_pct"]["mean"] - hw_b["proc_cpu_pct"]["mean"])
    )
    fmt_row("非游戏后台 CPU 均值", other_a, other_b, "%")
    print("  " + "-" * 74)
    rss_a, rss_b = _mean(hw_a, "proc_rss_mib"), _mean(hw_b, "proc_rss_mib")
    priv_a, priv_b = _mean(hw_a, "proc_private_mib"), _mean(hw_b, "proc_private_mib")
    fmt_row("游戏物理内存 RSS 均值", rss_a / 1024 if rss_a is not None else None,
            rss_b / 1024 if rss_b is not None else None, "GiB")
    rss_pa, rss_pb = _peak(hw_a, "proc_rss_mib"), _peak(hw_b, "proc_rss_mib")
    fmt_row("游戏物理内存 RSS 峰值", rss_pa / 1024 if rss_pa is not None else None,
            rss_pb / 1024 if rss_pb is not None else None, "GiB")
    fmt_row("游戏专用提交 Private均值", priv_a / 1024 if priv_a is not None else None,
            priv_b / 1024 if priv_b is not None else None, "GiB")
    priv_pa, priv_pb = _peak(hw_a, "proc_private_mib"), _peak(hw_b, "proc_private_mib")
    fmt_row("游戏专用提交 Private峰值", priv_pa / 1024 if priv_pa is not None else None,
            priv_pb / 1024 if priv_pb is not None else None, "GiB")
    fmt_row("整机内存占用峰值", _peak(hw_a, "sys_ram_used_gib"), _peak(hw_b, "sys_ram_used_gib"), "GiB")
    print("  " + "-" * 74)
    fmt_row("GPU 核心占用均值", _mean(hw_a, "gpu_util_pct"), _mean(hw_b, "gpu_util_pct"), "%")
    fmt_row("GPU 核心占用 P95", _p95(hw_a, "gpu_util_pct"), _p95(hw_b, "gpu_util_pct"), "%")
    fmt_row("GPU 显存控制器均值", _mean(hw_a, "gpu_mem_ctrl_pct"), _mean(hw_b, "gpu_mem_ctrl_pct"), "%")
    fmt_row("GPU 总显存均值", _mean(hw_a, "gpu_vram_used_mib"), _mean(hw_b, "gpu_vram_used_mib"), "MiB")
    fmt_row("GPU 总显存峰值", _peak(hw_a, "gpu_vram_used_mib"), _peak(hw_b, "gpu_vram_used_mib"), "MiB")
    fmt_row(
        "游戏净显存增量均值",
        _mean(hw_a, "gpu_vram_delta_mib", _baseline_available(run_a)),
        _mean(hw_b, "gpu_vram_delta_mib", _baseline_available(run_b)),
        "MiB",
    )
    fmt_row("GPU 功耗均值", _mean(hw_a, "gpu_power_w"), _mean(hw_b, "gpu_power_w"), "W")
    fmt_row("GPU 核心频率均值", _mean(hw_a, "gpu_clock_mhz"), _mean(hw_b, "gpu_clock_mhz"), "MHz")
    fmt_row("GPU 温度均值", _mean(hw_a, "gpu_temp_c"), _mean(hw_b, "gpu_temp_c"), "C")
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
        saved, chart_note = generate_comparison_chart(run_a, run_b, chart_path)
        if saved:
            print(f"\n[Compare] 已生成可视化对比图表: {saved}")
            if chart_note:
                print(f"[Compare] 图表提示: {chart_note}")
        else:
            print("\n[Compare] 文本对比已完成。")
            print(f"[Compare] 未能生成图表：{chart_note or '未知原因'}")
    return 0


def _finite_float_arg(text: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"无效数值: {text}")
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("数值必须有限（不接受 NaN / Inf）")
    return value


def _interval_arg(text: str) -> float:
    value = _finite_float_arg(text)
    if value < 0.05:
        raise argparse.ArgumentTypeError("采样间隔必须 >= 0.05 秒")
    return value


def _max_seconds_arg(text: str) -> float:
    value = _finite_float_arg(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("最大采样秒数必须为正数")
    return value


def _gpu_index_arg(text: str) -> int:
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"无效 GPU 索引: {text}")
    if value < 0:
        raise argparse.ArgumentTypeError("GPU 索引必须 >= 0")
    return value


def main() -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--game-dir",
        default=None,
        help="显式指定游戏根目录（不指定则自动检查本地目录与 Windows 注册表）",
    )
    # Sub-parsers inherit --game-dir too, but must NOT overwrite a value that
    # was already supplied *before* the subcommand with their own default.
    # argparse.SUPPRESS keeps `perf_monitor.py --game-dir X record` intact.
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--game-dir",
        default=argparse.SUPPRESS,
        help="显式指定游戏根目录（可放在子命令前后）",
    )

    common.add_argument("--client", choices=["auto", "cn", "jp"], default="auto", help="客户端区服")
    sub_common.add_argument("--client", choices=["auto", "cn", "jp"], default=argparse.SUPPRESS, help="客户端区服")
    parser = argparse.ArgumentParser(description="AzurOptMod CPU/RAM/GPU 硬件监控与对比工具", parents=[common])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", parents=[sub_common], help="监控所选区服客户端直至退出并保存 CSV + 汇总")
    p_rec.add_argument("--label", default=None, help="自定义标签（默认自动识别当前 Mod 状态）")
    p_rec.add_argument("--interval", type=_interval_arg, default=0.5, help="采样间隔（秒，>=0.05，默认 0.5）")
    p_rec.add_argument("--max-seconds", type=_max_seconds_arg, default=None, help="可选最大采样秒数")
    p_rec.add_argument("--gpu-index", type=_gpu_index_arg, default=None,
                       help="指定 NVIDIA GPU 索引（默认自动选择有游戏进程/主显卡，回退 0）")

    sub.add_parser("list", parents=[sub_common], help="列出已保存的采集记录")

    p_cmp = sub.add_parser("compare", parents=[sub_common], help="对比两次采集记录的 CPU/内存/GPU/FPS 表现")
    p_cmp.add_argument("run_a", nargs="?", default=None, help="基线 run_id 或 profile（默认最新 stock）")
    p_cmp.add_argument("run_b", nargs="?", default=None, help="目标 run_id 或 profile（默认最新 Mod）")
    p_cmp.add_argument("--no-chart", action="store_true", help="不生成 PNG 对比图表")

    args = parser.parse_args()
    if args.cmd == "record":
        game_root, source = mod_tool.resolve_game_root(explicit_dir=args.game_dir, allow_interactive=False, client=args.client)
        mod_tool.configure_game_root(game_root, source, client=args.client)
        global GAME_ROOT, MJLOG_DIR
        GAME_ROOT = game_root
        MJLOG_DIR = GAME_ROOT / "PersistentDataPath" / "Log"
        print(f"[GameDir] 已定位游戏目录: {GAME_ROOT} ({source})")
    if args.cmd == "record":
        return cmd_record(
            args.label,
            args.interval,
            args.max_seconds,
            game_root=game_root,
            gpu_index=args.gpu_index,
        )
    if args.cmd == "list":
        return cmd_list()
    if args.cmd == "compare":
        return cmd_compare(args.run_a, args.run_b, make_chart=not args.no_chart)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
