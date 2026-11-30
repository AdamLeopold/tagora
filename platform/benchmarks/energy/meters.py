"""Energy counters for E2.

CPU: Intel RAPL package energy. On native Linux it is read from
/sys/class/powercap; under WSL2 the guest has no RAPL, so it is read on the
Windows host through the "Energy Meter" performance counter (picowatt-hours),
via one long-lived powershell.exe so each read costs milliseconds.

GPU: NVIDIA board energy from NVML (nvmlDeviceGetTotalEnergyConsumption, mJ),
loaded with ctypes so no extra dependency is needed.

Both counters are cumulative, so the energy of a window is an exact
difference; only the subtraction of the idle baseline carries noise.
"""

from __future__ import annotations

import ctypes
import shutil
import socket
import subprocess
import time
from pathlib import Path

PWH_PER_J = 1e12 / 3600  # picowatt-hours per joule
WIN_COUNTER = "New-Object System.Diagnostics.PerformanceCounter('Energy Meter','Energy','rapl_package0_pkg', $true)"


class CpuMeter:
    """Cumulative CPU package energy in joules."""

    def __init__(self, bridge_port: int = 8790, bridge_wait: float = 120) -> None:
        self._linux = None
        for p in sorted(Path("/sys/class/powercap").glob("intel-rapl:*/energy_uj")):
            if p.parent.name.count(":") == 1:  # package domain, not a sub-zone
                try:
                    p.read_text()
                    self._linux = p
                    break
                except OSError:
                    pass
        self._ps = None
        self._wrap = None
        self._last_uj = None
        if self._linux is not None:
            self.source = f"linux-rapl:{self._linux}"
            self._wrap = float((self._linux.parent / "max_energy_range_uj").read_text())
            return
        self._sock = None
        ps = shutil.which("powershell.exe")
        if ps and _readable(ps):
            self._ps = subprocess.Popen(
                [ps, "-NoProfile", "-NonInteractive", "-Command", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            self._send(f"$pc = {WIN_COUNTER}")
            self.source = "windows-energy-meter:rapl_package0_pkg (interop)"
        else:
            # WSL without working interop: the host runs bridge.ps1, which connects
            # here through WSL's localhost forwarding and answers each read.
            srv = socket.create_server(("127.0.0.1", bridge_port))
            srv.settimeout(bridge_wait)
            print(f"[energy] waiting for the Windows bridge on 127.0.0.1:{bridge_port} (run benchmarks/energy/bridge.ps1)", flush=True)
            self._sock, _ = srv.accept()
            srv.close()
            self._sock.settimeout(10)
            self._rf = self._sock.makefile("r")
            self.source = "windows-energy-meter:rapl_package0_pkg (tcp bridge)"
        self.read()  # first read warms the counter

    def _send(self, line: str) -> None:
        assert self._ps and self._ps.stdin
        self._ps.stdin.write(line + "\n")
        self._ps.stdin.flush()

    def read(self) -> float:
        if self._linux is not None:
            uj = float(self._linux.read_text())
            if self._last_uj is not None and uj < self._last_uj:
                uj += self._wrap  # counter wrapped once; windows here are seconds long
            self._last_uj = uj
            return uj / 1e6
        if self._sock is not None:
            self._sock.sendall(b"r\n")
            return int(self._rf.readline().strip()) / PWH_PER_J
        self._send("[Console]::Out.WriteLine($pc.RawValue); [Console]::Out.Flush()")
        assert self._ps and self._ps.stdout
        return int(self._ps.stdout.readline().strip()) / PWH_PER_J

    def close(self) -> None:
        if self._ps:
            self._ps.stdin.close()
            self._ps.wait(timeout=5)
        if self._sock is not None:
            self._sock.sendall(b"q\n")
            self._sock.close()


def _readable(path: str) -> bool:
    try:
        return Path(path).exists()
    except OSError:  # WSL drvfs mount broken
        return False


class _Proc(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_uint), ("usedGpuMemory", ctypes.c_ulonglong),
                ("gpuInstanceId", ctypes.c_uint), ("computeInstanceId", ctypes.c_uint)]


class GpuMeter:
    """Cumulative GPU board energy in joules, plus who else is on the GPU."""

    def __init__(self, index: int = 0) -> None:
        lib = None
        for name in ("libnvidia-ml.so.1", "/usr/lib/wsl/lib/libnvidia-ml.so.1", "nvml.dll"):
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError:
                continue
        if lib is None:
            raise RuntimeError("NVML not found")
        self._lib = lib
        self._check(lib.nvmlInit_v2())
        self._h = ctypes.c_void_p()
        self._check(lib.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(self._h)))
        name = ctypes.create_string_buffer(96)
        self._check(lib.nvmlDeviceGetName(self._h, name, 96))
        self.name = name.value.decode()
        self.source = f"nvml:{self.name}"

    @staticmethod
    def _check(rc: int) -> None:
        if rc != 0:
            raise RuntimeError(f"NVML error {rc}")

    def read(self) -> float:
        mj = ctypes.c_ulonglong()
        self._check(self._lib.nvmlDeviceGetTotalEnergyConsumption(self._h, ctypes.byref(mj)))
        return mj.value / 1000.0

    def power_w(self) -> float:
        mw = ctypes.c_uint()
        self._check(self._lib.nvmlDeviceGetPowerUsage(self._h, ctypes.byref(mw)))
        return mw.value / 1000.0

    def utilization(self) -> int:
        class U(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        u = U()
        self._check(self._lib.nvmlDeviceGetUtilizationRates(self._h, ctypes.byref(u)))
        return u.gpu

    def memory_used_mib(self) -> float:
        class M(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]

        m = M()
        self._check(self._lib.nvmlDeviceGetMemoryInfo(self._h, ctypes.byref(m)))
        return m.used / 2**20


def window(meter, seconds: float) -> tuple[float, float]:
    """Energy (J) and exact duration (s) of an idle window."""
    e0, t0 = meter.read(), time.perf_counter()
    time.sleep(seconds)
    e1, t1 = meter.read(), time.perf_counter()
    return e1 - e0, t1 - t0
