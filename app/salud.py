"""Salud del procesamiento: memoria y CPU del aplicativo y de la máquina, sin programas aparte (solo Python estándar;
usa psutil si ya está instalado). Un muestreador liviano guarda las últimas muestras para ver la tendencia."""
import ctypes
import os
import sys
import threading
import time
from collections import deque

MB = 1024 * 1024
_t0 = time.time()


def _psutil():
    try:
        import psutil
        return psutil
    except Exception:
        return None


def memoria_proceso():
    """(uso actual MB, pico MB) del proceso del aplicativo (incluye los modelos cargados)."""
    ps = _psutil()
    if ps:
        p = ps.Process()
        mi = p.memory_info()
        return mi.rss / MB, (getattr(mi, "peak_wset", None) or mi.rss) / MB
    if sys.platform == "win32":
        class PMC(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = PMC(); c.cb = ctypes.sizeof(PMC)
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PMC), ctypes.c_ulong]
        if ctypes.windll.psapi.GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(c), c.cb):
            return c.WorkingSetSize / MB, c.PeakWorkingSetSize / MB
        return 0.0, 0.0
    try:  # Linux
        vals = {}
        for line in open("/proc/self/status"):
            if line.startswith(("VmRSS", "VmHWM")):
                vals[line.split(":")[0]] = int(line.split()[1]) / 1024
        return vals.get("VmRSS", 0.0), vals.get("VmHWM", 0.0)
    except OSError:
        try:  # macOS / BSD
            import resource
            r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            r = r / MB if sys.platform == "darwin" else r / 1024
            return r, r
        except Exception:
            return 0.0, 0.0


def memoria_sistema():
    """(total MB, disponible MB) de la máquina."""
    ps = _psutil()
    if ps:
        m = ps.virtual_memory()
        return m.total / MB, m.available / MB
    if sys.platform == "win32":
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS(); m.dwLength = ctypes.sizeof(MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullTotalPhys / MB, m.ullAvailPhys / MB
        return 0.0, 0.0
    try:
        info = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo") if l.split(":")[0] in ("MemTotal", "MemAvailable")}
        return info["MemTotal"] / 1024, info["MemAvailable"] / 1024
    except (OSError, KeyError):
        return 0.0, 0.0


class Muestreador:
    def __init__(self, cada=2.0, n=180):
        self.cada, self.muestras, self._hilo, self._lock = cada, deque(maxlen=n), None, threading.Lock()
        self._cpu = (time.perf_counter(), time.process_time())

    def _tomar(self):
        ahora, cpu = time.perf_counter(), time.process_time()
        dt = max(1e-6, ahora - self._cpu[0])
        pct = 100 * (cpu - self._cpu[1]) / dt / (os.cpu_count() or 1)   # % de la capacidad total de la máquina que usa el aplicativo
        self._cpu = (ahora, cpu)
        rss, pico = memoria_proceso()
        total, libre = memoria_sistema()
        m = {"t": time.time(), "ram_mb": round(rss, 1), "pico_mb": round(pico, 1), "cpu_pct": round(max(0.0, min(100.0, pct)), 1),
             "sistema_total_mb": round(total), "sistema_libre_mb": round(libre)}
        self.muestras.append(m)
        return m

    def _bucle(self):
        while True:
            time.sleep(self.cada)
            try:
                self._tomar()
            except Exception:
                pass

    def iniciar(self):
        with self._lock:
            if self._hilo is None:
                self._tomar()
                self._hilo = threading.Thread(target=self._bucle, daemon=True, name="salud")
                self._hilo.start()

    def serie(self):
        self.iniciar()
        return list(self.muestras)


MUESTREO = Muestreador()


def nivel(usada_pct, libre_mb):
    """Semáforo de la máquina: la memoria libre importa más que el porcentaje en equipos grandes."""
    if usada_pct >= 92 or libre_mb < 500:
        return "critico"
    if usada_pct >= 80 or libre_mb < 1500:
        return "alto"
    return "bien"


def ram_mb():
    return round(memoria_proceso()[0])


def snapshot(extra=None):
    serie = MUESTREO.serie()
    ult = serie[-1] if serie else MUESTREO._tomar()
    total, libre = ult["sistema_total_mb"], ult["sistema_libre_mb"]
    usada_pct = round(100 * (1 - libre / total), 1) if total else 0.0
    sem = nivel(usada_pct, libre)
    consejos = []
    if sem != "bien":
        consejos.append("La máquina tiene poca memoria libre: cierra otros programas o procesa por lotes más pequeños.")
    if len(serie) > 10 and serie[-1]["ram_mb"] > 1.5 * min(m["ram_mb"] for m in serie[-60:]) and serie[-1]["ram_mb"] > 1500:
        consejos.append("El aplicativo crece rápido en memoria: si sigue subiendo al terminar el procesamiento, reinícialo.")
    return {"ahora": ult, "serie": serie, "sistema_usada_pct": usada_pct, "nivel": sem, "consejos": consejos,
            "cpus": os.cpu_count() or 1, "hilos": threading.active_count(), "encendido_s": round(time.time() - _t0), **(extra or {})}
