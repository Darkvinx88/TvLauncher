"""
Input Backend Module (Linux)
Invia mouse e tastiera al sistema SENZA richiedere nulla all'utente.

Backend, scelti automaticamente in base alla sessione:

  X11      -> XTestBackend    estensione XTEST via ctypes (libX11/libXtst sono già
                              presenti su ogni desktop X11). Nessun permesso, nessun pip.
  Wayland  -> UInputBackend   /dev/uinput via ctypes, se il permesso c'è già
           -> PortalBackend   portale XDG RemoteDesktop (una richiesta di consenso la
                              prima volta, poi il permesso viene ricordato). Usa
                              'jeepney' (puro Python, da includere nel bundle).
           -> XTestBackend    solo per le app XWayland (ripiego parziale)

Tutti i codici tasto sono codici evdev di Linux (KEY_*/BTN_*), gli stessi usati dal
kernel: ogni backend li traduce da solo.
"""

import ctypes
import ctypes.util
import fcntl
import json
import os
import shutil
import struct
import subprocess
import threading
import time

# ----------------------------------------------------------------------
# Codici evdev (linux/input-event-codes.h)
# ----------------------------------------------------------------------
KEY_ESC, KEY_BACKSPACE, KEY_ENTER = 1, 14, 28
KEY_LEFTSHIFT, KEY_LEFTALT, KEY_SPACE, KEY_F4 = 42, 56, 57, 62
KEY_UP, KEY_LEFT, KEY_RIGHT, KEY_DOWN = 103, 105, 106, 108
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112

# Tabella US (solo per il ripiego uinput senza helper di scrittura)
_US_ROWS = {
    '1234567890-=': 2, 'qwertyuiop[]': 16, "asdfghjkl;'`": 30, '\\zxcvbnm,./': 43,
}
US_KEYS = {}
for _chars, _start in _US_ROWS.items():
    for _i, _c in enumerate(_chars):
        US_KEYS[_c] = _start + _i
US_KEYS[' '] = KEY_SPACE
US_SHIFT = {'!': '1', '@': '2', '#': '3', '$': '4', '%': '5', '^': '6', '&': '7',
            '*': '8', '(': '9', ')': '0', '_': '-', '+': '=', '{': '[', '}': ']',
            '|': '\\', ':': ';', '"': "'", '<': ',', '>': '.', '?': '/', '~': '`'}

BTN_TO_X = {BTN_LEFT: 1, BTN_MIDDLE: 2, BTN_RIGHT: 3}


class BackendError(Exception):
    pass


def _keysym_for(ch):
    """Keysym X11/Wayland di un carattere unicode"""
    cp = ord(ch)
    if 0x20 <= cp <= 0x7e or 0xa0 <= cp <= 0xff:
        return cp
    return 0x01000000 + cp


# ----------------------------------------------------------------------
class InputBackend:
    name = "base"
    ready = True          # False finché il backend non è pronto (portale in attesa di consenso)
    error = None          # messaggio se il backend è fallito dopo la creazione

    def __init__(self):
        self._wv = 0.0
        self._wh = 0.0

    # --- da implementare ---
    def move_rel(self, dx, dy):
        raise NotImplementedError

    def key(self, code, down):
        """code: KEY_* oppure BTN_*"""
        raise NotImplementedError

    def type_text(self, text):
        raise NotImplementedError

    def _notches(self, v, h):
        """v>0 = su, h>0 = destra, in tacche intere"""
        raise NotImplementedError

    def close(self):
        pass

    # --- comuni ---
    def tap(self, code):
        self.key(code, True)
        self.key(code, False)

    def combo(self, modifier, code):
        self.key(modifier, True)
        self.tap(code)
        self.key(modifier, False)

    def wheel(self, v_hi, h_hi):
        """Rotellina in unità hi-res (120 = una tacca). Accumula e invia tacche intere."""
        self._wv += v_hi
        self._wh += h_hi
        v, h = int(self._wv / 120), int(self._wh / 120)
        if v or h:
            self._wv -= v * 120
            self._wh -= h * 120
            self._notches(v, h)


