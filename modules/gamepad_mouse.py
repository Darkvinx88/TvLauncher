"""
Gamepad Mouse Module (Linux)
Permette di usare il joypad come mouse/tastiera nelle app esterne
che non hanno una modalità "10 feet" (es. Nuvio Desktop).

Backend (modules/input_backend.py, scelto in automatico, nessuna installazione):
    X11 ....... estensione XTEST (nessun permesso)
    Wayland ... uinput se già autorizzato, altrimenti portale XDG RemoteDesktop
                (un solo consenso al primo uso, poi ricordato)

La lettura del joypad usa la mappatura standard SDL GameController, quindi
Xbox / PS4 / PS5 / 8BitDo ecc. hanno gli stessi tasti. Se SDL non riconosce il
controller si usa una mappatura "raw" di ripiego.

Mappatura:
    Stick sinistro ......... muove il cursore
    LT (trigger sx) ........ tenuto premuto = cursore lento (precisione)
    Stick destro ........... scroll verticale / orizzontale
    A (Croce) oppure RT .... click sinistro (tenuto = trascinamento)
    B (Cerchio) ............ click destro
    X (Quadrato) ........... Esc
    Y (Triangolo) .......... tastiera su schermo
    LB ..................... Indietro (Alt+Sinistra)
    RB ..................... Spazio (play/pausa)
    Start / Options ........ Invio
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

import time

from PyQt6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, QTimer, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from modules.gamepad_osk import GamepadOSK
from modules import input_backend as ib

try:
    import pygame
except ImportError:
    pygame = None

try:
    from pygame._sdl2 import controller as sdl_controller
except Exception:
    sdl_controller = None

# ----------------------------------------------------------------------
# CONFIGURAZIONE
# ----------------------------------------------------------------------
DEADZONE = 0.20
SCROLL_DEADZONE = 0.25
CURSOR_SPEED = 900.0             # pixel/secondo a 1920 px di larghezza, stick al massimo
                                 # (su Linux l'accelerazione del puntatore del sistema
                                 #  si somma: se è troppo veloce/lento, cambia questo)
SLOW_FACTOR = 0.25               # moltiplicatore con LT premuto
SCROLL_SPEED = 1200.0            # unità hi-res/secondo (120 = una "tacca")
TOGGLE_HOLD_SECONDS = 1.5        # durata pressione LT+RT per attivare/disattivare
EXIT_HOLD_SECONDS = 1.0          # durata pressione Back+Start per tornare al launcher
TICK_MS = 8                      # ~125 Hz

# Mappature "raw" di ripiego (solo se SDL non riconosce il controller)
RAW_AXES = dict(lx=0, ly=1, lt=2, rx=3, ry=4, rt=5)
RAW_BUTTONS_XBOX = dict(a=0, b=1, x=2, y=3, lb=4, rb=5, back=6, start=7, l3=9, r3=10)
RAW_BUTTONS_PS = dict(a=0, b=1, x=3, y=2, lb=4, rb=5, back=8, start=9, l3=11, r3=12)
PS_NAME_HINTS = ("sony", "playstation", "dualshock", "dualsense", "wireless controller", "ps4", "ps5")

# Codici Windows-VK usati da GamepadOSK -> tasti Linux
OSK_VK_BACKSPACE, OSK_VK_RETURN, OSK_VK_SPACE = 0x08, 0x0D, 0x20


# ----------------------------------------------------------------------
# Lettura normalizzata del joypad
# ----------------------------------------------------------------------
class PadState:
    __slots__ = ("lx", "ly", "rx", "ry", "lt", "rt", "buttons", "dirs")

    def __init__(self):
        self.lx = self.ly = self.rx = self.ry = 0.0
        self.lt = self.rt = 0.0
        self.buttons = set()    # 'a','b','x','y','lb','rb','back','start','l3','r3'
        self.dirs = set()       # 'up','down','left','right' (D-pad)


class PadReader:
    """Legge il joypad in forma indipendente dal modello"""

    def __init__(self):
        self.js = None
        self.ctrl = None
        self.raw_buttons = RAW_BUTTONS_XBOX

    def attach(self, js):
        """Chiamata a ogni tick: si riallinea se il joystick del launcher cambia"""
        if js is self.js:
            return
        self._close_ctrl()
        self.js = js
        if js is None:
            return
        try:
            name = (js.get_name() or "").lower()
        except Exception:
            name = ""
        self.raw_buttons = RAW_BUTTONS_PS if any(h in name for h in PS_NAME_HINTS) \
            else RAW_BUTTONS_XBOX
        if sdl_controller is not None:
            try:
                sdl_controller.init()
                if sdl_controller.is_controller(0):   # il launcher apre Joystick(0)
                    self.ctrl = sdl_controller.Controller(0)
            except Exception as e:
                print(f"⚠️ SDL GameController non disponibile, uso mappatura raw: {e}")
                self.ctrl = None
        print(f"🎮 GamepadMouse: '{name}' -> "
              f"{'SDL GameController' if self.ctrl else 'mappatura raw'}")

    def _close_ctrl(self):
        if self.ctrl is not None:
            try:
                self.ctrl.quit()
            except Exception:
                pass
        self.ctrl = None

    def read(self):
        st = PadState()
        if self.ctrl is not None:
            try:
                self._read_controller(st)
                return st
            except Exception as e:
                print(f"⚠️ Controller read error, passo alla mappatura raw: {e}")
                self._close_ctrl()
        self._read_raw(st)
        return st

    def _read_controller(self, st):
        c = self.ctrl

        def ax(a):
            return max(-1.0, min(1.0, c.get_axis(a) / 32767.0))

        st.lx, st.ly = ax(pygame.CONTROLLER_AXIS_LEFTX), ax(pygame.CONTROLLER_AXIS_LEFTY)
        st.rx, st.ry = ax(pygame.CONTROLLER_AXIS_RIGHTX), ax(pygame.CONTROLLER_AXIS_RIGHTY)
        st.lt = max(0.0, ax(pygame.CONTROLLER_AXIS_TRIGGERLEFT))
        st.rt = max(0.0, ax(pygame.CONTROLLER_AXIS_TRIGGERRIGHT))

        names = {
            'a': pygame.CONTROLLER_BUTTON_A, 'b': pygame.CONTROLLER_BUTTON_B,
            'x': pygame.CONTROLLER_BUTTON_X, 'y': pygame.CONTROLLER_BUTTON_Y,
            'lb': pygame.CONTROLLER_BUTTON_LEFTSHOULDER,
            'rb': pygame.CONTROLLER_BUTTON_RIGHTSHOULDER,
            'back': pygame.CONTROLLER_BUTTON_BACK, 'start': pygame.CONTROLLER_BUTTON_START,
            'l3': pygame.CONTROLLER_BUTTON_LEFTSTICK, 'r3': pygame.CONTROLLER_BUTTON_RIGHTSTICK,
        }
        for n, idx in names.items():
            if c.get_button(idx):
                st.buttons.add(n)
        dirs = {'up': pygame.CONTROLLER_BUTTON_DPAD_UP, 'down': pygame.CONTROLLER_BUTTON_DPAD_DOWN,
                'left': pygame.CONTROLLER_BUTTON_DPAD_LEFT,
                'right': pygame.CONTROLLER_BUTTON_DPAD_RIGHT}
        for n, idx in dirs.items():
            if c.get_button(idx):
                st.dirs.add(n)

    def _read_raw(self, st):
        js = self.js
        na, nb = js.get_numaxes(), js.get_numbuttons()

        def ax(i):
            return js.get_axis(i) if i < na else 0.0

        st.lx, st.ly = ax(RAW_AXES['lx']), ax(RAW_AXES['ly'])
        st.rx, st.ry = ax(RAW_AXES['rx']), ax(RAW_AXES['ry'])
        st.lt, st.rt = max(0.0, ax(RAW_AXES['lt'])), max(0.0, ax(RAW_AXES['rt']))
        for n, i in self.raw_buttons.items():
            if i < nb and js.get_button(i):
                st.buttons.add(n)
        if js.get_numhats() > 0:
            hx, hy = js.get_hat(0)
            if hy == 1:
                st.dirs.add("up")
            elif hy == -1:
                st.dirs.add("down")
            if hx == -1:
                st.dirs.add("left")
            elif hx == 1:
                st.dirs.add("right")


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
        if QGuiApplication.platformName() == "xcb":
            flags |= Qt.WindowType.X11BypassWindowManagerHint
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
        self.pad = PadReader()

        self.enabled = False
        self.current_app = None
        self._armed = False
        self._suspended = False

        self._prev_buttons = set()
        self._left_down = False
        self._right_down = False
        self._dir_next = {}
        self._osk_dir_next = {}
        self._fx = self._fy = 0.0     # resti sub-pixel del movimento
        self._scroll_v = 0.0
        self._scroll_h = 0.0
        self._exit_since = None
        self._exit_done = False
        self._toggle_since = None
        self._toggle_done = False
        self._last_time = time.perf_counter()

        self._be = None                 # backend di input (creato al primo uso)
        self._be_error = None
        self._pending_enable = False    # in attesa del consenso del portale (Wayland)
        self._asked_permission = False
        self._osk = None
        self._toast_label = None
        self._toast_timer = None

        self._timer = None
        if pygame is not None:
            self._timer = QTimer()
            self._timer.timeout.connect(self._tick)
            self._timer.start(TICK_MS)

    # ------------------------------------------------------------------
    # Backend di input
    # ------------------------------------------------------------------
    def _ensure_backend(self):
        """Crea il backend alla prima necessità. Ritorna True se utilizzabile ora."""
        if self._be is not None:
            if self._be.error:
                self._be_error = self._be.error
                self._be.close()
                self._be = None
                return False
            return self._be.ready
        be, errors = ib.create_backend()
        if be is None:
            self._be_error = "; ".join(errors) or "no input backend available"
            print(f"⚠️ GamepadMouse: nessun backend di input: {self._be_error}")
            self._offer_uinput_permission()
            return False
        self._be = be
        self._be_error = None
        return be.ready

    def _offer_uinput_permission(self):
        """Ultima spiaggia: un solo dialog di sistema per abilitare uinput (senza riavvio)"""
        if self._asked_permission or not ib.can_grant_uinput():
            return
        self._asked_permission = True
        from PyQt6.QtWidgets import QMessageBox
        r = QMessageBox.question(
            self.launcher, "Gamepad as mouse",
            "Using the gamepad as a mouse needs a one-time system permission.\n"
            "Do you want to grant it now?")
        if r == QMessageBox.StandardButton.Yes and ib.grant_uinput_access():
            self._be_error = None
            self._ensure_backend()

    def _key(self, code, down):
        self._be.key(code, down)

    def _tap(self, code):
        self._be.tap(code)

    def _combo(self, modifier, code):
        self._be.combo(modifier, code)

    # ------------------------------------------------------------------
    # API pubblica
    # ------------------------------------------------------------------
    def is_controlling(self):
        """True se il joypad sta pilotando il mouse (il launcher deve ignorare il joypad)"""
        return self.enabled and not self._suspended

    def on_app_launch(self, app=None):
        """Priorità: scelta salvata per l'app > default globale 'gamepad_mouse_default' (False)."""
        self.current_app = app
        default = self.launcher.config_data.get('gamepad_mouse_default', False)
        want = bool(app.get('gamepad_mouse', default)) if app else default
        if want:
            self.enable()
        else:
            self.disable(notify=False)

    def on_app_close(self):
        self.disable(notify=False)
        self.current_app = None

    def enable(self, notify=True):
        """Ritorna True se la modalità è attiva"""
        if self.enabled:
            return True
        if not self._ensure_backend():
            if self._be is not None and not self._be.ready and not self._be.error:
                # portale Wayland: il sistema sta chiedendo il consenso
                self._pending_enable = True
                self._toast("🎮 Confirm the system prompt to use the gamepad as a mouse")
            else:
                self._toast(f"🎮 Mouse Mode unavailable: {self._be_error}")
            return False
        self._pending_enable = False
        self.enabled = True
        self._armed = False
        self._fx = self._fy = 0.0
        if notify:
            self._toast("🎮 Mouse Mode ACTIVATED   (LT+RT to turn it off)")
        return True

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
        elif not self.enable(notify=False):
            return
        self._armed = False        # ignora i trigger finché non vengono rilasciati
        name = self._remember_choice()
        state = "ACTIVATED" if self.enabled else "DEACTIVATED"
        suffix = f" for {name} (remembered)" if name else ""
        self._toast(f"🎮 Mouse Mode {state}{suffix}")

    def _remember_choice(self):
        app = self.current_app
        if not app:
            return None
        try:
            key = (app.get('name'), app.get('path'))
            for lst in (getattr(self.launcher, 'apps', []),
                        getattr(self.launcher, '_all_apps_backup', [])):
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
        if self._be is not None:
            self._release_all()
        self._hide_osk()
        if self._be is not None:
            try:
                self._be.close()
            except Exception:
                pass
            self._be = None

    # ------------------------------------------------------------------
    # Loop principale
    # ------------------------------------------------------------------
    def _tick(self):
        if self._pending_enable and self._be is not None:
            if self._be.error:
                self._pending_enable = False
                self._toast(f"🎮 Mouse Mode unavailable: {self._be.error}")
            elif self._be.ready:
                self._pending_enable = False
                self.enable()

        js = getattr(self.jm, 'joystick', None)
        self.pad.attach(js)
        if js is None:
            return

        try:
            pygame.event.pump()
            now = time.perf_counter()
            dt = min(now - self._last_time, 0.05)
            self._last_time = now
            st = self.pad.read()

            # Toggle manuale: LT + RT tenuti per TOGGLE_HOLD_SECONDS (sempre attivo)
            if st.lt > 0.5 and st.rt > 0.5:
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
            if not self._armed:
                if st.buttons or st.dirs or st.lt > 0.5 or st.rt > 0.5:
                    self._prev_buttons = set(st.buttons)
                    return
                self._armed = True

            edge = st.buttons - self._prev_buttons
            self._prev_buttons = set(st.buttons)
            back_held = 'back' in st.buttons

            self._handle_exit_combo(st, now)

            if self._osk is not None and self._osk.is_open:
                self._handle_osk(st, edge, now)
                return

            self._handle_buttons(st, edge, back_held)
            self._repeat_dirs(st.dirs, self._dir_next, now, self._arrow_key)
            self._handle_cursor(st, dt)
            self._handle_scroll(st, dt)

        except Exception as e:
            print(f"⚠️ GamepadMouse error: {e}")

    # ------------------------------------------------------------------
    # Handler
    # ------------------------------------------------------------------
    def _handle_buttons(self, st, edge, back_held):
        # Click sinistro (A oppure RT, ma RT+LT = intento di toggle) - tenuto = drag
        left = 'a' in st.buttons or (st.rt > 0.5 and st.lt <= 0.5)
        if left != self._left_down:
            self._key(ib.BTN_LEFT, left)
        self._left_down = left

        # Click destro (B), tranne quando Back è tenuto (Back+B = Alt+F4)
        right = 'b' in st.buttons and not back_held
        if right != self._right_down:
            self._key(ib.BTN_RIGHT, right)
        self._right_down = right

        if 'b' in edge and back_held:
            self._combo(ib.KEY_LEFTALT, ib.KEY_F4)
        if 'x' in edge:
            self._tap(ib.KEY_ESC)
        if 'y' in edge:
            self._show_osk()
        if 'lb' in edge:
            self._combo(ib.KEY_LEFTALT, ib.KEY_LEFT)       # Indietro
        if 'rb' in edge:
            self._tap(ib.KEY_SPACE)
        if 'start' in edge and not back_held:
            self._tap(ib.KEY_ENTER)

    def _arrow_key(self, name):
        self._tap({"up": ib.KEY_UP, "down": ib.KEY_DOWN,
                   "left": ib.KEY_LEFT, "right": ib.KEY_RIGHT}[name])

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
                store[name] = now + 0.40
            elif now >= nxt:
                fn(name)
                store[name] = now + 0.09

    def _handle_cursor(self, st, dt):
        x, y = st.lx, st.ly
        mag = (x * x + y * y) ** 0.5
        if mag < DEADZONE:
            return

        norm = (min(mag, 1.0) - DEADZONE) / (1.0 - DEADZONE)
        out = norm * norm
        vx, vy = x / mag * out, y / mag * out

        screen_w = QApplication.primaryScreen().geometry().width()
        speed = CURSOR_SPEED * (screen_w / 1920.0)
        if st.lt > 0.5:
            speed *= SLOW_FACTOR

        self._fx += vx * speed * dt
        self._fy += vy * speed * dt
        dx, dy = int(self._fx), int(self._fy)      # parte intera, il resto si accumula
        self._fx -= dx
        self._fy -= dy
        if dx or dy:
            self._be.move_rel(dx, dy)

    @staticmethod
    def _scroll_amount(v):
        if abs(v) < SCROLL_DEADZONE:
            return 0.0
        norm = (abs(v) - SCROLL_DEADZONE) / (1.0 - SCROLL_DEADZONE)
        return (norm if v > 0 else -norm) * SCROLL_SPEED

    def _handle_scroll(self, st, dt):
        self._scroll_v += self._scroll_amount(st.ry) * dt * -1   # stick giù = scroll giù
        self._scroll_h += self._scroll_amount(st.rx) * dt

        v, h = int(self._scroll_v), int(self._scroll_h)
        if v or h:
            self._scroll_v -= v
            self._scroll_h -= h
            self._be.wheel(v, h)      # unità hi-res (120 = una tacca)

    def _handle_exit_combo(self, st, now):
        if 'back' in st.buttons and 'start' in st.buttons:
            if self._exit_since is None:
                self._exit_since = now
            elif now - self._exit_since >= EXIT_HOLD_SECONDS and not self._exit_done:
                self._exit_done = True
                self._return_to_launcher()
        else:
            self._exit_since = None
            self._exit_done = False

    # ------------------------------------------------------------------
    # Tastiera su schermo
    # ------------------------------------------------------------------
    def _show_osk(self):
        if self._osk is None:
            self._osk = GamepadOSK(self._osk_send)
        self._release_all()
        self._osk_dir_next.clear()
        self._osk.show_osk()

    def _hide_osk(self):
        if self._osk is not None:
            self._osk.hide_osk()

    def _osk_send(self, kind, value):
        if kind == 'text':
            self._type_text(value)
        elif value == OSK_VK_BACKSPACE:
            self._tap(ib.KEY_BACKSPACE)
        elif value == OSK_VK_RETURN:
            self._tap(ib.KEY_ENTER)
        elif value == OSK_VK_SPACE:
            self._tap(ib.KEY_SPACE)

    def _handle_osk(self, st, edge, now):
        osk = self._osk
        active = set(st.dirs)
        if abs(st.lx) >= abs(st.ly):
            if st.lx > 0.6:
                active.add("right")
            elif st.lx < -0.6:
                active.add("left")
        else:
            if st.ly > 0.6:
                active.add("down")
            elif st.ly < -0.6:
                active.add("up")
        self._repeat_dirs(active, self._osk_dir_next, now, osk.move_selection)

        if 'a' in edge:
            osk.press_selected()
        if 'b' in edge:
            osk.hide_osk()
        if 'x' in edge:
            self._tap(ib.KEY_BACKSPACE)
        if 'y' in edge:
            osk.hide_osk()           # Y apre la tastiera, Y la richiude
        if 'rb' in edge:
            osk.toggle_shift()       # RB / R1 = Maiuscolo
        if 'start' in edge:
            self._tap(ib.KEY_ENTER)

    # --- scrittura caratteri: ogni backend rispetta il layout nel modo migliore ---
    def _type_text(self, text):
        self._be.type_text(text)

    # ------------------------------------------------------------------
    # Azioni
    # ------------------------------------------------------------------
    def _return_to_launcher(self):
        """Uscita di emergenza: disattiva il mouse e riporta il launcher in primo piano.
        Quando il launcher torna attivo, check_window_focus() chiude lo stato dell'app."""
        self.disable(notify=False)
        try:
            self.launcher.showFullScreen()
            wm = getattr(self.launcher, 'window_manager', None)
            if wm is not None and hasattr(wm, '_ensure_foreground_linux'):
                QTimer.singleShot(50, lambda: wm._ensure_foreground_linux(True))
            else:
                QTimer.singleShot(100, self._focus_launcher)
        except Exception as e:
            print(f"⚠️ Cannot restore launcher: {e}")

    def _focus_launcher(self):
        self.launcher.raise_()
        self.launcher.activateWindow()
        self.launcher.setFocus()

    def _release_all(self):
        """Rilascia click e tasti eventualmente rimasti premuti"""
        if self._be is not None:
            try:
                if self._left_down:
                    self._key(ib.BTN_LEFT, False)
                if self._right_down:
                    self._key(ib.BTN_RIGHT, False)
            except Exception as e:
                print(f"⚠️ release error: {e}")
        self._left_down = self._right_down = False
        self._dir_next.clear()
        self._scroll_v = self._scroll_h = 0.0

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
            # tempo di permanenza fermo = 3500 ms (+ durata dello scorrimento in entrata)
            self._toast_timer.start(3500 + _Toast.SLIDE_IN_MS)
        except Exception as e:
            print(f"⚠️ Toast error: {e}")
