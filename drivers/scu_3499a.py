"""HP / Agilent 3499A Switch Control Unit (SCU) driver with mutual-exclusion & safe reset."""

from __future__ import annotations

import logging
from typing import Callable, List, Optional

try:
    import pyvisa
except ImportError:  # pragma: no cover
    pyvisa = None

logging.getLogger(__name__).addHandler(logging.NullHandler())


class SCU3499A:
    """Controls HP 3499A digital I/O ports (R9, R11, Z11) and relay banks (C11, L11)."""

    def __init__(
        self,
        address: str = "GPIB0::9::INSTR",
        ports: Optional[dict] = None,
        r11_switch_cfg: Optional[dict] = None,
        zener_cfg: Optional[dict] = None,
        relays_cfg: Optional[dict] = None,
        simulate: bool = True,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.address = address
        self.ports = ports or {"r9": 400, "r11": 401, "z11": 402}
        self.r11_switch_cfg = r11_switch_cfg or {"engage_cmd": "", "disengage_cmd": ""}
        self.zener_cfg = zener_cfg or {"bias_mask": 128, "invert_bits": False, "sw10_on_cmd": "", "sw10_off_cmd": ""}
        self.relays_cfg = relays_cfg or {
            "c11": {
                "1.5": "ROUT:OPEN (@208,209); ROUT:CLOS (@210)",
                "3.0": "ROUT:OPEN (@208,210); ROUT:CLOS (@209)",
                "4.5": "ROUT:OPEN (@209,210); ROUT:CLOS (@208)",
                "OPEN": "ROUT:OPEN (@208,209,210)",
            },
            "l11": {
                "56": "ROUT:OPEN (@201,202); ROUT:CLOS (@200)",
                "100": "ROUT:OPEN (@200,202); ROUT:CLOS (@201)",
                "220": "ROUT:OPEN (@200,201); ROUT:CLOS (@202)",
                "OPEN": "ROUT:OPEN (@200,201,202)",
            },
        }
        self.simulate = simulate
        self.log_cb = log_cb
        self._rm = None
        self._inst = None
        self._sim_state: dict[str, object] = {
            "r9": 255,
            "r11": 255,
            "z11": 0,
            "c11": "OPEN",
            "l11": "OPEN",
        }
        self._logger = logging.getLogger(__name__)

    def _log(self, msg: str) -> None:
        self._logger.info(msg)
        if self.log_cb:
            self.log_cb(msg)

    def connect(self) -> str:
        if self.simulate:
            idn = "HEWLETT-PACKARD,3499A,0,A.02.01 (SIM)"
            self._log(f"3499A [{self.address}] CONNECTED -> {idn}")
            return idn
        if pyvisa is None:
            raise RuntimeError("pyvisa is not installed. Install pyvisa or enable SIMULATE mode.")
        self.close()
        try:
            self._rm = pyvisa.ResourceManager()
            self._inst = self._rm.open_resource(self.address)
            self._inst.timeout = 5000
            idn = self._inst.query("*IDN?").strip()
        except Exception:
            try:
                self.close()
            except Exception:
                pass
            raise
        self._log(f"3499A [{self.address}] CONNECTED -> {idn}")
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
        if not cmd:
            return
        self._log(f"TX 3499A: {cmd}")
        if self.simulate:
            return
        if self._inst is None:
            self.connect()
        self._inst.write(cmd)

    def set_r9(self, position: int) -> None:
        """Set R9 permanent load position (0..63 active, >=64 standby, 255 all off)."""
        if not (0 <= position <= 255):
            raise ValueError(f"Invalid R9 position: {position}")
        port = int(self.ports["r9"])
        self._sim_state["r9"] = position
        self.write(f"SOUR:DIG:DATA:BYTE {port},{position}")

    def set_r11(self, position: int) -> None:
        """Set R11 switched load position (0..63 active, >=64 standby, 255 all off)."""
        if not (0 <= position <= 255):
            raise ValueError(f"Invalid R11 position: {position}")
        port = int(self.ports["r11"])
        self._sim_state["r11"] = position
        self.write(f"SOUR:DIG:DATA:BYTE {port},{position}")

    def engage_r11_switch(self) -> None:
        cmd = self.r11_switch_cfg.get("engage_cmd", "")
        if cmd:
            self.write(cmd)

    def disengage_r11_switch(self) -> None:
        cmd = self.r11_switch_cfg.get("disengage_cmd", "")
        if cmd:
            self.write(cmd)

    def set_zener_biased(self, zener_num: int) -> None:
        """Set Z11 Zener stage (1..6 active with bias, 0 = open/off)."""
        if not (0 <= zener_num <= 6):
            raise ValueError(f"Invalid Z11 zener_num: {zener_num} (expected 0..6)")
        port = int(self.ports["z11"])
        self._sim_state["z11"] = zener_num
        if zener_num == 0:
            self.write(f"SOUR:DIG:DATA:BYTE {port},0")
            sw10_off = self.zener_cfg.get("sw10_off_cmd", "")
            if sw10_off:
                self.write(sw10_off)
            return

        bias_mask = int(self.zener_cfg.get("bias_mask", 128))
        bit = 1 << (zener_num - 1)
        val = bias_mask | bit
        if self.zener_cfg.get("invert_bits", False):
            val = 255 - val
        self.write(f"SOUR:DIG:DATA:BYTE {port},{val}")
        sw10_on = self.zener_cfg.get("sw10_on_cmd", "")
        if sw10_on:
            self.write(sw10_on)

    def select_c11(self, value_key: str) -> None:
        """Select C11 capacitor bank ('1.5', '3.0', '4.5', or 'OPEN') using Break-Before-Make."""
        cmd_map = self.relays_cfg["c11"]
        if value_key not in cmd_map:
            raise ValueError(f"Unsupported C11 selection: {value_key}")
        self._sim_state["c11"] = value_key
        self.write(cmd_map[value_key])

    def select_l11(self, value_key: str) -> None:
        """Select L11 inductor bank ('56', '100', '220', or 'OPEN') using Break-Before-Make."""
        cmd_map = self.relays_cfg["l11"]
        if value_key not in cmd_map:
            raise ValueError(f"Unsupported L11 selection: {value_key}")
        self._sim_state["l11"] = value_key
        self.write(cmd_map[value_key])

    def safe_reset_all(self) -> List[str]:
        """Mandatory failsafe: turn ALL resistor, zener, C11, and L11 relays OFF."""
        self._log("SAFE RESET -> R9=255, R11=255, Z11=0, C11=OPEN, L11=OPEN")
        steps = [
            ("set_r9(255)", lambda: self.set_r9(255)),
            ("set_r11(255)", lambda: self.set_r11(255)),
            ("disengage_r11_switch()", self.disengage_r11_switch),
            ("set_zener_biased(0)", lambda: self.set_zener_biased(0)),
            ("select_c11('OPEN')", lambda: self.select_c11("OPEN")),
            ("select_l11('OPEN')", lambda: self.select_l11("OPEN")),
        ]
        if not self.simulate and self._inst is None:
            try:
                self.connect()
            except Exception as exc:
                self._logger.error("SAFE RESET connection failed: %s", exc)
                self._log(f"SAFE RESET WARNING (connect): {exc}")
                return [desc for desc, _ in steps]
        failed: List[str] = []
        for index, (desc, fn) in enumerate(steps):
            try:
                fn()
            except Exception as exc:
                self._logger.error("SAFE RESET step %s failed: %s", desc, exc)
                self._log(f"SAFE RESET WARNING ({desc}): {exc}")
                failed.append(desc)
                if not self.simulate and self._inst is None:
                    for remaining_desc, _ in steps[index + 1:]:
                        failed.append(remaining_desc)
                    self._log("SAFE RESET aborted: SCU disconnected; remaining steps skipped.")
                    break
        return failed