# ----------------------------------------------------------------------
# X11: XTEST
# ----------------------------------------------------------------------
class _XkbState(ctypes.Structure):
    _fields_ = [("group", ctypes.c_ubyte), ("locked_group", ctypes.c_ubyte),
                ("base_group", ctypes.c_ushort), ("latched_group", ctypes.c_ushort),
                ("mods", ctypes.c_ubyte), ("base_mods", ctypes.c_ubyte),
                ("latched_mods", ctypes.c_ubyte), ("locked_mods", ctypes.c_ubyte),
                ("compat_state", ctypes.c_ubyte), ("grab_mods", ctypes.c_ubyte),
                ("compat_grab_mods", ctypes.c_ubyte), ("lookup_mods", ctypes.c_ubyte),
                ("compat_lookup_mods", ctypes.c_ubyte), ("ptr_buttons", ctypes.c_ushort)]


class XTestBackend(InputBackend):
    name = "X11 (XTEST)"

    XK_SHIFT_L = 0xffe1
    XK_ISO_LEVEL3 = 0xfe03
    XK_MODE_SWITCH = 0xff7e

    def __init__(self):
        super().__init__()
        if not os.environ.get("DISPLAY"):
            raise BackendError("DISPLAY not set (no X server)")
        lx, lt = ctypes.util.find_library("X11"), ctypes.util.find_library("Xtst")
        if not lx or not lt:
            raise BackendError("libX11/libXtst libraries not found")
        x, t = ctypes.CDLL(lx), ctypes.CDLL(lt)
        self.x, self.t = x, t

        c_int, c_uint, c_ulong, c_void_p = (ctypes.c_int, ctypes.c_uint,
                                            ctypes.c_ulong, ctypes.c_void_p)
        x.XOpenDisplay.restype = c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XCloseDisplay.argtypes = [c_void_p]
        x.XFlush.argtypes = [c_void_p]
        x.XSync.argtypes = [c_void_p, c_int]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
        x.XDisplayKeycodes.argtypes = [c_void_p, ctypes.POINTER(c_int), ctypes.POINTER(c_int)]
        x.XkbKeycodeToKeysym.restype = c_ulong
        x.XkbKeycodeToKeysym.argtypes = [c_void_p, c_uint, c_uint, c_uint]
        x.XkbGetState.argtypes = [c_void_p, c_uint, ctypes.POINTER(_XkbState)]
        x.XGetKeyboardMapping.restype = ctypes.POINTER(c_ulong)
        x.XGetKeyboardMapping.argtypes = [c_void_p, ctypes.c_ubyte, c_int, ctypes.POINTER(c_int)]
        x.XChangeKeyboardMapping.argtypes = [c_void_p, c_int, c_int, ctypes.POINTER(c_ulong), c_int]
        x.XFree.argtypes = [c_void_p]
        t.XTestFakeRelativeMotionEvent.argtypes = [c_void_p, c_int, c_int, c_ulong]
        t.XTestFakeButtonEvent.argtypes = [c_void_p, c_uint, c_int, c_ulong]
        t.XTestFakeKeyEvent.argtypes = [c_void_p, c_uint, c_int, c_ulong]
        t.XTestQueryExtension.argtypes = [c_void_p] + [ctypes.POINTER(c_int)] * 4

        self.dpy = x.XOpenDisplay(None)
        if not self.dpy:
            raise BackendError("cannot open the X11 display")
        a, b, c, d = c_int(), c_int(), c_int(), c_int()
        if not t.XTestQueryExtension(self.dpy, a, b, c, d):
            x.XCloseDisplay(self.dpy)
            self.dpy = None
            raise BackendError("XTEST extension not available on the X server")

    # --- primitive ---
    def move_rel(self, dx, dy):
        self.t.XTestFakeRelativeMotionEvent(self.dpy, dx, dy, 0)
        self.x.XFlush(self.dpy)

    def _fake_key(self, keycode, down):
        self.t.XTestFakeKeyEvent(self.dpy, keycode, 1 if down else 0, 0)

    def key(self, code, down):
        if code in BTN_TO_X:
            self.t.XTestFakeButtonEvent(self.dpy, BTN_TO_X[code], 1 if down else 0, 0)
        else:
            self._fake_key(code + 8, down)      # keycode X11 = keycode evdev + 8
        self.x.XFlush(self.dpy)

    def _notches(self, v, h):
        # bottoni X11: 4 = su, 5 = giù, 6 = sinistra, 7 = destra
        for amount, pos, neg in ((v, 4, 5), (h, 7, 6)):
            btn = pos if amount > 0 else neg
            for _ in range(abs(amount)):
                self.t.XTestFakeButtonEvent(self.dpy, btn, 1, 0)
                self.t.XTestFakeButtonEvent(self.dpy, btn, 0, 0)
        self.x.XFlush(self.dpy)

    # --- scrittura: rispetta il layout corrente (accenti italiani inclusi) ---
    def _keysym_table(self):
        """keysym -> (keycode, livello 0..3) per il gruppo/layout attivo"""
        x, d = self.x, self.dpy
        st = _XkbState()
        x.XkbGetState(d, 0x0100, ctypes.byref(st))
        lo, hi = ctypes.c_int(), ctypes.c_int()
        x.XDisplayKeycodes(d, ctypes.byref(lo), ctypes.byref(hi))
        table = {}
        for kc in range(lo.value, hi.value + 1):
            for level in range(4):
                ks = x.XkbKeycodeToKeysym(d, kc, st.group, level)
                if ks and (ks not in table or table[ks][1] > level):
                    table[ks] = (kc, level)
        return table

    def _press_with_level(self, keycode, level):
        x, d = self.x, self.dpy
        mods = []
        if level & 1:
            mods.append(x.XKeysymToKeycode(d, self.XK_SHIFT_L))
        if level & 2:
            l3 = (x.XKeysymToKeycode(d, self.XK_ISO_LEVEL3) or
                  x.XKeysymToKeycode(d, self.XK_MODE_SWITCH))
            if not l3:
                return False
            mods.append(l3)
        for m in mods:
            self._fake_key(m, True)
        self._fake_key(keycode, True)
        self._fake_key(keycode, False)
        for m in reversed(mods):
            self._fake_key(m, False)
        x.XFlush(d)
        return True

    def _spare_keycode(self):
        x, d = self.x, self.dpy
        lo, hi = ctypes.c_int(), ctypes.c_int()
        x.XDisplayKeycodes(d, ctypes.byref(lo), ctypes.byref(hi))
        per = ctypes.c_int()
        count = hi.value - lo.value + 1
        arr = x.XGetKeyboardMapping(d, lo.value, count, ctypes.byref(per))
        spare = None
        for i in range(count - 1, -1, -1):
            if all(arr[i * per.value + j] == 0 for j in range(per.value)):
                spare = lo.value + i
                break
        x.XFree(arr)
        return spare

    def _type_via_remap(self, keysym):
        """Carattere assente dal layout: lo si assegna a un tasto libero per un attimo"""
        spare = self._spare_keycode()
        if spare is None:
            return False
        x, d = self.x, self.dpy
        arr = (ctypes.c_ulong * 1)(keysym)
        x.XChangeKeyboardMapping(d, spare, 1, arr, 1)
        x.XSync(d, 0)
        time.sleep(0.03)                     # lascia ai client il tempo di leggere la nuova mappa
        self._fake_key(spare, True)
        self._fake_key(spare, False)
        x.XSync(d, 0)
        time.sleep(0.03)
        arr[0] = 0
        x.XChangeKeyboardMapping(d, spare, 1, arr, 1)
        x.XSync(d, 0)
        return True

    def type_text(self, text):
        table = None
        for ch in text:
            if ch == "\n":
                self.tap(KEY_ENTER)
                continue
            ks = _keysym_for(ch)
            if table is None:
                table = self._keysym_table()
            hit = table.get(ks)
            if hit and self._press_with_level(hit[0], hit[1]):
                continue
            if self._type_via_remap(ks):
                table = None                 # la mappa è cambiata: ricalcola
            else:
                print(f"⚠️ XTEST: impossibile scrivere {ch!r}")

    def close(self):
        if getattr(self, "dpy", None):
            self.x.XCloseDisplay(self.dpy)
            self.dpy = None


