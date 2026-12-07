"""
Program Scanner Module
Handles scanning installed programs and displaying them in a dialog
"""

import os
import json
import platform
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
    QLineEdit, QPushButton, QListWidget, QListWidgetItem
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize, QFileInfo
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QFileIconProvider, QCheckBox

from modules.scan_filter import ScanFilter
from modules.pwa_support import detect_pwa

# Detect OS
IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    import winreg


class ProgramScanner(QThread):
    """Background thread per scansionare i programmi installati CON icone"""
    program_found = pyqtSignal(dict)
    scan_complete = pyqtSignal()
    progress_update = pyqtSignal(str)

    def __init__(self, rules_file=None):
        super().__init__()
        self.rules_file = rules_file
        self._found = []

    def _extract_icon_from_exe(self, exe_path):
        """Estrae l'icona da un file exe usando QFileIconProvider (con trasparenza)"""
        try:
            provider = QFileIconProvider()
            file_info = QFileInfo(exe_path)
            icon = provider.icon(file_info)
            
            if not icon.isNull():
                pixmap = icon.pixmap(32, 32)
                return pixmap
        except Exception as e:
            print(f"Error extracting icon from {exe_path}: {e}")
        
        return None
    
    def _find_best_exe(self, directory, app_name):
        """Trova l'exe migliore in una directory usando euristiche intelligenti"""
        if not os.path.isdir(directory):
            return None
        
        try:
            exe_files = []
            for f in os.listdir(directory):
                if f.lower().endswith('.exe'):
                    exe_files.append(f)
            
            if not exe_files:
                return None
            
            bad_keywords = [
                'unins', 'uninst', 'uninstall', 'setup', 'install', 'update', 
                'updater', 'launcher', 'crash', 'report', 'helper', 'service',
                'background', 'agent', 'stub', 'bootstrap', 'redist'
            ]
            
            good_exes = []
            for exe in exe_files:
                exe_lower = exe.lower()
                if not any(bad in exe_lower for bad in bad_keywords):
                    good_exes.append(exe)
            
            if not good_exes:
                return None
            
            app_name_clean = app_name.lower().replace(' ', '').replace('-', '').replace('_', '')
            
            for exe in good_exes:
                exe_clean = exe.lower().replace('.exe', '').replace(' ', '').replace('-', '').replace('_', '')
                if exe_clean == app_name_clean or app_name_clean in exe_clean:
                    return os.path.join(directory, exe)
            
            app_words = app_name.lower().split()
            for exe in good_exes:
                exe_lower = exe.lower()
                if any(word in exe_lower and len(word) > 3 for word in app_words):
                    return os.path.join(directory, exe)
            
            good_exes.sort(key=len)
            return os.path.join(directory, good_exes[0])
            
        except Exception as e:
            print(f"Error finding best exe in {directory}: {e}")
            return None

    def run(self):
        if IS_WINDOWS:
            self._scan_windows()
        else:
            self._scan_linux()

        self.progress_update.emit("Filtering results...")
        flt = ScanFilter(user_rules_file=self.rules_file)
        for prog in flt.split(self._found):
            self.program_found.emit(prog)

        self.scan_complete.emit()
    
    def _scan_windows(self):
        """Scansiona programmi Windows dal registro"""
        seen_names = set()

        registry_paths = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]

        for hkey, path in registry_paths:
            try:
                key = winreg.OpenKey(hkey, path)
                for i in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        subkey_name = winreg.EnumKey(key, i)
                        subkey = winreg.OpenKey(key, subkey_name)
                        try:
                            name = winreg.QueryValueEx(subkey, "DisplayName")[0].strip()
                        except:
                            winreg.CloseKey(subkey)
                            continue

                        exe_path = None
                        icon_path = None

                        try:
                            val = winreg.QueryValueEx(subkey, "DisplayIcon")[0]
                            icon_path = val.strip('"').split(',')[0]
                        except:
                            pass

                        # PWA di Brave/Chrome/Edge: si lanciano con --app-id, non hanno un exe proprio
                        pwa = None
                        try:
                            try:
                                unin = winreg.QueryValueEx(subkey, "UninstallString")[0]
                            except Exception:
                                unin = ""
                            pwa = detect_pwa(name, icon_path or "", unin)
                            if pwa:
                                exe_path = pwa["path"]
                        except Exception:
                            pwa = None

                        try:
                            val = winreg.QueryValueEx(subkey, "InstallLocation")[0].strip()
                            if val and not exe_path:
                                exe_path = self._find_best_exe(val, name)
                        except:
                            pass

                        if not exe_path:
                            try:
                                val = winreg.QueryValueEx(subkey, "UninstallString")[0]
                                if "unins" in val.lower():
                                    parts = val.split('"')
                                    for p in parts:
                                        if p.lower().endswith('.exe'):
                                            dir_path = os.path.dirname(p)
                                            exe_path = self._find_best_exe(dir_path, name)
                                            if exe_path:
                                                break
                            except:
                                pass

                        if name and exe_path and os.path.exists(exe_path):
                            if name.lower() not in seen_names:
                                seen_names.add(name.lower())
                                
                                self.progress_update.emit(f"Found: {name}")
                                final_icon = icon_path if icon_path and os.path.exists(icon_path) else exe_path
                                
                                icon_pixmap = None
                                if final_icon and os.path.exists(final_icon):
                                    if final_icon.lower().endswith('.exe'):
                                        icon_pixmap = self._extract_icon_from_exe(final_icon)
                                    else:
                                        from PyQt6.QtGui import QPixmap
                                        icon_pixmap = QPixmap(final_icon)
                                        if icon_pixmap.isNull():
                                            icon_pixmap = None
                                
                                program_data = {
                                    'name': name,
                                    'path': exe_path,
                                    'icon': final_icon,
                                    'icon_pixmap': icon_pixmap
                                }
                                if pwa:
                                    program_data['args'] = pwa['args']
                                    program_data['pwa'] = True
                                self._found.append(program_data)

                        winreg.CloseKey(subkey)
                    except:
                        continue
                winreg.CloseKey(key)
            except:
                continue

        # Start Menu shortcuts
        start_menu_paths = [
            os.path.join(os.environ.get('PROGRAMDATA', ''), 'Microsoft', 'Windows', 'Start Menu', 'Programs'),
            os.path.join(os.environ.get('APPDATA', ''), 'Microsoft', 'Windows', 'Start Menu', 'Programs'),
            os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
            os.path.join(os.environ.get("PUBLIC", "C:\\Users\\Public"), "Desktop"),
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)")
        ]
        for start_path in start_menu_paths:
            if start_path and os.path.exists(start_path):
                self.scan_shortcuts(start_path, seen_names)

        # App Microsoft Store (UWP)
        self._scan_uwp(seen_names)

    def _scan_uwp(self, seen_names):
        """Scansiona le app del Microsoft Store"""
        try:
            from modules.uwp_support import scan_uwp_apps
            from PyQt6.QtGui import QPixmap
            self.progress_update.emit("Scanning Microsoft Store apps...")
            for app in scan_uwp_apps():
                if app['name'].lower() in seen_names:
                    continue
                seen_names.add(app['name'].lower())
                pixmap = None
                if app['icon']:
                    pixmap = QPixmap(app['icon'])
                    if pixmap.isNull():
                        pixmap = None
                app['icon_pixmap'] = pixmap
                self.progress_update.emit(f"Found: {app['name']}")
                self._found.append(app)
        except Exception as e:
            print(f"Error scanning Store apps: {e}")
    
    def _scan_linux(self):
        """Scansiona programmi Linux dai file .desktop"""
        seen_names = set()
        
        desktop_dirs = [
            "/usr/share/applications",
            "/usr/local/share/applications",
            os.path.expanduser("~/.local/share/applications"),
            "/var/lib/snapd/desktop/applications",
            "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/flatpak/exports/share/applications")
        ]
        
        for desktop_dir in desktop_dirs:
            if not os.path.exists(desktop_dir):
                continue
                
            try:
                for filename in os.listdir(desktop_dir):
                    if not filename.endswith('.desktop'):
                        continue
                    
                    desktop_file = os.path.join(desktop_dir, filename)
                    
                    try:
                        app_data = self._parse_desktop_file(desktop_file)
                        if app_data and app_data['name'].lower() not in seen_names:
                            seen_names.add(app_data['name'].lower())
                            self.progress_update.emit(f"Found: {app_data['name']}")
                            self._found.append(app_data)
                    except Exception as e:
                        print(f"Error parsing {desktop_file}: {e}")
                        continue
            except Exception as e:
                print(f"Error scanning {desktop_dir}: {e}")
                continue
    
    def _parse_desktop_file(self, filepath):
        """Parse Linux .desktop file"""
        name = None
        exec_path = None
        icon = None
        no_display = False
        
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    
                    if line.startswith('Name=') and not name:
                        name = line.split('=', 1)[1]
                    elif line.startswith('Exec='):
                        exec_cmd = line.split('=', 1)[1]
                        exec_cmd = exec_cmd.replace('%U', '').replace('%F', '').replace('%u', '').replace('%f', '')
                        exec_path = exec_cmd.strip()
                    elif line.startswith('Icon='):
                        icon = line.split('=', 1)[1]
                    elif line.startswith('NoDisplay=true'):
                        no_display = True
                    elif line.startswith('Terminal=true'):
                        no_display = True
            
            if no_display or not name or not exec_path:
                return None
            
            if ' ' in exec_path:
                exec_path_cmd = exec_path.split(' ')[0]
            else:
                exec_path_cmd = exec_path
            
            if not os.path.isabs(exec_path_cmd):
                import shutil
                full_path = shutil.which(exec_path_cmd)
                if full_path:
                    exec_path = exec_path.replace(exec_path_cmd, full_path, 1)
                else:
                    return None
            
            if ' ' not in exec_path and not os.path.exists(exec_path):
                return None

            icon_path = self._find_icon(icon) if icon else None
            
            return {
                'name': name,
                'path': exec_path,
                'icon': icon_path or exec_path_cmd
            }
        
        except Exception as e:
            print(f"Error reading {filepath}: {e}")
            return None
    
    def _find_icon(self, icon_name):
        """Find Linux icon in standard paths"""
        if not icon_name:
            return None
        
        if os.path.isabs(icon_name) and os.path.exists(icon_name):
            return icon_name
        
        if os.path.isabs(icon_name) and not os.path.exists(icon_name):
            for ext in ['.png', '.svg', '.xpm']:
                if os.path.exists(f"{icon_name}{ext}"):
                    return f"{icon_name}{ext}"

        icon_dirs = [
            "/usr/share/icons/hicolor/scalable/apps",
            "/usr/share/icons/hicolor/512x512/apps",
            "/usr/share/icons/hicolor/256x256/apps",
            "/usr/share/icons/hicolor/128x128/apps",
            "/usr/share/pixmaps",
            os.path.expanduser("~/.local/share/icons/hicolor/scalable/apps"),
            os.path.expanduser("~/.local/share/icons/hicolor/512x512/apps"),
            os.path.expanduser("~/.local/share/icons/hicolor/256x256/apps"),
            os.path.expanduser("~/.local/share/icons/hicolor/128x128/apps"),
            "/usr/share/icons",
            os.path.expanduser("~/.local/share/icons")
        ]
        
        extensions = ['.png', '.svg', '.xpm', '']
        
        for icon_dir in icon_dirs:
            if not os.path.exists(icon_dir):
                continue
            
            for ext in extensions:
                icon_file = f"{icon_name}{ext}"
                full_path = os.path.join(icon_dir, icon_file)
                if os.path.exists(full_path):
                    return full_path

        for icon_dir in [d for d in icon_dirs if 'hicolor' not in d and 'pixmaps' not in d]:
            if not os.path.exists(icon_dir):
                continue
            for root, dirs, files in os.walk(icon_dir):
                for ext in extensions:
                    icon_file = f"{icon_name}{ext}"
                    if icon_file in files:
                        full_path = os.path.join(root, icon_file)
                        if any(size in full_path for size in ['256', '512', 'scalable']):
                            return full_path
        
        return None

    def scan_shortcuts(self, directory, seen_names):
        """Scan Windows shortcuts"""
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            for root, dirs, files in os.walk(directory):
                for file in files:
                    if file.lower().endswith('.lnk'):
                        try:
                            shortcut_path = os.path.join(root, file)
                            shortcut = shell.CreateShortCut(shortcut_path)
                            target = shortcut.Targetpath
                            if target and target.lower().endswith('.exe') and os.path.exists(target):
                                name = Path(file).stem
                                if name.lower() not in seen_names:
                                    seen_names.add(name.lower())
                                    
                                    self.progress_update.emit(f"Found: {name}")
                                    
                                    icon_pixmap = self._extract_icon_from_exe(target)
                                    
                                    program_data = {
                                        'name': name,
                                        'path': target,
                                        'icon': target,
                                        'icon_pixmap': icon_pixmap
                                    }
                                    self._found.append(program_data)
                        except:
                            continue
        except ImportError:
            pass


