"""macOS: open a USB-Serial-JTAG port without passing through DTR=0/RTS=1 (chip reset).

pyserial's POSIX open() drops DTR before RTS. From the (1,1) the kernel sets on open,
that passes through DTR=0/RTS=1, which resets an ESP32-C5 and hangs a running C5VRX
image in ROM (Twotoz/C5VRX issue 298). Here RTS is written first, then DTR.

    python quiet_serial.py TOOL.py [args...]   # run a C5VRX tool with the patched open
"""
import runpy
import sys

from serial import serialposix

_S = serialposix.Serial
_open, _dtr, _rts = _S.open, _S._update_dtr_state, _S._update_rts_state


def _quiet_open(self):
    _S._update_dtr_state = lambda s: None
    _S._update_rts_state = lambda s: None
    try:
        _open(self)
    finally:
        _S._update_dtr_state, _S._update_rts_state = _dtr, _rts
    self._update_rts_state()
    self._update_dtr_state()


_S.open = _quiet_open

if __name__ == '__main__':
    sys.argv = sys.argv[1:]
    runpy.run_path(sys.argv[0], run_name='__main__')
