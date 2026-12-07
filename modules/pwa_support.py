"""
pwa_support.py - Supporto alle PWA installate da Brave / Chrome / Edge.

Una PWA non ha un proprio .exe: si lancia con
    brave.exe --profile-directory="Default" --app-id=<id>
Questo modulo:
  - riconosce le PWA nel registro di Windows (detect_pwa)
  - costruisce il comando di avvio (build_command)
  - capisce quando la finestra della PWA viene chiusa (PWAWindowTracker),
    perche' il PID del browser non e' affidabile: se Brave e' gia' aperto il
    processo lanciato passa il comando all'istanza esistente e termina subito.
"""
import os
import re
import time
import ctypes
import shlex

import psutil

_IS_WIN = os.name == "nt"
_user32 = ctypes.windll.user32 if _IS_WIN else None

_ICON_RE = re.compile(
    r"(?i)\\User Data\\(?P<profile>[^\\]+)\\Web Applications\\_crx_(?P<id>[a-p]{32})\\")
_UNINST_ID_RE = re.compile(r"(?i)--uninstall-app-id=([a-p]{32})")
_PROFILE_RE = re.compile(r'(?i)--profile-directory=(?:"([^"]+)"|(\S+))')
_BROWSERS = ("brave.exe", "chrome.exe", "msedge.exe")


def _candidate_browser_paths(user_data_hint: str):
    """Percorsi standard del browser, scelti in base alla cartella 'User Data' dell'icona."""
    low = user_data_hint.lower()
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    if "bravesoftware" in low:
        rel, exe = r"BraveSoftware\Brave-Browser\Application", "brave.exe"
    elif "\\google\\chrome" in low:
        rel, exe = r"Google\Chrome\Application", "chrome.exe"
    elif "\\microsoft\\edge" in low:
        rel, exe = r"Microsoft\Edge\Application", "msedge.exe"
    else:
        return []
    return [os.path.join(b, rel, exe) for b in (pf, pf86, local) if b]


def detect_pwa(name: str, icon_path: str, uninstall_string: str):
    """
    Se la voce del registro e' una PWA ritorna {'path': <browser.exe>, 'args': '...'},
    altrimenti None. Si basa su due indizi (basta uno):
      - UninstallString con --uninstall-app-id=<id>  (+ --profile-directory)
      - DisplayIcon in ...\\User Data\\<profilo>\\Web Applications\\_crx_<id>\\
    """
    icon_path = icon_path or ""
    uninstall_string = uninstall_string or ""

    m_icon = _ICON_RE.search(icon_path)
    m_id = _UNINST_ID_RE.search(uninstall_string)
    app_id = (m_id.group(1) if m_id else (m_icon.group("id") if m_icon else None))
    if not app_id:
        return None

    profile = "Default"
    m_prof = _PROFILE_RE.search(uninstall_string)
    if m_prof:
        profile = m_prof.group(1) or m_prof.group(2)
    elif m_icon:
        profile = m_icon.group("profile")

    # eseguibile del browser: prima dalla UninstallString, poi dai percorsi standard
    browser = None
    for token in re.findall(r'"([^"]+\.exe)"|(\S+\.exe)', uninstall_string, re.I):
        cand = token[0] or token[1]
        if os.path.basename(cand).lower() in _BROWSERS and os.path.exists(cand):
            browser = cand
            break
    if not browser:
        for cand in _candidate_browser_paths(icon_path):
            if os.path.exists(cand):
                browser = cand
                break
    if not browser:
        return None

    return {"path": browser,
            "args": f'--profile-directory="{profile}" --app-id={app_id}'}


def build_command(app: dict):
    """Comando per subprocess.Popen (senza shell) di un'app con 'args'."""
    path, args = app["path"], app.get("args", "")
    if _IS_WIN:
        return f'"{path}" {args}'
    return [path] + shlex.split(args)


# ------------------------------------------------------------------ tracking
def _browser_windows(exe_base: str):
    """[(hwnd, titolo)] delle finestre top-level visibili del browser indicato."""
    if _user32 is None:
        return []
    result, pid_names = [], {}
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd, _):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            length = _user32.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            cls = ctypes.create_unicode_buffer(64)
            _user32.GetClassNameW(hwnd, cls, 64)
            if cls.value != "Chrome_WidgetWin_1":
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, title, length + 1)
            pid = ctypes.c_ulong()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in pid_names:
                try:
                    pid_names[pid.value] = psutil.Process(pid.value).name().lower()
                except Exception:
                    pid_names[pid.value] = ""
            if pid_names[pid.value] == exe_base:
                result.append((hwnd, title.value))
        except Exception:
            pass
        return True

    _user32.EnumWindows(enum_proc(callback), 0)
    return result


class PWAWindowTracker:
    """Stessa interfaccia di UWPProcessTracker: is_finished()."""
    GRACE_SECONDS = 25   # tempo massimo per veder comparire la finestra

    def __init__(self, name: str, browser_path: str):
        self.name = name.lower()
        self.exe = os.path.basename(browser_path).lower()
        self.before = {h for h, _ in _browser_windows(self.exe)}  # finestre gia' aperte
        self.start = time.time()
        self.hwnd = None

    def is_finished(self) -> bool:
        if _user32 is None:
            return True
        if self.hwnd is not None:   # finestra trovata: finito quando sparisce
            return not (_user32.IsWindow(self.hwnd) and _user32.IsWindowVisible(self.hwnd))

        wins = _browser_windows(self.exe)
        new = [w for w in wins if w[0] not in self.before]
        pick = (next((w for w in new if self.name in w[1].lower()), None)
                or (new[0] if new else None)
                or next((w for w in wins if self.name in w[1].lower()), None))
        if pick:
            self.hwnd = pick[0]
            return False
        return time.time() - self.start > self.GRACE_SECONDS
