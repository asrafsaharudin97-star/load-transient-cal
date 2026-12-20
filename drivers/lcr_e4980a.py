"""Keysight / Agilent E4980A Precision LCR Meter driver with status validation and simulation."""

from __future__ import annotations

import logging
import random
from typing import Callable, Optional, Tuple

try:
    import pyvisa
except ImportError:  # pragma: no cover
    pyvisa = None

logging.getLogger(__name__).addHandler(logging.NullHandler())


class LCRE4980A:
    """Controls Keysight/Agilent E4980A for C11 capacitance (uF) and L11 inductance (uH)."""

    def __init__(
        self,
        address: str = "GPIB0::17::INSTR",
        c11_freq_hz: float = 1000.0,
        l11_freq_hz: float = 10000.0,
        level_v: float = 1.0,
        simulate: bool = True,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.address = address
        self.c11_freq_hz = float(c11_freq_hz)
        self.l11_freq_hz = float(l11_freq_hz)
        self.level_v = float(level_v)
        self.simulate = simulate
        self.log_cb = log_cb
        self._rm = None
        self._inst = None
        self._logger = logging.getLogger(__name__)

    def _log(self, msg: str) -> None:
        self._logger.info(msg)
        if self.log_cb:
            self.log_cb(msg)

    def connect(self) -> str:
        if self.simulate:
            idn = "Keysight Technologies,E4980A,MY00000000,B.07.05 (SIM)"
            self._log(f"E4980A [{self.address}] CONNECTED -> {idn}")
            return idn
        if pyvisa is None:
            raise RuntimeError("pyvisa is not installed. Install pyvisa or enable SIMULATE mode.")
        self.close()
        self._rm = pyvisa.ResourceManager()
        self._inst = self._rm.open_resource(self.address)
        self._inst.timeout = 10000
        idn = self._inst.query("*IDN?").strip()
        if "4980" not in idn.upper():
            self._log(f"WARNING: Unexpected LCR *IDN? response: {idn}")
        self._log(f"E4980A [{self.address}] CONNECTED -> {idn}")
        return idn

    def close(self) -> None:
        if self._inst is not None:
            try:
                self._inst.close()
            finally:
                self._inst = None

    def write(self, cmd: str) -> None:
        self._log(f"TX E4980A: {cmd}")
        if self.simulate:
            return
        if self._inst is None:
            self.connect()
        self._inst.write(cmd)

    def query(self, cmd: str) -> str:
        self._log(f"TX E4980A: {cmd}")
        if self.simulate:
            return "0,0,0"
        if self._inst is None:
            self.connect()
        resp = self._inst.query(cmd).strip()
        self._log(f"RX E4980A: {resp}")
        return resp

    def configure_capacitance(self) -> None:
        """Configure E4980A for C11 (uF) with internal DC bias forced OFF."""
        self.write(":BIAS:STAT OFF")
        self.write(":FUNC:IMP CPD")
        self.write(f":FREQ {self.c11_freq_hz:.1f}")
        self.write(f":VOLT:LEV {self.level_v:.3f}")
        self.write(":APER MED,4")
        self.write(":INIT:CONT OFF")
        self.write(":TRIG:SOUR BUS")

    def configure_inductance(self) -> None:
        """Configure E4980A for L11 (uH) with internal DC bias forced OFF."""
        self.write(":BIAS:STAT OFF")
        self.write(":FUNC:IMP LSQ")
        self.write(f":FREQ {self.l11_freq_hz:.1f}")
        self.write(f":VOLT:LEV {self.level_v:.3f}")
        self.write(":APER MED,4")
        self.write(":INIT:CONT OFF")
        self.write(":TRIG:SOUR BUS")

    def measure_primary(self, unit_scale: float = 1e6, sim_nominal: float = 1.5, sim_status: int = 0) -> Tuple[float, int]:
        """Trigger single measurement and parse `:FETC?` -> (scaled_value, status_code).

        E4980A `:FETC?` returns `<primary>,<secondary>,<status>` where status == 0 means normal.
        """
        if self.simulate:
            val = round(sim_nominal * (1.0 + random.uniform(-0.015, 0.015)), 4)
            return val, sim_status

        self.write(":INIT")
        self.write(":TRIG:IMM")
        raw = self.query(":FETC?")
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) < 3:
            raise RuntimeError(f"Malformed E4980A :FETC? response: {raw}")
        primary_si = float(parts[0])
        status = int(float(parts[2]))
        return round(primary_si * unit_scale, 4), status
