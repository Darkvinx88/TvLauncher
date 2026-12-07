"""
Gamepad Mouse Module
Permette di usare il joypad come mouse/tastiera nelle app esterne
che non hanno una modalità "10 feet" (es. Nuvio Desktop).

Solo Windows (usa SendInput via ctypes, nessuna dipendenza aggiuntiva).

Mappatura di default (layout Xbox / pygame 2):
    Stick sinistro ......... muove il cursore
    LT (trigger sx) ........ tenuto premuto = cursore lento (precisione)
    Stick destro ........... scroll verticale / orizzontale
    A  oppure  RT .......... click sinistro (tenuto = trascinamento)
    B ...................... click destro
    X ...................... Esc
    Y ...................... tastiera su schermo (la usi col joypad, vedi sotto)
    LB ..................... Indietro (browser back)
    RB ..................... Spazio (play/pausa)
    Start .................. Invio
    D-pad .................. frecce direzionali (con auto-repeat)
    LT + RT (tenuti 1,5 s) . attiva / disattiva la modalità mouse
                             (la scelta viene RICORDATA per quell'app)
    Back + Start (1 sec) ... TORNA AL LAUNCHER (uscita di emergenza)
    Back + B ............... Alt+F4 (chiude l'app in primo piano)

Con la tastiera su schermo aperta:
    D-pad / stick sx ....... sposta la selezione
    A ...................... scrive il tasto     B ... chiude la tastiera
    X ...................... cancella            Y ... chiude la tastiera
    RB ..................... Maiuscolo           Start ... Invio
"""

import ctypes
import sys
import time
from ctypes import wintypes

from PyQt6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, QTimer, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from modules.gamepad_osk import GamepadOSK

try:
    import pygame
except ImportError:  # il launcher gestisce già l'assenza di pygame
    pygame = None

IS_WINDOWS = sys.platform == "win32"

# ----------------------------------------------------------------------
# CONFIGURAZIONE (modifica qui se il tuo controller ha indici diversi)
# ----------------------------------------------------------------------
BTN_A, BTN_B, BTN_X, BTN_Y = 0, 1, 2, 3
BTN_LB, BTN_RB = 4, 5
BTN_BACK, BTN_START = 6, 7
BTN_L3, BTN_R3 = 8, 9
DPAD_BUTTONS = {11: "up", 12: "down", 13: "left", 14: "right"}  # come nel launcher

AXIS_LX, AXIS_LY = 0, 1
AXIS_RX, AXIS_RY = 2, 3
AXIS_LT, AXIS_RT = 4, 5          # trigger (riposo = -1, premuto = +1)

DEADZONE = 0.20
SCROLL_DEADZONE = 0.25
CURSOR_SPEED = 1200.0            # pixel/secondo a 1920 px di larghezza, stick al massimo
SLOW_FACTOR = 0.25               # moltiplicatore con LT premuto
SCROLL_SPEED = 1200.0            # unità wheel/secondo (120 = una "tacca")
TOGGLE_HOLD_SECONDS = 1.5        # durata pressione LT+RT per attivare/disattivare
EXIT_HOLD_SECONDS = 1.0          # durata pressione Back+Start per tornare al launcher
TICK_MS = 8                      # ~125 Hz

# ----------------------------------------------------------------------
# Win32 / SendInput
# ----------------------------------------------------------------------
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_RETURN, VK_ESCAPE, VK_SPACE = 0x0D, 0x1B, 0x20
VK_MENU, VK_F4 = 0x12, 0x73
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28
VK_BROWSER_BACK = 0xA6
EXTENDED_KEYS = {VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN, VK_BROWSER_BACK}

DIR_TO_VK = {"up": VK_UP, "down": VK_DOWN, "left": VK_LEFT, "right": VK_RIGHT}

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


if IS_WINDOWS:
    user32 = ctypes.windll.user32
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT


def _send(inp):
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _mouse_event(flags, data=0):
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    _send(inp)