# ----------------------------------------------------------------------
# uinput via ctypes/ioctl (nessun modulo 'evdev')
# ----------------------------------------------------------------------
class UInputBackend(InputBackend):
    name = "uinput"

    UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
    UI_DEV_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405c5503, 0x5501, 0x5502
    EV_SYN, EV_KEY, EV_REL = 0, 1, 2
    REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0, 1, 6, 8
    REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 0x0b, 0x0c

    def __init__(self):
        super().__init__()
        try:
            self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            raise BackendError(f"/dev/uinput not accessible ({e.strerror})")
        try:
            io = fcntl.ioctl
            io(self.fd, self.UI_SET_EVBIT, self.EV_KEY)
            io(self.fd, self.UI_SET_EVBIT, self.EV_REL)
            for k in list(range(1, 249)) + [BTN_LEFT, BTN_RIGHT, BTN_MIDDLE]:
                io(self.fd, self.UI_SET_KEYBIT, k)
            for r in (self.REL_X, self.REL_Y, self.REL_HWHEEL, self.REL_WHEEL,
                      self.REL_WHEEL_HI_RES, self.REL_HWHEEL_HI_RES):
                io(self.fd, self.UI_SET_RELBIT, r)
            setup = struct.pack("HHHH80sI", 0x03, 0x1209, 0x7456, 1,
                                b"TVLauncher Virtual Mouse+Keyboard", 0)
            io(self.fd, self.UI_DEV_SETUP, setup)
            io(self.fd, self.UI_DEV_CREATE)
        except OSError as e:
            os.close(self.fd)
            raise BackendError(f"uinput device creation failed ({e.strerror})")
        self._wlow_v = self._wlow_h = 0
        time.sleep(0.15)     # il sistema deve accorgersi del nuovo dispositivo

    def _emit(self, etype, code, value):
        os.write(self.fd, struct.pack("llHHi", 0, 0, etype, code, value))

    def _syn(self):
        self._emit(self.EV_SYN, 0, 0)

    def move_rel(self, dx, dy):
        if dx:
            self._emit(self.EV_REL, self.REL_X, dx)
        if dy:
            self._emit(self.EV_REL, self.REL_Y, dy)
        self._syn()

    def key(self, code, down):
        self._emit(self.EV_KEY, code, 1 if down else 0)
        self._syn()

    def wheel(self, v_hi, h_hi):
        """uinput supporta la rotellina hi-res: scroll fluido"""
        for amount, hi, lo, attr in ((v_hi, self.REL_WHEEL_HI_RES, self.REL_WHEEL, "_wlow_v"),
                                     (h_hi, self.REL_HWHEEL_HI_RES, self.REL_HWHEEL, "_wlow_h")):
            amount = int(amount)
            if not amount:
                continue
            self._emit(self.EV_REL, hi, amount)
            rem = getattr(self, attr) + amount
            n = int(rem / 120)
            if n:
                self._emit(self.EV_REL, lo, n)
                rem -= n * 120
            setattr(self, attr, rem)
        self._syn()

    def _notches(self, v, h):      # non usato (wheel è sovrascritto)
        pass

    def type_text(self, text):
        """Con uinput il layout lo decide il sistema: senza un helper si usano tasti US."""
        wayland = _is_wayland()
        try:
            if wayland and shutil.which("wtype"):
                subprocess.run(["wtype", "--", text], timeout=2,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            if not wayland and shutil.which("xdotool"):
                subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "0", "--", text],
                               timeout=2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
        except Exception as e:
            print(f"⚠️ Helper di scrittura fallito, uso tasti US: {e}")
        for ch in text:
            shift = False
            if ch.isascii() and ch.isalpha():
                code, shift = US_KEYS.get(ch.lower()), ch.isupper()
            elif ch in US_SHIFT:
                code, shift = US_KEYS.get(US_SHIFT[ch]), True
            else:
                code = US_KEYS.get(ch)
            if code is None:
                continue
            if shift:
                self.key(KEY_LEFTSHIFT, True)
            self.tap(code)
            if shift:
                self.key(KEY_LEFTSHIFT, False)

    def close(self):
        if getattr(self, "fd", None) is not None:
            try:
                fcntl.ioctl(self.fd, self.UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


# ----------------------------------------------------------------------
# Wayland: portale XDG RemoteDesktop (via jeepney, puro Python)
# ----------------------------------------------------------------------
class PortalBackend(InputBackend):
    """Il consenso viene chiesto dal compositor una sola volta: il token ricevuto viene
    salvato e riusato ai prossimi avvii (se il compositor supporta la persistenza).
    La connessione avviene in un thread: 'ready' diventa True a consenso ottenuto."""
    name = "Wayland (portale RemoteDesktop)"

    BUS = "org.freedesktop.portal.Desktop"
    PATH = "/org/freedesktop/portal/desktop"
    IFACE = "org.freedesktop.portal.RemoteDesktop"

    def __init__(self, token_file=None):
        super().__init__()
        try:
            import jeepney  # noqa: F401
            from jeepney.io.blocking import open_dbus_connection  # noqa: F401
        except ImportError:
            raise BackendError("'jeepney' module missing (pip install jeepney, include it in the bundle)")
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS") and \
                not os.path.exists(f"/run/user/{os.getuid()}/bus"):
            raise BackendError("D-Bus session bus not found")
        self.ready = False
        self.error = None
        self.conn = None
        self.session = None
        self._token_file = token_file or os.path.join(
            os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
            "tvlauncher", "portal_token.json")
        self._thread = threading.Thread(target=self._connect, daemon=True)
        self._thread.start()

    # --- handshake ---
    def _load_token(self):
        try:
            with open(self._token_file) as f:
                return json.load(f).get("restore_token")
        except Exception:
            return None

    def _save_token(self, token):
        try:
            os.makedirs(os.path.dirname(self._token_file), exist_ok=True)
            with open(self._token_file, "w") as f:
                json.dump({"restore_token": token}, f)
        except Exception as e:
            print(f"⚠️ Portale: token non salvato: {e}")

    def _request(self, member, signature, body_fn):
        """Chiama un metodo del portale e attende la signal Response della richiesta"""
        from jeepney import DBusAddress, new_method_call
        from jeepney.bus_messages import MatchRule, message_bus
        from jeepney.io.blocking import Proxy

        self._n += 1
        token = f"tvl{os.getpid()}_{self._n}"
        sender = self.conn.unique_name[1:].replace(".", "_")
        req_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        rule = MatchRule(type="signal", interface="org.freedesktop.portal.Request",
                         member="Response", path=req_path)
        Proxy(message_bus, self.conn).AddMatch(rule)
        addr = DBusAddress(self.PATH, bus_name=self.BUS, interface=self.IFACE)
        with self.conn.filter(rule) as queue:
            msg = new_method_call(addr, member, signature, body_fn(token))
            self.conn.send_and_get_reply(msg, timeout=10)
            reply = self.conn.recv_until_filtered(queue, timeout=300)   # tempo per rispondere al dialog
        code, results = reply.body
        if code != 0:
            raise BackendError("permission denied or cancelled" if code == 1
                               else f"portal: response {code}")
        return results

    def _connect(self):
        try:
            from jeepney.io.blocking import open_dbus_connection
            self._n = 0
            self.conn = open_dbus_connection(bus="SESSION")

            res = self._request("CreateSession", "a{sv}", lambda t: ({
                "handle_token": ("s", t), "session_handle_token": ("s", t + "s")},))
            self.session = res["session_handle"][1]

            restore = self._load_token()

            def select(t):
                opts = {"handle_token": ("s", t), "types": ("u", 3),     # tastiera + puntatore
                        "persist_mode": ("u", 2)}                         # ricorda il permesso
                if restore:
                    opts["restore_token"] = ("s", restore)
                return (self.session, opts)
            self._request("SelectDevices", "oa{sv}", select)

            res = self._request("Start", "osa{sv}", lambda t: (
                self.session, "", {"handle_token": ("s", t)}))
            if "restore_token" in res:
                self._save_token(res["restore_token"][1])
            self.ready = True
            print("🖱️ Portale RemoteDesktop: consenso ottenuto")
        except Exception as e:
            self.error = str(e) or e.__class__.__name__
            print(f"⚠️ Portale RemoteDesktop non disponibile: {self.error}")

    # --- invio eventi (fire-and-forget) ---
    def _notify(self, member, signature, *args):
        if not self.ready:
            return
        from jeepney import DBusAddress, new_method_call
        try:
            from jeepney.low_level import MessageFlag as _Flags      # jeepney >= 0.8
        except ImportError:
            from jeepney.low_level import HeaderFlags as _Flags
        addr = DBusAddress(self.PATH, bus_name=self.BUS, interface=self.IFACE)
        msg = new_method_call(addr, member, signature, (self.session, {}) + args)
        msg.header.flags |= _Flags.no_reply_expected
        try:
            self.conn.send(msg)
        except Exception as e:
            self.ready = False
            self.error = f"connection to the portal lost: {e}"

    def move_rel(self, dx, dy):
        self._notify("NotifyPointerMotion", "oa{sv}dd", float(dx), float(dy))

    def key(self, code, down):
        state = 1 if down else 0
        if code >= BTN_LEFT:
            self._notify("NotifyPointerButton", "oa{sv}iu", code, state)
        else:
            self._notify("NotifyKeyboardKeycode", "oa{sv}iu", code, state)

    def _notches(self, v, h):
        # asse 0 = verticale, 1 = orizzontale; passi positivi = giù / destra
        if v:
            self._notify("NotifyPointerAxisDiscrete", "oa{sv}ui", 0, -v)
        if h:
            self._notify("NotifyPointerAxisDiscrete", "oa{sv}ui", 1, h)

    def type_text(self, text):
        """Il portale accetta direttamente i keysym: accenti e simboli corretti in ogni layout"""
        for ch in text:
            ks = 0xff0d if ch == "\n" else _keysym_for(ch)
            self._notify("NotifyKeyboardKeysym", "oa{sv}iu", ks, 1)
            self._notify("NotifyKeyboardKeysym", "oa{sv}iu", ks, 0)

    def close(self):
        try:
            if self.conn is not None and self.session:
                from jeepney import DBusAddress, new_method_call
                addr = DBusAddress(self.session, bus_name=self.BUS,
                                   interface="org.freedesktop.portal.Session")
                self.conn.send_and_get_reply(new_method_call(addr, "Close"), timeout=2)
            if self.conn is not None:
                self.conn.close()
        except Exception:
            pass
        self.ready = False


# ----------------------------------------------------------------------
# Selezione automatica
# ----------------------------------------------------------------------
def _is_wayland():
    session = (os.environ.get("XDG_SESSION_TYPE") or "").lower()
    if session:
        return session == "wayland"
    return bool(os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"))


def create_backend():
    """Ritorna (backend, [errori]). backend è None se nessuno è utilizzabile."""
    errors = []
    if _is_wayland():
        order = []
        if os.access("/dev/uinput", os.W_OK):
            order.append(UInputBackend)          # già autorizzato: immediato, nessun dialog
        order += [PortalBackend, XTestBackend]
    else:
        order = [XTestBackend, UInputBackend]

    for cls in order:
        try:
            be = cls()
            print(f"🖱️ Input backend: {be.name}")
            return be, errors
        except BackendError as e:
            errors.append(f"{cls.name}: {e}")
        except Exception as e:
            errors.append(f"{cls.name}: {e.__class__.__name__}: {e}")
    return None, errors


# ----------------------------------------------------------------------
# Ultima spiaggia: abilitare uinput dal launcher (una volta, senza terminale/riavvio)
# ----------------------------------------------------------------------
UINPUT_RULE = 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"'


def can_grant_uinput():
    return shutil.which("pkexec") is not None


def grant_uinput_access():
    """Mostra il dialog grafico della password di sistema (polkit) e installa una regola udev
    con tag 'uaccess': l'utente della sessione attiva ottiene subito il permesso, senza
    gruppi e senza logout. Ritorna True se /dev/uinput è ora scrivibile."""
    script = (
        "set -e; "
        f"echo '{UINPUT_RULE}' > /etc/udev/rules.d/70-tvlauncher-uinput.rules; "
        "echo uinput > /etc/modules-load.d/tvlauncher-uinput.conf; "
        "modprobe uinput; udevadm control --reload-rules; "
        "udevadm trigger --subsystem-match=misc --sysname-match=uinput; "
        "udevadm settle --timeout=5"
    )
    try:
        subprocess.run(["pkexec", "sh", "-c", script], timeout=120, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"⚠️ Abilitazione uinput non riuscita: {e}")
        return False
    for _ in range(20):
        if os.access("/dev/uinput", os.W_OK):
            return True
        time.sleep(0.1)
    return False
