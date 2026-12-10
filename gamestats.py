"""Game readings for the gamer strip: frames per second on screen and ping."""
import ctypes
import socket
import struct
import threading
import time
from ctypes import wintypes

dwmapi = ctypes.WinDLL("dwmapi")
iphlpapi = ctypes.WinDLL("iphlpapi")
iphlpapi.IcmpCreateFile.restype = wintypes.HANDLE
iphlpapi.IcmpSendEcho.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.WORD, ctypes.c_void_p,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
iphlpapi.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
TIMING_SIZE = 292   # sizeof(DWM_TIMING_INFO), packed; cFrame (frames composed) sits at byte 56


def composed_frames():
    """How many frames Windows has put on screen so far, or None."""
    buf = ctypes.create_string_buffer(TIMING_SIZE)
    struct.pack_into("<I", buf, 0, TIMING_SIZE)
    if dwmapi.DwmGetCompositionTimingInfo(None, buf) != 0:
        return None
    return struct.unpack_from("<Q", buf, 56)[0]


class Fps:
    """Frames per second Windows draws. With a borderless or windowed game in front that is the game's frame rate,
    up to the screen's refresh rate."""

    def __init__(self):
        self.last = None
        self.value = None

    def sample(self):   # call about once a second
        now, n = time.monotonic(), composed_frames()
        if n is not None and self.last:
            t, m = self.last
            if now > t:
                self.value = max(0, round((n - m) / (now - t)))
        self.last = (now, n) if n is not None else None
        return self.value


def ping_ms(host, timeout_ms=1000):
    """Round trip of one ICMP echo in milliseconds (like ping.exe, no admin needed), or None if it got no answer."""
    try:
        addr = struct.unpack("<I", socket.inet_aton(socket.gethostbyname(host)))[0]
    except OSError:
        return None
    h = iphlpapi.IcmpCreateFile()
    try:
        data = b"islet"
        reply = ctypes.create_string_buffer(64 + len(data) + 8)
        if not iphlpapi.IcmpSendEcho(h, addr, data, len(data), None, reply, len(reply), timeout_ms):
            return None
        status, rtt = struct.unpack_from("<II", reply, 4)
        return rtt if status == 0 else None
    finally:
        iphlpapi.IcmpCloseHandle(h)


class Ping:
    """Pings a host every couple of seconds on its own thread while running; .value is the last result."""

    def __init__(self, host="1.1.1.1"):
        self.host, self.value, self.on = host, None, False

    def run(self, on):
        if on and not self.on:
            self.on = True
            threading.Thread(target=self._loop, daemon=True).start()
        self.on = on

    def _loop(self):
        while self.on:
            self.value = ping_ms(self.host)
            time.sleep(2)


if __name__ == "__main__":
    f = Fps()
    f.sample()
    time.sleep(1)
    print("fps:", f.sample())
    print("ping 1.1.1.1:", ping_ms("1.1.1.1"), "ms")