def _key_event(vk, up=False):
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in EXTENDED_KEYS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk, 0, flags, 0, 0)
    _send(inp)


def _type_text(text):
    """Scrive caratteri arbitrari (layout-indipendente) con KEYEVENTF_UNICODE"""
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            continue
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(0, code, flags, 0, 0)
            _send(inp)


def _tap_key(vk):
    _key_event(vk)
    _key_event(vk, up=True)


def _screen_metrics():
    """(x, y, w, h) del desktop virtuale (tutti i monitor) + larghezza monitor primario"""
    return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
            user32.GetSystemMetrics(78), user32.GetSystemMetrics(79),
            user32.GetSystemMetrics(0))


# ----------------------------------------------------------------------
class _Toast(QWidget):
    """Messaggio a schermo: stesso sfondo semitrasparente della tastiera su schermo
    (colori presi da GamepadOSK, disegnato a mano come lì). Non prende il focus e
    lascia passare i click."""

    def __init__(self):
        super().__init__()
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                 Qt.WindowType.WindowStaysOnTopHint |
                 Qt.WindowType.WindowTransparentForInput |
                 Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._text = ""
        self._font = QFont(self.font())
        self._radius = 20
        # animazione di scorrimento dall'alto (entrata ease-out, uscita ease-in)
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.finished.connect(self._on_anim_finished)
        self._leaving = False
        self._rest = QPoint(0, 0)

    def set_text(self, text):
        self._text = text
        # stessa scala della tastiera su schermo (unit = larghezza schermo / 30)
        screen_w = QApplication.primaryScreen().geometry().width()
        unit = max(48, screen_w // 30)
        self._font.setPixelSize(max(18, int(unit * 0.45)))
        self._font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(self._font)
        pad_x, pad_y = int(unit * 0.7), int(unit * 0.4)
        self.setFixedSize(fm.horizontalAdvance(text) + 2 * pad_x, fm.height() + 2 * pad_y)
        self._radius = self.height() // 3
        self.update()

    SLIDE_IN_MS = 380
    SLIDE_OUT_MS = 300

    def present(self):
        """Mostra il messaggio: scende da sopra lo schermo fino alla posizione di riposo (ease-out)"""
        geo = QApplication.primaryScreen().geometry()
        self._rest = QPoint(geo.center().x() - self.width() // 2, geo.top() + 40)
        if self.isVisible() and not self._leaving and \
                self._anim.state() == QPropertyAnimation.State.Stopped:
            self.move(self._rest)            # già fermo in posizione: aggiorna solo il testo
            return
        start = self.pos() if self.isVisible() else QPoint(self._rest.x(), geo.top() - self.height())
        self._leaving = False
        self._anim.stop()
        self.move(start)
        self.show()
        self.raise_()
        self._anim.setStartValue(start)
        self._anim.setEndValue(self._rest)
        self._anim.setDuration(self.SLIDE_IN_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.start()

    def dismiss(self):
        """Fa risalire il messaggio fuori dallo schermo (ease-in) e lo nasconde"""
        if not self.isVisible() or self._leaving:
            return
        self._anim.stop()
        self._leaving = True
        top = QApplication.primaryScreen().geometry().top()
        self._anim.setStartValue(self.pos())
        self._anim.setEndValue(QPoint(self.x(), top - self.height()))
        self._anim.setDuration(self.SLIDE_OUT_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.start()

    def _on_anim_finished(self):
        if self._leaving:
            self._leaving = False
            self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(GamepadOSK.BG_COLOR)
        p.setPen(GamepadOSK.BORDER_COLOR)
        p.drawRoundedRect(rect, self._radius, self._radius)
        p.setPen(QColor("white"))
        p.setFont(self._font)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()


class GamepadMouse:
    """Emula mouse e tastiera con il joypad quando un'app esterna è in primo piano"""

    def __init__(self, launcher, joystick_manager):
        self.launcher = launcher
        self.jm = joystick_manager

        self.enabled = False
        self.current_app = None       # dict dell'app lanciata (per ricordare la scelta)
        self._armed = False           # True solo dopo il rilascio di tutti i pulsanti
        self._suspended = False

        self._prev_buttons = {}
        self._left_down = False
        self._right_down = False
        self._dir_next = {}           # direzione -> prossimo istante di repeat
        self._scroll_v = 0.0
        self._scroll_h = 0.0
        self._exit_since = None
        self._exit_done = False
        self._toggle_since = None
        self._toggle_done = False
        self._last_time = time.perf_counter()

        self._fx = self._fy = 0.0     # posizione cursore in float (sub-pixel)
        self._last_set = (0, 0)

        self._toast_label = None
        self._toast_timer = None

        self._osk = None
        self._osk_dir_next = {}

        self._timer = None
        if IS_WINDOWS and pygame is not None:
            self._timer = QTimer()
            self._timer.timeout.connect(self._tick)
            self._timer.start(TICK_MS)

    # ------------------------------------------------------------------
    # API pubblica
    # ------------------------------------------------------------------
    def is_controlling(self):
        """True se il joypad sta pilotando il mouse (il launcher deve ignorare il joypad)"""
        return self.enabled and not self._suspended

    def on_app_launch(self, app=None):
        """Da chiamare quando il launcher avvia un'app.
        Priorità: scelta salvata per l'app > default globale 'gamepad_mouse_default' (False)."""
        self.current_app = app
        default = self.launcher.config_data.get('gamepad_mouse_default', False)
        want = bool(app.get('gamepad_mouse', default)) if app else default
        if want:
            self.enable()
        else:
            self.disable(notify=False)

    def on_app_close(self):
        """Da chiamare quando l'app lanciata viene chiusa"""
        self.disable(notify=False)
        self.current_app = None

    def enable(self, notify=True):
        if not IS_WINDOWS or self.enabled:
            return
        self.enabled = True
        self._armed = False
        self._sync_cursor_from_system()
        if notify:
            self._toast("🎮 Mouse Mode ACTIVATED   (LT+RT to turn it off)")

    def disable(self, notify=True):
        if not self.enabled:
            return
        self._release_all()
        self._hide_osk()
        self.enabled = False
        if notify:
            self._toast("🎮 Mouse Mode Deactivated")

    def toggle(self):
        """Toggle manuale (LT+RT tenuti): la scelta viene ricordata per l'app in esecuzione"""
        if self.enabled:
            self.disable(notify=False)
        else:
            self.enable(notify=False)
        self._armed = False        # ignora i trigger finché non vengono rilasciati
        name = self._remember_choice()
        state = "ACTIVATED" if self.enabled else "DEACTIVATED"
        suffix = f" for {name} (remembered)" if name else ""
        self._toast(f"🎮 Mouse Mode {state}{suffix}")

    def _remember_choice(self):
        """Salva gamepad_mouse=True/False sull'app corrente; ritorna il nome o None"""
        app = self.current_app
        if not app:
            return None
        try:
            key = (app.get('name'), app.get('path'))
            lists = [getattr(self.launcher, 'apps', []),
                     getattr(self.launcher, '_all_apps_backup', [])]
            for lst in lists:
                for a in lst:
                    if (a.get('name'), a.get('path')) == key:
                        a['gamepad_mouse'] = self.enabled
            app['gamepad_mouse'] = self.enabled
            self.launcher.save_config()
            return app.get('name')
        except Exception as e:
            print(f"⚠️ Cannot save gamepad_mouse preference: {e}")
            return None

    def cleanup(self):
        if self._timer:
            self._timer.stop()
        self._release_all()
        self._hide_osk()

    # ------------------------------------------------------------------
    # Loop principale
    # ------------------------------------------------------------------
    def _tick(self):
        js = getattr(self.jm, 'joystick', None)
        if js is None:
            return

        try:
            pygame.event.pump()
            now = time.perf_counter()
            dt = min(now - self._last_time, 0.05)
            self._last_time = now

            nb = js.get_numbuttons()
            na = js.get_numaxes()

            def btn(i):
                return bool(js.get_button(i)) if i < nb else False

            def axis(i):
                return js.get_axis(i) if i < na else 0.0

            # Toggle manuale: LT + RT tenuti per TOGGLE_HOLD_SECONDS (sempre attivo)
            if axis(AXIS_LT) > 0.5 and axis(AXIS_RT) > 0.5:
                if self._toggle_since is None:
                    self._toggle_since = now
                elif now - self._toggle_since >= TOGGLE_HOLD_SECONDS and not self._toggle_done:
                    self._toggle_done = True
                    self.toggle()
            else:
                self._toggle_since = None
                self._toggle_done = False

            if not self.enabled:
                return

            # Se una finestra del launcher ha il focus, il joypad torna al launcher
            suspended = QApplication.activeWindow() is not None
            if suspended != self._suspended:
                self._suspended = suspended
                self._armed = False
                if suspended:
                    self._release_all()
                    self._hide_osk()
            if self._suspended:
                return

            # Dopo l'attivazione ignora i pulsanti finché non sono stati rilasciati
            # (evita che la "A" usata per lanciare l'app diventi un click)
            if not self._armed:
                any_pressed = any(btn(i) for i in range(nb)) or \
                    axis(AXIS_RT) > 0.5 or axis(AXIS_LT) > 0.5
                if any_pressed:
                    self._prev_buttons = {i: btn(i) for i in range(nb)}
                    return
                self._armed = True

            edge = self._edges(btn, nb)
            back_held = btn(BTN_BACK)

            self._handle_exit_combo(btn, now)

            # Tastiera su schermo aperta: il joypad pilota solo lei
            if self._osk is not None and self._osk.is_open:
                self._handle_osk(js, btn, axis, edge, now)
                return

            self._handle_buttons(btn, axis, edge, back_held)
            self._handle_dpad(js, btn, now)
            self._handle_cursor(axis, dt)
            self._handle_scroll(axis, dt)

        except Exception as e:
            print(f"⚠️ GamepadMouse error: {e}")

    # ------------------------------------------------------------------
    # Handler
    # ------------------------------------------------------------------
    def _edges(self, btn, nb):
        """Restituisce i pulsanti appena premuti"""
        pressed = set()
        for i in range(nb):
            cur = btn(i)
            if cur and not self._prev_buttons.get(i, False):
                pressed.add(i)
            self._prev_buttons[i] = cur
        return pressed

    def _handle_buttons(self, btn, axis, edge, back_held):
        # Click sinistro (A oppure RT) - tenuto = drag
        left = btn(BTN_A) or (axis(AXIS_RT) > 0.5 and axis(AXIS_LT) <= 0.5)
        if left and not self._left_down:
            _mouse_event(MOUSEEVENTF_LEFTDOWN)
        elif not left and self._left_down:
            _mouse_event(MOUSEEVENTF_LEFTUP)
        self._left_down = left

        # Click destro (B), tranne quando Back è tenuto (Back+B = Alt+F4)
        right = btn(BTN_B) and not back_held
        if right and not self._right_down:
            _mouse_event(MOUSEEVENTF_RIGHTDOWN)
        elif not right and self._right_down:
            _mouse_event(MOUSEEVENTF_RIGHTUP)
        self._right_down = right

        if BTN_B in edge and back_held:
            self._alt_f4()
        if BTN_X in edge:
            _tap_key(VK_ESCAPE)
        if BTN_Y in edge:
            self._show_osk()
        if BTN_LB in edge:
            _tap_key(VK_BROWSER_BACK)
        if BTN_RB in edge:
            _tap_key(VK_SPACE)
        if BTN_START in edge and not back_held:
            _tap_key(VK_RETURN)

    def _active_dirs(self, js, btn, axis=None, stick_threshold=None):
        """Direzioni attive da hat, pulsanti D-pad e (opzionale) stick sinistro"""
        active = set()
        if js.get_numhats() > 0:
            hx, hy = js.get_hat(0)
            if hy == 1:
                active.add("up")
            elif hy == -1:
                active.add("down")
            if hx == -1:
                active.add("left")
            elif hx == 1:
                active.add("right")
        for idx, name in DPAD_BUTTONS.items():
            if btn(idx):
                active.add(name)
        if axis is not None and stick_threshold is not None:
            x, y = axis(AXIS_LX), axis(AXIS_LY)
            if abs(x) >= abs(y):
                if x > stick_threshold:
                    active.add("right")
                elif x < -stick_threshold:
                    active.add("left")
            else:
                if y > stick_threshold:
                    active.add("down")
                elif y < -stick_threshold:
                    active.add("up")
        return active

    @staticmethod
    def _repeat_dirs(active, store, now, fn):
        """Chiama fn(direzione) alla pressione e poi in auto-repeat"""
        for name in list(store):
            if name not in active:
                del store[name]
        for name in active:
            nxt = store.get(name)
            if nxt is None:
                fn(name)
                store[name] = now + 0.40   # ritardo prima del repeat
            elif now >= nxt:
                fn(name)
                store[name] = now + 0.09   # frequenza repeat

    def _handle_dpad(self, js, btn, now):
        active = self._active_dirs(js, btn)
        self._repeat_dirs(active, self._dir_next, now,
                          lambda name: _tap_key(DIR_TO_VK[name]))

    # ------------------------------------------------------------------
    # Tastiera su schermo
    # ------------------------------------------------------------------
    def _osk_send(self, kind, value):
        if kind == 'text':
            _type_text(value)
        else:
            _tap_key(value)

    def _show_osk(self):
        if self._osk is None:
            self._osk = GamepadOSK(self._osk_send)
        self._release_all()
        self._osk_dir_next.clear()
        self._osk.show_osk()

    def _hide_osk(self):
        if self._osk is not None:
            self._osk.hide_osk()

    def _handle_osk(self, js, btn, axis, edge, now):
        osk = self._osk
        active = self._active_dirs(js, btn, axis, stick_threshold=0.6)
        self._repeat_dirs(active, self._osk_dir_next, now, osk.move_selection)

        if BTN_A in edge:
            osk.press_selected()
        if BTN_B in edge:
            osk.hide_osk()
        if BTN_X in edge:
            _tap_key(0x08)               # Backspace
        if BTN_Y in edge:
            osk.hide_osk()           # Y apre la tastiera, Y la richiude
        if BTN_RB in edge:
            osk.toggle_shift()       # RB / R1 = Maiuscolo
        if BTN_START in edge:
            _tap_key(VK_RETURN)

    def _handle_cursor(self, axis, dt):
        x, y = axis(AXIS_LX), axis(AXIS_LY)
        mag = (x * x + y * y) ** 0.5
        if mag < DEADZONE:
            self._sync_if_moved_externally()
            return

        # Deadzone radiale + curva quadratica: precisione al centro, velocità al massimo
        norm = (min(mag, 1.0) - DEADZONE) / (1.0 - DEADZONE)
        out = norm * norm
        vx, vy = x / mag * out, y / mag * out

        vx0, vy0, vw, vh, pw = _screen_metrics()
        speed = CURSOR_SPEED * (pw / 1920.0)
        if axis(AXIS_LT) > 0.5:
            speed *= SLOW_FACTOR

        self._sync_if_moved_externally()
        self._fx = min(max(self._fx + vx * speed * dt, vx0), vx0 + vw - 1)
        self._fy = min(max(self._fy + vy * speed * dt, vy0), vy0 + vh - 1)

        pos = (int(round(self._fx)), int(round(self._fy)))
        if pos != self._last_set:
            user32.SetCursorPos(pos[0], pos[1])
            self._last_set = pos

    def _handle_scroll(self, axis, dt):
        rx, ry = axis(AXIS_RX), axis(AXIS_RY)
        self._scroll_v += self._scroll_amount(ry) * dt * -1   # stick giù = scroll giù
        self._scroll_h += self._scroll_amount(rx) * dt

        if abs(self._scroll_v) >= 30:
            n = int(self._scroll_v)
            _mouse_event(MOUSEEVENTF_WHEEL, n)
            self._scroll_v -= n
        if abs(self._scroll_h) >= 30:
            n = int(self._scroll_h)
            _mouse_event(MOUSEEVENTF_HWHEEL, n)
            self._scroll_h -= n

    @staticmethod
    def _scroll_amount(v):
        if abs(v) < SCROLL_DEADZONE:
            return 0.0
        norm = (abs(v) - SCROLL_DEADZONE) / (1.0 - SCROLL_DEADZONE)
        return (norm if v > 0 else -norm) * SCROLL_SPEED

    def _handle_exit_combo(self, btn, now):
        if btn(BTN_BACK) and btn(BTN_START):
            if self._exit_since is None:
                self._exit_since = now
            elif now - self._exit_since >= EXIT_HOLD_SECONDS and not self._exit_done:
                self._exit_done = True
                self._return_to_launcher()
        else:
            self._exit_since = None
            self._exit_done = False

    # ------------------------------------------------------------------
    # Azioni
    # ------------------------------------------------------------------
    def _return_to_launcher(self):
        """Uscita di emergenza: disattiva il mouse e riporta il launcher in primo piano"""
        self.disable(notify=False)
        try:
            self.launcher.showFullScreen()
            QTimer.singleShot(100, self._focus_launcher)
        except Exception as e:
            print(f"⚠️ Cannot restore launcher: {e}")

    def _focus_launcher(self):
        self.launcher.raise_()
        self.launcher.activateWindow()
        self.launcher.setFocus()

    @staticmethod
    def _alt_f4():
        _key_event(VK_MENU)
        _key_event(VK_F4)
        _key_event(VK_F4, up=True)
        _key_event(VK_MENU, up=True)

    def _release_all(self):
        """Rilascia click e tasti eventualmente rimasti premuti"""
        if not IS_WINDOWS:
            return
        if self._left_down:
            _mouse_event(MOUSEEVENTF_LEFTUP)
        if self._right_down:
            _mouse_event(MOUSEEVENTF_RIGHTUP)
        self._left_down = self._right_down = False
        self._dir_next.clear()
        self._scroll_v = self._scroll_h = 0.0

    # ------------------------------------------------------------------
    # Cursore
    # ------------------------------------------------------------------
    def _sync_cursor_from_system(self):
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        self._fx, self._fy = float(pt.x), float(pt.y)
        self._last_set = (pt.x, pt.y)

    def _sync_if_moved_externally(self):
        """Se qualcuno (es. mouse fisico) ha spostato il cursore, riparte da lì"""
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        if abs(pt.x - self._last_set[0]) > 2 or abs(pt.y - self._last_set[1]) > 2:
            self._fx, self._fy = float(pt.x), float(pt.y)
            self._last_set = (pt.x, pt.y)

    # ------------------------------------------------------------------
    # Notifica a schermo (non prende il focus e lascia passare i click)
    # ------------------------------------------------------------------
    def _toast(self, text):
        try:
            if self._toast_label is None:
                self._toast_label = _Toast()
                self._toast_timer = QTimer()
                self._toast_timer.setSingleShot(True)
                self._toast_timer.timeout.connect(self._toast_label.dismiss)

            self._toast_label.set_text(text)
            self._toast_label.present()
            # tempo di permanenza fermo = 3000 ms (+ durata dello scorrimento in entrata)
            self._toast_timer.start(3000 + _Toast.SLIDE_IN_MS)
        except Exception as e:
            print(f"⚠️ Toast error: {e}")
