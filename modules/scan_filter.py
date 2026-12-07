"""
scan_filter.py - Filtro e pulizia dei risultati del Program Scanner.

Uso:
    from modules.scan_filter import ScanFilter
    flt = ScanFilter(user_rules_file=USER_DATA_DIR / "scanner_filters.json")
    programs = flt.process(programs)          # filtra + pulisce nomi + deduplica
"""
import os
import re
import json
from pathlib import Path

# ---------------------------------------------------------------- default rules
DEFAULT_RULES = {
    # parole che, se presenti nel NOME del programma, lo escludono
    "name_keywords": [
        "uninstall", "un-install", "uninstaller", "disinstalla", "rimuovi",
        "updater", "update", "aggiornamento", "installer", "setup",
        "redistributable", "runtime", "sdk", "driver", "hal", "prerequisites",
        "documentation", "readme", "release notes", "manual", "guida",
        "reset", "repair", "configuration tool", "crash", "activation",
        "autostart", "command prompt", "developer powershell",
        "native tools", "cross tools", "debuggable", "developer pack",
        "component", "systemwide", "idle (", "module docs", "cert kit", "start screen",
        "start menu settings", "silent", "systemwide", "wasapi mode", "(create new", "(show ",
        "(reset ", "(rewire", "skinned", "nuovo documento", "nuova presentazione",
        "nuovo foglio", "nuovo pdf",
    ],
    # nome file .exe (match esatto, minuscolo)
    "exe_names": [
        "unins000.exe", "unins001.exe", "uninstall.exe", "uninst.exe",
        "setup.exe", "update.exe", "updater.exe", "msiexec.exe",
        "vswhere.exe", "nefconw.exe", "activation.exe", "activationmanager3.exe",
        "crashpad_handler.exe", "notification_helper.exe", "explorer.exe",
        "deluge-console.exe", "encoderserver.exe", "desktopoverlayhost.exe",
        "wiselogs.exe", "dotnet.exe", "7z.exe", "git-cmd.exe", "git-gui.exe",
        "ahk2exe.exe", "python.exe", "pythonw.exe",
    ],
    # pattern (regex, case-insensitive) sul nome del file .exe
    "exe_patterns": [
        r"unins\d*\.exe$", r"uninst", r"setup", r"install", r"updat",
        r"vc_?redist", r"redist", r"crash", r"helper", r"bootstrap",
        r"svc", r"service", r"server\.exe$", r"container", r"agent",
        r"stub", r"watchdog", r"tray", r"systray", r"starter",
        r"^aac.*\.exe$", r"windowsdesktop-runtime", r"dotnet-", r"ndp\d+",
        r"winsdksetup", r"offlinepackageinstaller", r"networkblocker",
        r"\.bundle\\",
    ],
    # sottostringhe di percorso (minuscolo) che escludono il programma
    "path_contains": [
        "\\windows\\", "\\package cache\\", "\\installer\\", "\\uninstall\\",
        "\\_uninstaller\\", "\\common files\\", "\\windowsapps\\deleted",
        "\\winget\\packages\\", "\\programdata\\microsoft\\",
        "/usr/libexec/", "/usr/share/doc/",
    ],
    # package UWP da escludere (sottostringa del path shell:AppsFolder\...)
    "uwp_contains": [
        "webexperiencehost", "ppiprojection", "windowsbackup",
        "microsoft.24183918ccda", "realtekaudiocontrol", "sechealthui",
        "powershell", "windowsterminal", "windowscalculator", "windowsnotepad",
        "microsoft.paint", "microsoft.screensketch", "windowscamera",
        "microsoftsolitaire", "idle", "pythonsoftwarefoundation",
    ],
    # Linux: categorie .desktop che indicano roba di sistema (sempre escluse)
    "categories_exclude": [
        "settings", "desktopsettings", "hardwaresettings", "x-gnome-settings-panel",
        "packagemanager", "monitor", "security", "screensaver", "accessibility",
        "core", "documentation", "consoleonly", "x-xfce-settingsdialog",
        "x-xfce-toplevel", "x-kde-systemsettings",
    ],
    # Linux: se una voce ha categorie, resta solo se ne ha almeno una di queste.
    # Per disattivare la selezione aggiungi "*" nel file scanner_filters.json
    "categories_require_any": [
        "audiovideo", "audio", "video", "player", "game", "webbrowser", "tv",
        "emulator", "instantmessaging", "videoconference",
    ],
    # whitelist: queste voci (nome, minuscolo, dopo clean) non vengono mai scartate
    "always_keep_names": [],
}

# ---------------------------------------------------------------- helpers
_VERSION_RE = re.compile(
    r"\s+(?:v|ver\.?|version(?:e)?)?\s*\d+(?:\.\d+)+(?:[+\-][\w.]+)?",
    re.IGNORECASE,
)
_ARCH_RE = re.compile(r"\s*\((?:x64|x86|64-?bit|32-?bit|amd64)\)", re.IGNORECASE)
_VERSION_WORD_RE = re.compile(r"\s+version(?:e)?\s*$", re.IGNORECASE)