class ProgramScanDialog(QDialog):
    def __init__(self, image_manager=None, parent=None, scaling=None, cache_file=None):
        super().__init__(parent)
        s = scaling
        self._s = s
        self._other_count = 0
        self.image_manager = image_manager
        cache_suffix = "windows" if IS_WINDOWS else "linux"
        if cache_file is not None:
            self.cache_file = Path(cache_file)
        else:
            self.cache_file = Path(f"scanner_cache_{cache_suffix}.json")
        self.setWindowTitle("Scan Installed Programs")
        self.setModal(True)
        self.setFixedSize(s.scale(700), s.scale(650))
        self.setStyleSheet(f"""
            QDialog {{ background-color: #1a1a1a; }}
            QLabel {{ color: white; font-size: {s.scale_font(16)}px; }}
            QCheckBox {{ color: #aaa; font-size: {s.scale_font(13)}px; spacing: {s.scale(8)}px; }}
            QLineEdit {{ background-color: #2a2a2a; color: white; border: 2px solid #444; padding: {s.scale(8)}px; border-radius: {s.scale(8)}px; font-size: {s.scale_font(14)}px; }}
            QListWidget {{ 
                background-color: #2a2a2a; 
                color: white; 
                border: 2px solid #444; 
                border-radius: {s.scale(8)}px; 
                font-size: {s.scale_font(14)}px; 
                padding: {s.scale(5)}px; 
            }}
            QListWidget::item {{ 
                padding: {s.scale(8)}px; 
                border-radius: {s.scale(4)}px;
                background-color: transparent;
            }}
            QListWidget::item:selected {{ 
                background-color: #3a3a3a; 
            }}
            QListWidget::item:hover {{ 
                background-color: rgba(51, 51, 51, 0.5);
            }}
            QPushButton {{ background-color: #2a2a2a; color: white; border: 2px solid #444; padding: {s.scale(12)}px {s.scale(30)}px; border-radius: {s.scale(8)}px; font-size: {s.scale_font(14)}px; font-weight: bold; }}
            QPushButton:hover {{ background-color: #3a3a3a;}} 
        """)

        layout = QVBoxLayout()
        layout.setSpacing(s.scale(15))
        layout.setContentsMargins(s.scale(30), s.scale(30), s.scale(30), s.scale(30))

        header_layout = QHBoxLayout()
        self.title_label = QLabel("Scanning Installed Programs in Progress...")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        header_layout.addWidget(self.title_label)
        
        header_layout.addStretch()
        
        self.refresh_btn = QPushButton()
        refresh_icon_path = Path("assets/icons/refresh.png")
        if refresh_icon_path.exists():
            self.refresh_btn.setIcon(QIcon(str(refresh_icon_path)))
            self.refresh_btn.setIconSize(QSize(s.scale(20), s.scale(20)))
        else:
            self.refresh_btn.setText("↻")
            self.refresh_btn.setStyleSheet(f"""
                QPushButton {{
                    font-size: {s.scale_font(20)}px;
                    font-weight: bold;
                }}
            """)
        
        self.refresh_btn.setFixedSize(s.scale(40), s.scale(40))
        self.refresh_btn.setToolTip("Update programs list")
        self.refresh_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.refresh_btn.clicked.connect(self.force_rescan)
        self.refresh_btn.setEnabled(False)
        header_layout.addWidget(self.refresh_btn)
        
        layout.addLayout(header_layout)
        
        self.progress_label = QLabel("")
        self.progress_label.setStyleSheet(f"color: #888; font-size: {s.scale_font(12)}px;")
        self.progress_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.progress_label)

        search_box = QHBoxLayout()
        search_box.addWidget(QLabel("🔍"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter by Name...")
        self.search_input.textChanged.connect(self.filter_list)
        search_box.addWidget(self.search_input)
        layout.addLayout(search_box)

        self.show_other_cb = QCheckBox("Show other entries (0)")
        self.show_other_cb.setToolTip("Updaters, drivers, system tools and other entries "
                                      "hidden by the filter")
        self.show_other_cb.toggled.connect(self._refresh_visibility)
        layout.addWidget(self.show_other_cb)

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.list_widget.setIconSize(QSize(s.scale(32), s.scale(32)))
        layout.addWidget(self.list_widget)

        self.info_label = QLabel("Select which programs to add (Ctrl/Shift for multiple)")
        self.info_label.setStyleSheet(f"color: #aaa; font-size: {s.scale_font(13)}px;")
        self.info_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.info_label)

        btn_layout = QHBoxLayout()
        self.add_btn = QPushButton("Add selected")
        self.add_btn.setEnabled(False)
        self.add_btn.clicked.connect(self.accept)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(self.add_btn)
        btn_layout.addWidget(self.cancel_btn)
        layout.addLayout(btn_layout)

        self.setLayout(layout)

        self.list_widget.itemSelectionChanged.connect(self.update_add_button)

        self.scanner = None
        self.cache_loader = None
        if self.load_from_cache_fast():
            self.title_label.setText(f"Loaded {self._main_count()} programs from cache")
            self.progress_label.setText("✅ Cache loaded (press ↻ to update)")
            self.refresh_btn.setEnabled(True)
        else:
            self.start_scan()

    def _icon_from_cache_entry(self, data):
        """Icona per una voce di cache: immagine diretta (UWP) o icona di sistema (exe)"""
        icon_path = data.get('icon')
        if not icon_path:
            return None
        size = self._s.scale(32)
        if icon_path.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.ico')):
            from PyQt6.QtGui import QPixmap
            pm = QPixmap(icon_path)
            if not pm.isNull():
                return QIcon(pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation))
            return None
        icon = QFileIconProvider().icon(QFileInfo(icon_path))
        return QIcon(icon.pixmap(size, size)) if not icon.isNull() else None

    def load_from_cache_fast(self):
        """Carica rapidamente dal cache"""
        if not self.cache_file.exists():
            return False
        
        try:
            with open(self.cache_file, 'r', encoding='utf-8') as f:
                cached_programs = json.load(f)
            
            if not cached_programs:
                return False
            
            # Ripulisce anche le cache create con la vecchia versione dello scanner
            flt = ScanFilter(user_rules_file=self.cache_file.parent / 'scanner_filters.json')
            cached_programs = flt.split([{k: v for k, v in d.items() if k != 'hidden'}
                                         for d in cached_programs])
            if not cached_programs:
                return False

            # Ordina i programmi per nome PRIMA di caricare
            cached_programs.sort(key=lambda x: (bool(x.get('hidden')), x['name'].lower()))
            
            # FASE 1: Carica i primi 10 immediatamente (con icone)
            for idx, data in enumerate(cached_programs[:10]):
                item = QListWidgetItem(f"{data['name']}")
                
                # Carica l'icona subito per i primi 10
                icon = self._icon_from_cache_entry(data)
                if icon:
                    item.setIcon(icon)
                
                item.setData(Qt.ItemDataRole.UserRole, data)
                self.list_widget.addItem(item)
                self._style_item(item, data)
            
            # Già ordinati, non serve ri-ordinare!
            
            # FASE 2: Carica il resto in background se ci sono più di 10
            if len(cached_programs) > 10:
                self.title_label.setText(f"Loaded 10/{len(cached_programs)} entries")
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(50, lambda: self.load_remaining_icons(cached_programs[10:]))
            else:
                self.title_label.setText(f"Loaded {self._main_count()} programs from cache")
                self.progress_label.setText("✅ Cache loaded (press ↻ to update)")
                self.refresh_btn.setEnabled(True)

            
            return True
            
        except Exception as e:
            print(f"⚠️ Error loading cache: {e}")
            return False
    
    def load_remaining_icons(self, remaining_programs):
        """Carica i programmi rimanenti progressivamente"""
        from PyQt6.QtCore import QTimer, QCoreApplication
        
        self.remaining_queue = remaining_programs
        self.remaining_index = 0
        self.total_programs = self.list_widget.count() + len(remaining_programs)
        
        # Timer per caricare a batch
        self.remaining_timer = QTimer()
        self.remaining_timer.timeout.connect(self.load_remaining_batch)
        self.remaining_timer.start(10)  # Ogni 10ms
    
    def load_remaining_batch(self):
        """Carica un batch di programmi rimanenti"""
        batch_size = 15  # Carica 15 alla volta
        
        for _ in range(batch_size):
            if self.remaining_index >= len(self.remaining_queue):
                
                self.remaining_timer.stop()
                
                self.title_label.setText(f"Loaded {self.total_programs - self._other_count} programs from cache")
                self.progress_label.setText("✅ Cache loaded (press ↻ to update)")
                self.refresh_btn.setEnabled(True)
                return
            
            data = self.remaining_queue[self.remaining_index]
            
            item = QListWidgetItem(f"{data['name']}")
            
            # Carica l'icona
            icon = self._icon_from_cache_entry(data)
            if icon:
                item.setIcon(icon)
            
            item.setData(Qt.ItemDataRole.UserRole, data)
            self.list_widget.addItem(item)
            self._style_item(item, data)
            
            self.remaining_index += 1
        
        # Aggiorna il conteggio
        current_count = self.list_widget.count()
        self.title_label.setText(f"Loading... {current_count}/{self.total_programs}")
    
    def save_to_cache(self, programs):
        try:
            programs_to_save = []
            for prog in programs:
                prog_copy = prog.copy()
                prog_copy.pop('icon_pixmap', None)
                programs_to_save.append(prog_copy)
            
            with open(self.cache_file, 'w', encoding='utf-8') as f:
                json.dump(programs_to_save, f, indent=2, ensure_ascii=False)
            print(f"💾 Cache saved with {len(programs_to_save)} programs")
        except Exception as e:
            print(f"⚠️ Error saving cache: {e}")
    
    def force_rescan(self):
        self.list_widget.clear()
        self._other_count = 0
        self.show_other_cb.setText("Show other entries (0)")
        self.refresh_btn.setEnabled(False)
        self.title_label.setText("Scanning Installed Programs in Progress...")
        self.progress_label.setText("")
        self.start_scan()
    
    def start_scan(self):
        self.scanner = ProgramScanner(rules_file=self.cache_file.parent / 'scanner_filters.json')
        self.scanner.program_found.connect(self.add_item)
        self.scanner.scan_complete.connect(self.scan_done)
        self.scanner.progress_update.connect(self.update_progress)
        self.scanner.start()

    def add_item(self, data):
        item = QListWidgetItem(f"{data['name']}")
        
        if data.get('icon_pixmap') and not data['icon_pixmap'].isNull():
            icon_size = self._s.scale(32)
            scaled_icon = data['icon_pixmap'].scaled(
                icon_size, icon_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            item.setIcon(QIcon(scaled_icon))
        
        item.setData(Qt.ItemDataRole.UserRole, data)
        self.list_widget.addItem(item)
        self._style_item(item, data)
        self.title_label.setText(f"Found {self._main_count()} programs")

    def scan_done(self):
        # app valide in ordine alfabetico, poi le "altre voci" (sortItems le mescolerebbe)
        items = [self.list_widget.takeItem(0) for _ in range(self.list_widget.count())]
        items.sort(key=lambda it: (bool((it.data(Qt.ItemDataRole.UserRole) or {}).get('hidden')),
                                   it.text().lower()))
        programs = []
        for it in items:
            self.list_widget.addItem(it)
            programs.append(it.data(Qt.ItemDataRole.UserRole))

        self.save_to_cache(programs)

        self.title_label.setText(f"Scan completed – Found {self._main_count()} programs")
        self.progress_label.setText("💾 Cache saved")
        self.refresh_btn.setEnabled(True)

    def update_progress(self, message):
        self.progress_label.setText(message)

    def _item_hidden(self, item):
        """Nascosta se e' una 'altra voce' a casella spenta, o se non corrisponde alla ricerca"""
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        if data.get('hidden') and not self.show_other_cb.isChecked():
            return True
        return self.search_input.text().lower() not in item.text().lower()

    def _style_item(self, item, data):
        """Le 'altre voci' sono grigie e restano nascoste finche' non si spunta la casella"""
        if data.get('hidden'):
            from PyQt6.QtGui import QColor, QBrush
            item.setForeground(QBrush(QColor('#808080')))
            item.setToolTip("Hidden by the filter (updater, driver, system tool...)")
            self._other_count += 1
            self.show_other_cb.setText(f"Show other entries ({self._other_count})")
        item.setHidden(self._item_hidden(item))

    def _refresh_visibility(self, *_):
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            hide = self._item_hidden(item)
            item.setHidden(hide)
            if hide and item.isSelected():
                item.setSelected(False)   # non aggiungere per sbaglio voci non piu' visibili

    def _main_count(self):
        return self.list_widget.count() - self._other_count

    def filter_list(self, text):
        self._refresh_visibility()

    def update_add_button(self):
        selected = len(self.list_widget.selectedItems())
        self.add_btn.setEnabled(selected > 0)
        self.info_label.setText(f"{selected} selected" if selected > 0 else "Select the programs to add")

    def get_selected(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.list_widget.selectedItems()]