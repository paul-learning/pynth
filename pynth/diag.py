"""Diagnose: Woran liegt es, wenn die Web-UI hinterherhinkt?

Misst alle 2 s und haelt das Ergebnis fuer /api/diag, die Statuszeile und das Log bereit:
  - CPU von pynth (alle Threads) und vom ganzen Pi, Temperatur, Takt, Drosselung
  - Audio-Last: Mittel und Spitze (Anteil der Blockzeit, ueber 100 % = Aussetzer)
  - Python-Verzoegerung: wie lange ein Python-Thread warten muss, bis er wieder dran ist.
    Hoch = Audio-Thread und Web-Server streiten um den GIL bzw. die CPU ist voll -> die
    Web-UI antwortet spaet, obwohl der Browser nichts falsch macht.
  - offene Live-Verbindungen (jeder offene Browser-Tab haelt eine)

Ins Log (journalctl -u pynth) kommt jede Minute eine Zeile "Diagnose: ..." und sofort
eine Warnung, wenn die Python-Verzoegerung ueber LAG_WARN_MS steigt.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("pynth.diag")

PROBE_S = 0.02          # so lange schlaeft der Mess-Thread, Verspaetung = Verzoegerung
WINDOW_S = 2.0          # Messfenster
LOG_EVERY_S = 60.0
LAG_WARN_MS = 100.0
WARN_GAP_S = 10.0

THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")
FREQ = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
FREQ_MAX = Path("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
THROTTLED = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")
VCGENCMD_EVERY_S = 10.0     # Ersatz, wenn die sysfs-Datei fehlt (aeltere Kernel)
# vcgencmd braucht /dev/vcio (Gruppe video). Ohne das Recht bleibt der Spannungsfuehler des Kernels
# (hwmon "rpi_volt", fuer alle lesbar): er meldet nur "jetzt", "seit dem Booten" merkt sich pynth
# dann selbst (seit dem Start von pynth).
HWMON = Path("/sys/class/hwmon")

# Bits von get_throttled (Raspberry-Pi-Firmware): jetzt | seit dem Booten
UNDERVOLT, CAPPED, THROTTLED_NOW, SOFT_TEMP = 0x1, 0x2, 0x4, 0x8
SINCE_BOOT = 16


def power_flags(v: int) -> dict:
    """get_throttled-Wert -> Unterspannung/Drosselung jetzt und seit dem Booten."""
    slow = CAPPED | THROTTLED_NOW | SOFT_TEMP
    return {"undervolt": bool(v & UNDERVOLT), "throttled": bool(v & slow),
            "undervolt_ever": bool(v & (UNDERVOLT << SINCE_BOOT)),
            "throttled_ever": bool(v & (slow << SINCE_BOOT))}


def _vcgencmd_throttled() -> int | None:
    import subprocess
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout
        return int(out.strip().split("=")[1], 16)          # "throttled=0x50005"
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def _rpi_volt_alarm() -> Path | None:
    """Datei in0_lcrit_alarm des Spannungsfuehlers (1 = Unterspannung jetzt) oder None."""
    try:
        for d in sorted(HWMON.iterdir()):
            if _read(d / "name") == "rpi_volt" and (d / "in0_lcrit_alarm").exists():
                return d / "in0_lcrit_alarm"
    except OSError:
        pass
    return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _proc_stat() -> tuple[float, float] | None:
    """(beschaeftigt, gesamt) in Ticks ueber alle Kerne."""
    try:
        with open("/proc/stat") as f:
            vals = [float(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0.0)
    return sum(vals) - idle, sum(vals)


class Diag:
    def __init__(self, engine, subscribers=lambda: 0):
        self.engine = engine
        self.subscribers = subscribers
        self.ncpu = os.cpu_count() or 1
        self.snap: dict = {}
        self._lag_max = 0.0
        self._lag_sum = 0.0
        self._lag_n = 0
        self._last_warn = 0.0
        self._power: int | None = None
        self._power_t = -1e9
        self._power_warned = False
        self._volt_alarm: Path | None | bool = False     # False = noch nicht gesucht
        self._undervolt_seen = False
        self._lock = threading.Lock()
        threading.Thread(target=self._probe, name="diag-probe", daemon=True).start()
        threading.Thread(target=self._collect, name="diag", daemon=True).start()

    def _probe(self):
        while True:
            t = time.perf_counter()
            time.sleep(PROBE_S)
            lag = max(0.0, time.perf_counter() - t - PROBE_S)
            with self._lock:
                self._lag_max = max(self._lag_max, lag)
                self._lag_sum += lag
                self._lag_n += 1

    def _collect(self):
        t_prev, cpu_prev, sys_prev = time.monotonic(), os.times(), _proc_stat()
        last_log = time.monotonic()
        while True:
            time.sleep(WINDOW_S)
            now, cpu, st = time.monotonic(), os.times(), _proc_stat()
            dt = max(1e-6, now - t_prev)
            with self._lock:
                lag_max, lag_avg = self._lag_max, self._lag_sum / max(1, self._lag_n)
                self._lag_max = self._lag_sum = 0.0
                self._lag_n = 0
            es = self.engine.stats
            load_max, es["load_max"] = es.get("load_max", 0.0), 0.0
            snap = {
                "cpu_pynth": round(((cpu.user - cpu_prev.user) + (cpu.system - cpu_prev.system)) / dt * 100),
                "cpu_cores": self.ncpu,
                "audio_load": round(es["load"] * 100),
                "audio_peak": round(load_max * 100),
                "underruns": es["underruns"],
                "lag_ms": round(lag_avg * 1000, 1),
                "lag_max_ms": round(lag_max * 1000, 1),
                "clients": self.subscribers(),
                "threads": threading.active_count(),
            }
            if st and sys_prev and st[1] > sys_prev[1]:
                snap["cpu_total"] = round((st[0] - sys_prev[0]) / (st[1] - sys_prev[1]) * 100)
            temp = _read(THERMAL)
            if temp and temp.lstrip("-").isdigit():
                snap["temp_c"] = round(int(temp) / 1000, 1)
            freq = _read(FREQ)
            if freq and freq.isdigit():
                snap["mhz"] = int(freq) // 1000
            fmax = _read(FREQ_MAX)
            if fmax and fmax.isdigit():
                snap["mhz_max"] = int(fmax) // 1000
            v = self._power_state(now)
            if v is not None:
                snap.update(power_flags(v))
                if snap["undervolt_ever"] and not self._power_warned:
                    self._power_warned = True
                    log.warning("Unterspannung seit dem Booten (get_throttled=0x%x): Netzteil/Powerbank zu "
                                "schwach. Der Pi taktet dann herunter, das kann Aussetzer machen.", v)
            self.snap = snap
            t_prev, cpu_prev, sys_prev = now, cpu, st

            if lag_max * 1000 > LAG_WARN_MS and now - self._last_warn > WARN_GAP_S:
                self._last_warn = now
                log.warning("Web-UI langsam: Python-Thread %.0f ms verspaetet. %s", lag_max * 1000, self.text())
            if now - last_log >= LOG_EVERY_S:
                last_log = now
                log.info("Diagnose: %s", self.text())

    def _power_state(self, now: float) -> int | None:
        thr = _read(THROTTLED)
        if thr:
            try:
                return int(thr, 16)
            except ValueError:
                pass
        if now - self._power_t >= VCGENCMD_EVERY_S:      # Programmstart kostet: nicht alle 2 s
            self._power_t = now
            self._power = _vcgencmd_throttled()
        if self._power is not None:
            return self._power
        return self._hwmon_state()

    def _hwmon_state(self) -> int | None:
        """Ersatz ohne vcgencmd-Recht: Unterspannung jetzt vom Kernel-Fuehler, "seit dem Booten"
        = seit dem Start von pynth gesehen. Drosselung ist so nicht lesbar."""
        if self._volt_alarm is False:
            self._volt_alarm = _rpi_volt_alarm()
        if self._volt_alarm is None:
            return None
        now = _read(self._volt_alarm)
        if now not in ("0", "1"):
            return None
        if now == "1":
            self._undervolt_seen = True
        return (UNDERVOLT if now == "1" else 0) | ((UNDERVOLT << SINCE_BOOT) if self._undervolt_seen else 0)

    def text(self) -> str:
        s = self.snap
        if not s:
            return "noch keine Messung"
        parts = [f"CPU pynth {s['cpu_pynth']}% (von {s['cpu_cores'] * 100}%)"]
        if "cpu_total" in s:
            parts.append(f"Pi gesamt {s['cpu_total']}%")
        parts.append(f"Audio-Last {s['audio_load']}% (Spitze {s['audio_peak']}%)")
        parts.append(f"Underruns {s['underruns']}")
        parts.append(f"Python-Verzoegerung {s['lag_ms']} ms (max {s['lag_max_ms']} ms)")
        if "temp_c" in s:
            parts.append(f"{s['temp_c']} °C")
        if "mhz" in s:
            parts.append(f"{s['mhz']} MHz")
        if s.get("throttled"):
            parts.append("GEDROSSELT")
        elif s.get("throttled_ever"):
            parts.append("war gedrosselt")
        if s.get("undervolt"):
            parts.append("UNTERSPANNUNG")
        elif s.get("undervolt_ever"):
            parts.append("hatte Unterspannung")
        parts.append(f"Browser-Verbindungen {s['clients']}")
        return ", ".join(parts)
