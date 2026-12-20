"""Agilent 34401A / Fluke 8845A DMM driver with realistic simulation mode."""

from __future__ import annotations

import logging
import math
import random
from typing import Callable, Optional

try:
    import pyvisa
except ImportError:  # pragma: no cover
    pyvisa = None

logging.getLogger(__name__).addHandler(logging.NullHandler())

# Realistic baseline curves derived from station calibration samples
_SIM_ZENER_VOLTS = {
    6: 8.200,
    5: 7.500,
    4: 6.200,
    3: 5.100,
    2: 4.700,
    1: 4.100,
}


class DMMDriver:
    """Controls Agilent/HP 34401A (and Fluke 8845A manual mode) over VISA/GPIB."""

    def __init__(
        self,
        address: str = "GPIB0::23::INSTR",
        model: str = "34401A",
        simulate: bool = True,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.address = address
        self.model = model
        self.simulate = simulate
        self.log_cb = log_cb
        self._rm = None
        self._inst = None
        self._null_offset = 0.0
        self._null_active = False
        self._logger = logging.getLogger(__name__)

    def _log(self, msg: str) -> None:
        self._logger.info(msg)
        if self.log_cb:
            self.log_cb(msg)

    def _parse_numeric(self, raw: str, context: str) -> float:
        text = str(raw).strip()
        if text.upper() in {"OL", "+OL", "-OL"}:
            raise RuntimeError(f"{context}: invalid overload reading {raw!r}")
        try:
            value = float(text)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"{context}: could not parse numeric reading {raw!r}: {exc}") from exc
        if not math.isfinite(value):
            raise RuntimeError(f"{context}: non-finite numeric reading {raw!r}")
        return value

    def connect(self) -> str:
        if self.simulate:
            idn = f"HEWLETT-PACKARD,{self.model},0,11-5-2 (SIM)"
            self._log(f"DMM [{self.address}] CONNECTED -> {idn}")
            return idn
        if pyvisa is None:
            raise RuntimeError("pyvisa is not installed. Install pyvisa or enable SIMULATE mode.")
        self.close()
        try:
            self._rm = pyvisa.ResourceManager()
            self._inst = self._rm.open_resource(self.address)
            self._inst.timeout = 10000
            idn = self._inst.query("*IDN?").strip()
        except Exception:
            try:
                self.close()
            except Exception:
                pass
            raise
        self._log(f"DMM [{self.address}] CONNECTED -> {idn}")
        return idn

    def close(self) -> None:
        try:
            if self._inst is not None:
                self._inst.close()
        finally:
            self._inst = None
            try:
                if self._rm is not None:
                    self._rm.close()
            finally:
                self._rm = None

    def write(self, cmd: str) -> None:
        self._log(f"TX DMM: {cmd}")
        if self.simulate:
            return
        if self._inst is None:
            self.connect()
        self._inst.write(cmd)

    def query(self, cmd: str) -> str:
        self._log(f"TX DMM: {cmd}")
        if self.simulate:
            return "0.0"
        if self._inst is None:
            self.connect()
        resp = self._inst.query(cmd).strip()
        self._log(f"RX DMM: {resp}")
        return resp

    def configure_resistance(self, wire_mode: str = "4W") -> None:
        """Configure DMM for 4-wire or 2-wire resistance measurement."""
        self._null_active = False
        if self.model == "34401A":
            if wire_mode == "4W":
                self.write("CONF:FRES 100,0.0001")
            else:
                self.write("CONF:RES 100,0.0001")
        else:
            self._log(f"DMM ({self.model}): Operator set {wire_mode} mode manually.")

    def perform_2w_null(self) -> float:
        """Configure 2W resistance, measure shorted probe resistance, and apply 34401A NULL offset."""
        if self.simulate:
            self.configure_resistance("2W")
            offset = round(random.uniform(0.08, 0.14), 4)
            self._null_offset = offset
            self._null_active = True
            self._log(f"DMM 2W NULL (SIM) -> offset = {offset:.4f} Ohm")
            return offset
        if self.model == "34401A":
            self.configure_resistance("2W")
            offset = self._parse_numeric(self.query("READ?"), "DMM 2W NULL READ?")
            self.write("CALC:FUNC NULL")
            self.write("CALC:STAT ON")
            self.write(f"CALC:NULL:OFFS {offset:.6f}")
            self._null_offset = offset
            self._null_active = True
            return offset
        return 0.0

    def configure_dc_voltage(self) -> None:
        self._null_active = False
        self._null_offset = 0.0
        if self.model == "34401A":
            self.write("CONF:VOLT:DC 10,0.0001")

    def read_resistance(self, sim_position: int = 0, bank: str = "R9") -> float:
        if self.simulate:
            base_offset = 0.235 if bank == "R11" else 0.242
            # 6-bit binary weighted 0.5 Ohm ladder + tiny realistic tolerance/noise
            nominal = base_offset + sim_position * 0.495
            jitter = random.uniform(-0.008, 0.008)
            val = max(0.01, round(nominal + jitter, 3))
            return val
        raw = self.query("READ?")
        return self._parse_numeric(raw, "DMM resistance READ?")

    def read_dc_voltage(self, sim_zener_idx: int = 1) -> float:
        if self.simulate:
            base = _SIM_ZENER_VOLTS.get(sim_zener_idx, 5.0)
            val = round(base + random.uniform(-0.025, 0.025), 6)
            return val
        raw = self.query("MEAS:VOLT:DC?")
        return self._parse_numeric(raw, "DMM DC voltage MEAS:VOLT:DC?")

    def to_local(self) -> None:
        if self.model == "34401A":
            self.write("SYST:LOC")
