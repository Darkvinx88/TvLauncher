"""
Gamepad OSK Module
Tastiera su schermo pilotata dal joypad.

- Non prende mai il focus: i tasti vengono inviati all'app in primo piano
  (la scrittura la fa gamepad_mouse tramite la callback key_cb).
- La navigazione/pressione dei tasti è gestita da GamepadMouse.
"""

from PyQt6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QPainter
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

VK_BACK = 0x08
VK_RETURN = 0x0D
VK_SPACE = 0x20


class GamepadOSK(QWidget):
    """key_cb(kind, value): kind = 'text' (stringa da scrivere) oppure 'vk' (virtual key)"""

    def __init__(self, key_cb):
        super().__init__()
        self.key_cb = key_cb
        self.shift = False
        self.symbols = False
        self.row = 1
        self.col = 0
        self._rows = []     # [[{'label','kind','value','cx','lbl'}, ...], ...]
        self._labels = []

        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                 Qt.WindowType.WindowStaysOnTopHint |
                 Qt.WindowType.WindowDoesNotAcceptFocus)
        if QGuiApplication.platformName() == "xcb":
            # X11: la finestra resta sopra anche alle app a schermo intero e non
            # prende mai il focus (il window manager la ignora)
            flags |= Qt.WindowType.X11BypassWindowManagerHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        screen_w = QApplication.primaryScreen().geometry().width()
        self.unit = max(48, screen_w // 30)
        self.gap = max(4, self.unit // 10)
        self.pad = self.unit // 2

        # animazione di scorrimento dal basso (entrata ease-out, uscita ease-in)
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.finished.connect(self._on_anim_finished)
        self._leaving = False
        self._rest = QPoint(0, 0)
        self._build()

    # Sfondo semi-trasparente dietro tutti i tasti (disegnato a mano: affidabile
    # anche su finestre translucide senza focus)
    BG_COLOR = QColor(8, 8, 12, 215)         # alpha 0-255: più alto = più opaco
    BORDER_COLOR = QColor(255, 255, 255, 40)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(self.BG_COLOR)
        p.setPen(self.BORDER_COLOR)
        p.drawRoundedRect(rect, self.pad, self.pad)
        p.end()

    # ------------------------------------------------------------------
    def _layout(self):
        def T(c):
            return (c, 'text', c, 1)

        def letters(chars):
            return [T(c.upper() if self.shift else c) for c in chars]

        digits = [T(c) for c in "1234567890"] + [("⌫", 'vk', VK_BACK, 1.5)]

        if not self.symbols:
            r1 = letters("qwertyuiop")
            r2 = letters("asdfghjkl") + [T("'")]
            r3 = [("⇧", 'shift', None, 1.5)] + letters("zxcvbnm") + [T(","), T(".")]
            sym_label = "?123"
        else:
            r1 = [T(c) for c in '!"$%&/()=?']
            r2 = [T(c) for c in "@#+*_-:;<>"]
            r3 = [("abc", 'sym', None, 1.5)] + [T(c) for c in "[]{}|~^\\,"]
            sym_label = "abc"

        r4 = [(sym_label, 'sym', None, 1.5), T("@"),
              ("Space", 'vk', VK_SPACE, 5), T("-"),
              ("Enter", 'vk', VK_RETURN, 1.5), ("✕", 'close', None, 1)]
        return [digits, r1, r2, r3, r4]

    def _build(self):
        for lbl in self._labels:
            lbl.deleteLater()
        self._labels = []
        self._rows = []

        layout = self._layout()
        max_units = max(sum(k[3] for k in row) for row in layout)
        width = int(max_units * self.unit) + 2 * self.pad
        height = len(layout) * self.unit + 2 * self.pad
        self.setFixedSize(width, height)

        font_px = int(self.unit * 0.38)
        for r, row in enumerate(layout):
            row_units = sum(k[3] for k in row)
            x = (width - row_units * self.unit) / 2
            y = self.pad + r * self.unit
            cells = []
            for label, kind, value, units in row:
                w = int(units * self.unit - self.gap)
                lbl = QLabel(label, self)
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl.setGeometry(int(x), int(y), w, self.unit - self.gap)
                lbl.setProperty("fs", font_px)
                lbl.show()
                self._labels.append(lbl)
                cells.append({'label': label, 'kind': kind, 'value': value,
                              'cx': x + w / 2, 'lbl': lbl})
                x += units * self.unit
            self._rows.append(cells)

        self.row = min(self.row, len(self._rows) - 1)
        self.col = min(self.col, len(self._rows[self.row]) - 1)
        self._refresh()

    def _refresh(self):
        fs = int(self.unit * 0.38)
        radius = self.unit // 5
        for r, row in enumerate(self._rows):
            for c, key in enumerate(row):
                bg = "rgba(70,70,80,235)"
                if key['kind'] == 'shift' and self.shift:
                    bg = "#8338ec"
                if r == self.row and c == self.col:
                    bg = "#3a86ff"
                key['lbl'].setStyleSheet(
                    f"background:{bg}; color:white; border-radius:{radius}px; "
                    f"font-size:{fs}px; font-weight:600;")

    # ------------------------------------------------------------------
    # API usata da GamepadMouse
    # ------------------------------------------------------------------
    SLIDE_IN_MS = 380
    SLIDE_OUT_MS = 300

    @property
    def is_open(self):
        """True se la tastiera è visibile e non sta uscendo"""
        return self.isVisible() and not self._leaving

    def show_osk(self):
        """Sale dal bordo inferiore dello schermo fino alla posizione di riposo (ease-out)"""
        geo = QApplication.primaryScreen().geometry()
        self._rest = QPoint(geo.center().x() - self.width() // 2,
                            geo.bottom() - self.height() - 60)
        self.row, self.col = 1, 0
        self._refresh()
        start = self.pos() if self.isVisible() else QPoint(self._rest.x(), geo.bottom() + 1)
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

    def hide_osk(self):
        """Scende fuori dallo schermo (ease-in) e si nasconde"""
        if not self.isVisible() or self._leaving:
            return
        self._anim.stop()
        self._leaving = True
        bottom = QApplication.primaryScreen().geometry().bottom()
        self._anim.setStartValue(self.pos())
        self._anim.setEndValue(QPoint(self.x(), bottom + 1))
        self._anim.setDuration(self.SLIDE_OUT_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.start()

    def _on_anim_finished(self):
        if self._leaving:
            self._leaving = False
            self.hide()

    def move_selection(self, direction):
        if direction == "left":
            self.col = max(0, self.col - 1)
        elif direction == "right":
            self.col = min(len(self._rows[self.row]) - 1, self.col + 1)
        elif direction in ("up", "down"):
            cx = self._rows[self.row][self.col]['cx']
            new_row = self.row + (-1 if direction == "up" else 1)
            new_row = min(max(new_row, 0), len(self._rows) - 1)
            if new_row != self.row:
                self.row = new_row
                cells = self._rows[new_row]
                self.col = min(range(len(cells)), key=lambda i: abs(cells[i]['cx'] - cx))
        self._refresh()

    def press_selected(self):
        key = self._rows[self.row][self.col]
        kind = key['kind']
        if kind == 'text':
            self.key_cb('text', key['value'])
            if self.shift:               # shift "one-shot"
                self.shift = False
                self._build()
        elif kind == 'vk':
            self.key_cb('vk', key['value'])
        elif kind == 'shift':
            self.toggle_shift()
        elif kind == 'sym':
            self.symbols = not self.symbols
            self._build()
        elif kind == 'close':
            self.hide_osk()

    def toggle_shift(self):
        self.shift = not self.shift
        self._build()