def clean_name(name: str) -> str:
    """'FreeTube 0.26.0' -> 'FreeTube', '7-Zip 26.06 (x64)' -> '7-Zip'"""
    n = _ARCH_RE.sub("", name)
    n = _VERSION_RE.sub("", n)
    n = _VERSION_WORD_RE.sub("", n)
    return re.sub(r"\s{2,}", " ", n).strip() or name.strip()


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.normpath(p)) if p else ""


class ScanFilter:
    def __init__(self, user_rules_file=None):
        self.rules = {k: list(v) for k, v in DEFAULT_RULES.items()}
        self.user_rules_file = Path(user_rules_file) if user_rules_file else None
        self._load_user_rules()
        self._compile()

    # ----- user-editable rules (merge, non sostituzione)
    def _load_user_rules(self):
        if not self.user_rules_file:
            return
        if not self.user_rules_file.exists():
            try:  # crea un file di esempio che l'utente puo' modificare
                self.user_rules_file.write_text(json.dumps(
                    {k: [] for k in DEFAULT_RULES}, indent=2), encoding="utf-8")
            except Exception:
                pass
            return
        try:
            data = json.loads(self.user_rules_file.read_text(encoding="utf-8"))
            for k, v in data.items():
                if k in self.rules and isinstance(v, list):
                    self.rules[k].extend(str(x) for x in v)
        except Exception as e:
            print(f"scanner_filters.json non valido: {e}")

    def _compile(self):
        self._exe_names = {x.lower() for x in self.rules["exe_names"]}
        self._exe_re = [re.compile(p, re.IGNORECASE) for p in self.rules["exe_patterns"]]
        self._keep = {x.lower() for x in self.rules["always_keep_names"]}
        self._cat_exclude = {x.lower() for x in self.rules["categories_exclude"]}
        self._cat_allow = {x.lower() for x in self.rules["categories_require_any"]}
        kws = sorted(self.rules["name_keywords"], key=len, reverse=True)
        # parole intere per le keyword corte (evita 'hal' in 'Shall'), substring per le altre
        parts = [(r"\b" + re.escape(k) + r"\b") if len(k) <= 4 else re.escape(k)
                 for k in kws]
        self._name_re = re.compile("|".join(parts), re.IGNORECASE)

    # ----- singola voce
    def is_junk(self, entry: dict) -> bool:
        if entry.get("pwa"):          # le PWA sono sempre app valide
            return False
        name = entry.get("name", "")
        path = entry.get("path", "")
        if clean_name(name).lower() in self._keep:
            return False
        cats = [str(c).lower() for c in entry.get("categories", [])]
        if cats:                                   # solo voci Linux (.desktop)
            if any(c in self._cat_exclude for c in cats):
                return True
            if self._cat_allow and "*" not in self._cat_allow \
                    and not any(c in self._cat_allow for c in cats):
                return True
        if self._name_re.search(name):
            return True
        if path.lower().startswith("shell:appsfolder"):
            low = path.lower()
            return any(u in low for u in self.rules["uwp_contains"])
        low = path.lower()
        if re.match(r"^[a-z]:[\\/]", low) or low.startswith("\\\\"):
            target = low                       # Windows: il path e' solo l'exe (puo' avere spazi)
        else:
            parts = low.split()                # Linux: 'path' e' un comando completo, conta solo l'eseguibile
            target = parts[0] if parts else low
        if any(s in target for s in self.rules["path_contains"]):
            return True
        exe = re.split(r"[\\/]", target)[-1]
        if exe in self._exe_names:
            return True
        if any(r.search(exe) or r.search(target) for r in self._exe_re):
            return True
        return False

    # ----- pulizia nomi + deduplica (comune a process e split)
    def _clean_dedupe(self, programs: list) -> list:
        cleaned = []
        for p in programs:
            q = {k: v for k, v in p.items() if k != "hidden"}
            q["name"] = clean_name(p["name"])
            cleaned.append(q)

        # dedup per eseguibile (+ argomenti): tieni il nome piu' corto
        groups = {}
        for p in cleaned:
            groups.setdefault((_norm_path(p["path"]), p.get("args", "")), []).append(p)
        result = [min(g, key=lambda x: (len(x["name"]), x["name"].lower()))
                  for g in groups.values()]

        # dedup per nome (stesso nome, exe diversi: tieni il primo)
        seen, final = set(), []
        for p in sorted(result, key=lambda x: x["name"].lower()):
            k = p["name"].lower()
            if k in seen:
                continue
            seen.add(k)
            final.append(p)
        return final

    # ----- solo le app valide (come prima)
    def process(self, programs: list) -> list:
        return self._clean_dedupe([p for p in programs if not self.is_junk(p)])

    # ----- tutto, con flag: 'hidden' False = app, True = "altre voci" (scartate dal filtro)
    def split(self, programs: list) -> list:
        good = [p for p in programs if not self.is_junk(p)]
        junk = [p for p in programs if self.is_junk(p)]
        kept = self._clean_dedupe(good)
        taken_paths = {(_norm_path(p["path"]), p.get("args", "")) for p in kept}
        taken_names = {p["name"].lower() for p in kept}
        others = []
        for p in self._clean_dedupe(junk):
            if (_norm_path(p["path"]), p.get("args", "")) in taken_paths \
                    or p["name"].lower() in taken_names:
                continue                      # gia' rappresentata da un'app valida
            others.append(p)
        for p in kept:
            p["hidden"] = False
        for p in others:
            p["hidden"] = True
        return kept + others
