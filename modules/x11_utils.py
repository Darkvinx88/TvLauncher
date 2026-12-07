"""
Utility X11 senza dipendenze esterne (ctypes su libX11).
Sostituisce wmctrl / xdotool per riportare una finestra in primo piano.
"""

import ctypes
import ctypes.util
import os


class _ClientMessage(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", ctypes.c_long * 5)]


class _XEvent(ctypes.Union):
    _fields_ = [("xclient", _ClientMessage), ("pad", ctypes.c_long * 24)]


def activate_window(win_id):
    """Chiede al window manager (EWMH _NET_ACTIVE_WINDOW) di attivare la finestra.
    Ritorna True se la richiesta è stata inviata. Non funziona su Wayland nativo."""
    if not os.environ.get("DISPLAY"):
        return False
    lib = ctypes.util.find_library("X11")
    if not lib:
        return False
    x = ctypes.CDLL(lib)
    c_void_p, c_ulong, c_int = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
    x.XOpenDisplay.restype = c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XDefaultRootWindow.restype = c_ulong
    x.XDefaultRootWindow.argtypes = [c_void_p]
    x.XInternAtom.restype = c_ulong
    x.XInternAtom.argtypes = [c_void_p, ctypes.c_char_p, c_int]
    x.XSendEvent.argtypes = [c_void_p, c_ulong, c_int, ctypes.c_long, c_void_p]
    x.XFlush.argtypes = [c_void_p]
    x.XCloseDisplay.argtypes = [c_void_p]

    dpy = x.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        root = x.XDefaultRootWindow(dpy)
        ev = _XEvent()
        cm = ev.xclient
        cm.type = 33                                   # ClientMessage
        cm.send_event = 1
        cm.window = int(win_id)
        cm.message_type = x.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0)
        cm.format = 32
        cm.data[0] = 2                                 # sorgente: pager (aggira il focus-stealing prevention)
        mask = (1 << 20) | (1 << 19)                   # SubstructureRedirect | SubstructureNotify
        x.XSendEvent(dpy, root, 0, mask, ctypes.byref(ev))
        x.XFlush(dpy)
        return True
    finally:
        x.XCloseDisplay(dpy)
