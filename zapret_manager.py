"""
Zapret Manager — графическая оболочка для zapret-discord-youtube (Flowseal).
PyQt6. Требует права администратора (запросит сам).
"""
from __future__ import annotations

import json
import re
import os
import subprocess
import sys
import traceback
from pathlib import Path

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QFont, QIcon, QMovie, QPainter, QPalette, QPen, QPixmap, QTextCursor
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QDialog, QMenu, QStackedWidget, QStyle, QSystemTrayIcon, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton,
    QScrollArea, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

import app_updater
import zapret_core as zc

APP_TITLE = "Zapret Manager"
APP_VERSION = "1.8.0"

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).parent
else:
    APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "zapret_manager.json"


# ---------------------------------------------------------------- config
def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text("utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict):
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    except Exception:
        pass


LOG_FILE = APP_DIR / "zapret_manager.log"
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))  # вшитые в exe файлы (иконка, гифки)


def res(name: str) -> str:
    return str(RES_DIR / name)


def gif_label(name: str, width: int, parent=None) -> QLabel:
    """QLabel с анимированной гифкой, пропорционально ужатой до width."""
    lbl = QLabel(parent)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet("background: transparent;")
    if not Path(res(name)).exists():
        return lbl
    mv = QMovie(res(name), parent=lbl)
    mv.jumpToFrame(0)
    sz = mv.currentImage().size()
    if sz.width() > 0:
        mv.setScaledSize(QSize(width, int(sz.height() * width / sz.width())))
    lbl.setMovie(mv)
    mv.start()
    return lbl


class ErrorDialog(QDialog):
    """Окно ошибки: текст, подробности по кнопке и грустная Тето снизу."""

    def __init__(self, message: str, details: str = "", parent=None, title="Что-то пошло не так"):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_TITLE} — ошибка")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxCritical).pixmap(36, 36))
        head.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        tl = QLabel(title)
        tl.setStyleSheet("font-size: 13pt; font-weight: 700; color: #ff8a8a;")
        head.addWidget(tl, 1)
        lay.addLayout(head)

        msg = QLabel(message or "Неизвестная ошибка")
        msg.setWordWrap(True)
        msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(msg)

        self.details = QPlainTextEdit(details, readOnly=True, objectName="log")
        self.details.setVisible(False)
        self.details.setMinimumHeight(140)
        lay.addWidget(self.details)


        btns = QHBoxLayout()
        if details:
            bd = QPushButton("Подробности")
            bd.clicked.connect(lambda: self.details.setVisible(not self.details.isVisible()))
            btns.addWidget(bd)
        btns.addStretch(1)
        ok = QPushButton("Понятно", objectName="primary")
        ok.clicked.connect(self.accept)
        ok.setDefault(True)
        btns.addWidget(ok)
        lay.addLayout(btns)


def humanize_error(msg: str) -> str:
    """Переводим типовые технические ошибки на человеческий язык."""
    m = (msg or "").upper()
    if "CERTIFICATE" in m or "SSL" in m:
        return ("Не удалось проверить сертификат GitHub (защищённое соединение). Так бывает на только что "
                "установленной Windows, пока она не подтянула корневые сертификаты, или если трафик "
                "перехватывает антивирус/прокси. Откройте любой сайт в Edge и повторите через минуту.")
    if "TIMED OUT" in m or "TIMEOUT" in m:
        return "GitHub не ответил вовремя. Проверьте интернет и повторите."
    if "GETADDRINFO" in m or "NAME OR SERVICE" in m or "11001" in m or "NAME RESOLUTION" in m:
        return "Не удалось найти адрес GitHub — похоже, нет интернета или не работает DNS."
    if "403" in m and "GITHUB" in m:
        return "GitHub временно ограничил запросы. Попробуйте позже."
    return msg or "Неизвестная ошибка"


def show_error(parent, message: str, details: str = ""):
    nice = humanize_error(message)
    if nice != message and message:
        details = f"{message}\n\n{details}".strip()
    ErrorDialog(nice, details, parent).exec()


def write_log_file(text: str):
    """Лог рядом с программой — пригодится, если что-то пошло не так."""
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 512 * 1024:
            tail = LOG_FILE.read_bytes()[-256 * 1024:]
            LOG_FILE.write_bytes(tail)
        import datetime
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            for line in text.splitlines() or [""]:
                f.write(f"[{ts}] {line}\n")
    except Exception:
        pass


def default_zapret_dir() -> Path:
    for c in (APP_DIR / "zapret", APP_DIR.parent / "zapret"):
        if (c / "bin").exists() or (c / "service.bat").exists():
            return c
    return APP_DIR / "zapret"  # портабл: zapret лежит рядом с программой


def cfg_to_path(v: str | None) -> Path | None:
    if not v:
        return None
    p = Path(v)
    return p if p.is_absolute() else (APP_DIR / p).resolve()


def path_to_cfg(p: Path) -> str:
    # внутри папки программы храним относительный путь — папку можно переносить/на флешку
    try:
        return str(p.resolve().relative_to(APP_DIR.resolve()))
    except ValueError:
        return str(p)


# ---------------------------------------------------------------- admin
def ensure_admin():
    if not zc.IS_WIN or zc.is_admin():
        return
    import ctypes
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, subprocess.list2cmdline(sys.argv[1:])
    else:
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            w = Path(exe).with_name("pythonw.exe")
            if w.exists():
                exe = str(w)
        params = subprocess.list2cmdline([str(Path(__file__).resolve())] + sys.argv[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(APP_DIR), 1)
    if rc > 32:
        sys.exit(0)
    # пользователь отказал в UAC — продолжаем, но предупредим в интерфейсе


# ---------------------------------------------------------------- worker
class Worker(QThread):
    log = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    done = pyqtSignal(object)
    failed = pyqtSignal(str, str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs

    def run(self):
        try:
            self.done.emit(self.fn(self, *self.args, **self.kwargs))
        except Exception as e:
            tb = traceback.format_exc().strip()
            write_log_file(tb)  # подробности — в файл и в «Подробности» окна ошибки
            self.failed.emit(str(e), tb)


# ---------------------------------------------------------------- выбор игры после записи
_NOT_GAMES = {"chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "browser.exe", "yandex.exe",
              "svchost.exe", "discord.exe", "telegram.exe", "steamwebhelper.exe", "msedgewebview2.exe",
              "searchhost.exe", "onedrive.exe", "system", "claude.exe", "spotify.exe", "lsass.exe"}


class RecordDialog(QDialog):
    """После записи: отметить игру (и при желании лаунчер), дать группе имя."""

    def __init__(self, flows: dict, parent=None):
        super().__init__(parent)
        self.flows = flows
        self.setWindowTitle(f"{APP_TITLE} — выберите игру")
        self.setMinimumSize(620, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        lay.addWidget(QLabel("Отметьте игру. Её адреса zapret больше не будет обрабатывать. "
                             "Браузер и Discord лучше не отмечать — иначе обход перестанет работать для них.",
                             objectName="muted", wordWrap=True))
        row = QHBoxLayout()
        self.lst = QListWidget()
        order = sorted(flows, key=lambda k: (k.lower() in _NOT_GAMES, -len(flows[k])))
        for exe in order:
            ips = flows[exe]
            udp = sum(1 for p in ips.values() if any(x.startswith("udp") for x in p))
            it = QListWidgetItem(f"{exe}  ·  {len(ips)} адр." + (f", UDP {udp}" if udp else ""))
            it.setData(Qt.ItemDataRole.UserRole, exe)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.lst.addItem(it)
        self.lst.currentItemChanged.connect(self._show)
        self.lst.itemChanged.connect(self._on_check)
        self.details = QPlainTextEdit(readOnly=True, objectName="log")
        row.addWidget(self.lst, 3)
        row.addWidget(self.details, 2)
        lay.addLayout(row, 1)

        g = QGridLayout()
        g.addWidget(QLabel("Название группы:"), 0, 0)
        self.ed_name = QLineEdit()
        g.addWidget(self.ed_name, 0, 1)
        lay.addLayout(g)
        self.chk_net = QCheckBox("Исключать целыми подсетями /24 (рекомендуется: при следующем матче "
                                 "сервер может быть соседним адресом)")
        self.chk_net.setChecked(True)
        lay.addWidget(self.chk_net)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Добавить в исключения", objectName="primary")
        self.ok.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(self.ok)
        lay.addLayout(btns)
        if self.lst.count():
            first = self.lst.item(0)
            if first.data(Qt.ItemDataRole.UserRole).lower() not in _NOT_GAMES:
                first.setCheckState(Qt.CheckState.Checked)
            self.lst.setCurrentRow(0)

    def _checked(self) -> list[str]:
        return [self.lst.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.lst.count())
                if self.lst.item(i).checkState() == Qt.CheckState.Checked]

    def _show(self, it, _prev=None):
        if not it:
            return
        exe = it.data(Qt.ItemDataRole.UserRole)
        lines = [f"{ip}   {', '.join(sorted(p))}" for ip, p in sorted(self.flows[exe].items())]
        self.details.setPlainText("\n".join(lines))

    def _on_check(self, _it):
        if not self.ed_name.isModified():
            ch = self._checked()
            if ch:
                stem = ch[0].rsplit(".", 1)[0]
                self.ed_name.setText(re.split(r"[-_ ]", stem)[0] or stem)

    def _accept(self):
        if not self._checked():
            QMessageBox.warning(self, APP_TITLE, "Отметьте хотя бы одну программу.")
            return
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, APP_TITLE, "Введите название группы.")
            return
        self.accept()

    def result_entries(self) -> tuple[str, list[str]]:
        out = []
        for exe in self._checked():
            for ip in self.flows[exe]:
                e = zc.ip_to_net24(ip) if self.chk_net.isChecked() else ip
                if e not in out:
                    out.append(e)
        return self.ed_name.text().strip(), sorted(out, key=_ip_sort_key)


def _ip_sort_key(s: str):
    import ipaddress
    try:
        n = ipaddress.ip_network(s, strict=False)
        return (n.version, int(n.network_address), n.prefixlen)
    except ValueError:
        return (9, 0, 0)


# ---------------------------------------------------------------- style
QSS = """
* { font-family: 'Segoe UI', 'Inter', sans-serif; font-size: 10pt; color: #e6e8ee; }
QMainWindow, QWidget#root { background: #101520; }
QDialog, QMessageBox, QInputDialog { background: #171f2d; }
QMessageBox QLabel { color: #e6e8ee; }
QMessageBox QPushButton { min-width: 80px; }
QMenu { background: #171f2d; border: 1px solid #3a3d47; border-radius: 8px; padding: 6px; }
QMenu::item { padding: 7px 28px 7px 26px; border-radius: 6px; color: #e6e8ee; background: transparent; }
QMenu::item:selected { background: #2f5bd8; color: #ffffff; }
QMenu::item:disabled { color: #a6b3c8; }
QMenu::separator { height: 1px; background: #2e3b50; margin: 5px 8px; }
QMenu::indicator { width: 14px; height: 14px; left: 6px; }
QMenu::icon { left: 6px; }
QToolTip { background: #26282e; color: #e6e8ee; border: 1px solid #3a3d47; padding: 4px; }
QTabWidget::pane { border: 1px solid #2b384b; border-radius: 10px; background: #171f2d; }
QTabBar::tab { background: transparent; padding: 8px 18px; margin: 0 4px 6px 0;
               color: #a6b3c8; border: 1px solid transparent; border-radius: 8px; }
QTabBar::tab:selected { background: #233451; color: #ffffff; border-color: #7298ff; }
QTabBar::tab:hover:!selected { color: #d0d4dc; background: #192437; }
QGroupBox { border: 1px solid #2b384b; border-radius: 10px; margin-top: 14px; padding: 12px 10px 10px 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #a8c6ff; font-weight: 600; }
QFrame#placeholder { background: #101722; border: 1px solid #2e3b50; border-radius: 8px; }
QFrame#card { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
    stop:0 #202e4c, stop:0.54 #192437, stop:1 #141d2a);
    border: 1px solid #344661; border-radius: 16px; }
QFrame#card QLabel { background: transparent; }
QLabel#sectionTitle { font-size: 13pt; font-weight: 650; color: #edf3ff; }
QLabel#logTitle { font-size: 10pt; font-weight: 600; color: #a6b3c8; }
QLabel#title { font-size: 19pt; font-weight: 700; color: #ffffff; }
QLabel#muted { color: #a6b3c8; }
QLabel#stat { font-size: 11pt; font-weight: 600; }
QLineEdit, QComboBox, QPlainTextEdit, QListWidget {
    background: #101722; border: 1px solid #2e3b50; border-radius: 8px; padding: 6px 8px;
    selection-background-color: #3660d9; }
QLineEdit:focus, QComboBox:focus, QListWidget:focus { border-color: #7298ff; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #171f2d; border: 1px solid #2e3b50; selection-background-color: #3660d9; }
QListWidget::item { padding: 8px; border-radius: 6px; }
QListWidget::item:selected { background: #2f5bd8; color: white; }
QListWidget::item:hover:!selected { background: #262932; }
QPushButton { background: #233146; border: 1px solid #384962; border-radius: 8px; padding: 8px 14px; }
QPushButton:hover { background: #30425c; }
QPushButton:focus { border-color: #7298ff; }
QPushButton:pressed { background: #1b293b; }
QPushButton:disabled { color: #5d6270; background: #202228; border-color: #2a2c33; }
QPushButton#primary { background: #3660d9; border-color: #7298ff; font-weight: 600; }
QPushButton#primary:hover { background: #4873e9; }
QPushButton#danger { background: #3a2226; border-color: #5a2d33; color: #ff9aa2; }
QPushButton#danger:hover { background: #4a2a30; }
QPushButton#success { background: #1f3b2e; border-color: #2b5a43; color: #7ee2b0; font-weight: 600; }
QPushButton#success:hover { background: #26493a; }
QPushButton#primary:disabled, QPushButton#danger:disabled, QPushButton#success:disabled {
    color: #5d6270; background: #202228; border-color: #2a2c33; }
QProgressBar { background: #101722; border: 1px solid #2e3b50; border-radius: 6px; height: 14px; text-align: center; }
QProgressBar::chunk { background: #3660d9; border-radius: 6px; }
QPlainTextEdit#log { font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 9pt; color: #c3c8d4; }
QRadioButton, QCheckBox { spacing: 8px; }
QSplitter::handle { background: transparent; }
QScrollArea, QScrollArea > QWidget > QWidget { background: #171f2d; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #384962; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""

GREEN, RED, YELLOW, GREY = "#3ecf8e", "#ff6b6b", "#ffcc66", "#8b91a0"


def dot(color: str, text: str) -> str:
    return f'<span style="color:{color}">●</span>&nbsp;{text}'


# ---------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.zdir = cfg_to_path(self.cfg.get("zapret_dir")) or default_zapret_dir()
        self.worker: Worker | None = None
        self.test_proc: subprocess.Popen | None = None
        self.tests_proc: subprocess.Popen | None = None   # окно test zapret.ps1
        self.tests_prev_strategy: str | None = None
        self.releases: list[dict] = []
        self.app_release: app_updater.Release | None = None
        self.busy_widgets: list[QWidget] = []
        self.quitting = False          # True — закрываем программу совсем, а не прячем в трей
        self.tray: QSystemTrayIcon | None = None
        self.tray_state = None
        self.tray_hint_shown = False

        self.setWindowTitle(f"{APP_TITLE} {APP_VERSION}")
        self.resize(980, 720)

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        lay.addWidget(self._build_header())

        split = QSplitter(Qt.Orientation.Vertical)
        tabs = QTabWidget()
        tabs.addTab(self._build_main_tab(), "Служба и стратегии")
        tabs.addTab(self._build_excl_tab(), "Исключения")
        tabs.addTab(self._build_update_tab(), "Загрузка и обновление")
        sa = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        sa.setWidget(self._build_settings_tab())
        tabs.addTab(sa, "Настройки")
        split.addWidget(tabs)

        self.log_box = QPlainTextEdit(objectName="log", readOnly=True)
        self.log_box.setMaximumBlockCount(3000)
        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.addWidget(QLabel("Журнал операций", objectName="logTitle"))
        log_layout.addWidget(self.log_box)
        split.addWidget(log_panel)
        split.setSizes([530, 140])
        lay.addWidget(split, 1)

        self.setup_tray()
        self.sync_autostart_checkbox()

        self.timer = QTimer(self, interval=2000, timeout=self.refresh_status)
        self.timer.start()

        write_log_file(f"==== запуск {APP_TITLE} {APP_VERSION}, папка zapret: {self.zdir}, admin={zc.is_admin()} ====")
        if zc.IS_WIN and not zc.is_admin():
            self.log("⚠ Программа запущена без прав администратора — управление службой не будет работать.")
        self.reload_all()
        QTimer.singleShot(300, self.startup)
        if self.chk_app_update.isChecked():
            QTimer.singleShot(1200, self.check_app_update_at_start)

    def startup(self):
        if self.z.is_installed():
            try:
                self.z.ensure_user_lists(self.log)
            except Exception as e:
                self.log(f"Не удалось создать пользовательские списки: {e}")
            self.load_releases()
            return
        self.log(f"zapret не найден в {self.zdir}")
        if not self.isVisible():
            self.show_window()
        ans = QMessageBox.question(
            self, APP_TITLE,
            f"zapret не найден в папке:\n{self.zdir}\n\n"
            f"Скачать последнюю версию zapret-discord-youtube с GitHub?\n"
            f"(Другую папку можно выбрать на вкладке «Загрузка и обновление».)")
        if ans == QMessageBox.StandardButton.Yes:
            self.on_get_zapret(confirm=False)
        else:
            self.load_releases()

    # ------------------------------------------------ UI builders
    def _build_header(self) -> QWidget:
        card = QFrame(objectName="card")
        g = QGridLayout(card)
        g.setContentsMargins(18, 14, 18, 14)
        g.setHorizontalSpacing(28)

        t = QLabel("Zapret Manager", objectName="title")
        sub = QLabel("zapret-discord-youtube · Flowseal", objectName="muted")
        box = QVBoxLayout()
        box.addWidget(t)
        box.addWidget(sub)
        box.setSpacing(0)
        box.addStretch(1)
        g.addLayout(box, 0, 0, 4, 1)
        g.setVerticalSpacing(2)

        self.lbl_service = QLabel(objectName="stat")
        self.lbl_engine = QLabel(objectName="stat")
        self.lbl_engine_name = QLabel("Ядро", objectName="muted")
        self.lbl_strategy = QLabel(objectName="stat")
        self.lbl_version = QLabel(objectName="stat")
        self.lbl_gf = QLabel(objectName="stat")
        self.lbl_ipset = QLabel(objectName="stat")
        self.lbl_hosts = QLabel(objectName="stat")
        rows = [
            [("Служба", self.lbl_service), (self.lbl_engine_name, self.lbl_engine),
             ("Стратегия", self.lbl_strategy), ("Версия Flowseal", self.lbl_version)],
            [("Game Filter", self.lbl_gf), ("IPSet", self.lbl_ipset), ("hosts", self.lbl_hosts)],
        ]
        for r, row in enumerate(rows):
            for col, (cap, w) in enumerate(row, 1):
                label = cap if isinstance(cap, QLabel) else QLabel(cap, objectName="muted")
                g.addWidget(label, r * 2, col)
                g.addWidget(w, r * 2 + 1, col)
        g.setRowMinimumHeight(2, 26)
        g.setColumnStretch(3, 1)
        return card

    def _build_main_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(14)

        left = QVBoxLayout()
        self.btn_get_zapret = QPushButton("⬇  zapret не найден — скачать с GitHub", objectName="primary")
        self.btn_get_zapret.clicked.connect(lambda: self.on_get_zapret())
        left.addWidget(self.btn_get_zapret)
        self.lbl_strat_caption = QLabel("Стратегии", objectName="sectionTitle")
        self.lbl_strat_caption.setToolTip("Двойной клик — установить. Правый клик — открыть меню стратегии.")
        left.addWidget(self.lbl_strat_caption)
        self.list_strat = QListWidget()
        self.list_strat.setToolTip(self.lbl_strat_caption.toolTip())
        self.list_strat.setSpacing(2)
        self.list_strat.itemDoubleClicked.connect(lambda _: self.on_install())
        self.list_strat.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_strat.customContextMenuRequested.connect(self.on_strat_menu)
        self.list_strat.currentItemChanged.connect(lambda *_: self.update_fav_button())

        placeholder = QFrame(objectName="placeholder")
        pv = QVBoxLayout(placeholder)
        pv.addStretch(1)
        pv.addWidget(gif_label("dance.gif", 220, placeholder), 0, Qt.AlignmentFlag.AlignHCenter)
        wait = QLabel("Установи запрет или укажи, где он")
        wait.setAlignment(Qt.AlignmentFlag.AlignCenter)
        wait.setStyleSheet("font-size: 14pt; font-weight: 700; color: #ffffff; background: transparent;")
        pv.addWidget(wait)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b_dl = QPushButton("⬇  Скачать с GitHub", objectName="primary")
        b_dl.clicked.connect(lambda: self.on_get_zapret())
        b_dir = QPushButton("📁  Указать папку с zapret")
        b_dir.clicked.connect(self.on_browse)
        hb.addWidget(b_dl)
        hb.addWidget(b_dir)
        hb.addStretch(1)
        pv.addLayout(hb)
        pv.addStretch(1)

        self.strat_stack = QStackedWidget()
        self.strat_stack.addWidget(self.list_strat)   # 0 — список
        self.strat_stack.addWidget(placeholder)       # 1 — ждём установки
        left.addWidget(self.strat_stack, 1)
        lay.addLayout(left, 3)

        right = QVBoxLayout()
        right.setSpacing(8)
        gb = QGroupBox("Служба")
        v = QVBoxLayout(gb)
        self.btn_install = QPushButton("Установить службу", objectName="primary")
        self.btn_install.clicked.connect(self.on_install)
        self.btn_restart = QPushButton("Перезапустить")
        self.btn_restart.clicked.connect(self.on_restart)
        self.btn_remove = QPushButton("Удалить службы", objectName="danger")
        self.btn_remove.clicked.connect(self.on_remove)
        self.btn_fav = QPushButton("♥  В избранное")
        self.btn_fav.clicked.connect(lambda: self.toggle_favorite(self.selected_strategy()))
        for b in (self.btn_install, self.btn_fav, self.btn_restart, self.btn_remove):
            v.addWidget(b)
        right.addWidget(gb)

        gb2 = QGroupBox("Проверка без службы")
        v2 = QVBoxLayout(gb2)
        hint = QLabel("Временно запускает выбранную стратегию, чтобы проверить, работает ли она.",
                      objectName="muted", wordWrap=True)
        v2.addWidget(hint)
        self.btn_test = QPushButton("▶  Запустить", objectName="success")
        self.btn_test.clicked.connect(self.on_test_toggle)
        v2.addWidget(self.btn_test)
        right.addWidget(gb2)

        gb3 = QGroupBox("Инструменты")
        v3 = QVBoxLayout(gb3)
        b1 = QPushButton("Открыть папку zapret")
        b1.clicked.connect(lambda: self.open_path(self.zdir))
        self.btn_tests = QPushButton("Тесты стратегий (test zapret.ps1)")
        self.btn_tests.setToolTip("Служба zapret будет временно удалена — иначе тесты не запускаются.\n"
                                  "После закрытия окна тестов программа предложит вернуть стратегию.")
        self.btn_tests.clicked.connect(self.on_run_tests)
        self.btn_console = QPushButton("Консоль service.bat")
        self.btn_console.setToolTip("Открыть оригинальное меню service.bat для ручной настройки")
        self.btn_console.clicked.connect(self.on_service_bat)
        for b in (b1, self.btn_tests, self.btn_console):
            v3.addWidget(b)
        right.addWidget(gb3)
        right.addStretch(1)
        lay.addLayout(right, 2)

        self.busy_widgets += [self.btn_install, self.btn_fav, self.btn_restart, self.btn_remove, self.btn_test, self.list_strat,
                              self.btn_get_zapret, self.btn_tests, self.btn_console]
        return w

    def _build_update_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(12)

        gb = QGroupBox("Папка zapret")
        h = QHBoxLayout(gb)
        self.ed_dir = QLineEdit(str(self.zdir))
        self.ed_dir.editingFinished.connect(lambda: self.set_zdir(self.ed_dir.text()))
        bb = QPushButton("Обзор…")
        bb.clicked.connect(self.on_browse)
        h.addWidget(self.ed_dir, 1)
        h.addWidget(bb)
        lay.addWidget(gb)

        gb2 = QGroupBox("Релизы Flowseal")
        g = QGridLayout(gb2)
        self.cmb_rel = QComboBox()
        self.btn_rel_reload = QPushButton("⟳")
        self.btn_rel_reload.setFixedWidth(40)
        self.btn_rel_reload.setToolTip("Обновить список релизов")
        self.btn_rel_reload.clicked.connect(self.load_releases)
        self.lbl_upd = QLabel("", objectName="muted", wordWrap=True)
        self.chk_keep = QCheckBox("Сохранить пользовательские списки, Game Filter и режим IPSet")
        self.chk_keep.setChecked(True)
        self.btn_update = QPushButton("Обновить", objectName="primary")
        self.btn_update.clicked.connect(self.on_update)
        self.pbar = QProgressBar()
        self.pbar.setValue(0)

        g.addWidget(QLabel("Версия Flowseal"), 0, 0)
        g.addWidget(self.cmb_rel, 0, 1)
        g.addWidget(self.btn_rel_reload, 0, 2)
        g.addWidget(self.lbl_upd, 1, 0, 1, 3)
        g.addWidget(self.chk_keep, 2, 0, 1, 3)
        g.addWidget(self.btn_update, 3, 0, 1, 3)
        g.addWidget(self.pbar, 4, 0, 1, 3)
        g.setColumnStretch(1, 1)
        lay.addWidget(gb2)

        info = QLabel(
            "Что делает обновление:\n"
            "  1. запоминает стратегию, установленную в службу (из реестра);\n"
            "  2. скачивает архив релиза и останавливает/удаляет службу zapret и драйвер WinDivert;\n"
            "  3. заменяет файлы (старая папка сохраняется рядом как «zapret_backup»);\n"
            "  4. возвращает ваши *-user.txt списки и настройки;\n"
            "  5. снова устанавливает службу с той же стратегией.",
            objectName="muted")
        lay.addWidget(info)
        lay.addStretch(1)
        self.busy_widgets += [self.btn_update, self.btn_rel_reload, self.cmb_rel, self.ed_dir, bb]
        return w

    def _build_app_updates(self) -> QGroupBox:
        group = QGroupBox(f"Обновление Zapret Manager · {APP_VERSION}")
        layout = QVBoxLayout(group)
        self.lbl_app_update = QLabel("Проверьте наличие новой версии менеджера.", objectName="muted", wordWrap=True)
        layout.addWidget(self.lbl_app_update)
        row = QHBoxLayout()
        self.btn_app_check = QPushButton("Проверить обновления")
        self.btn_app_check.clicked.connect(lambda: self.check_app_update())
        self.btn_app_install = QPushButton("Скачать и перезапустить", objectName="primary")
        self.btn_app_install.hide()
        self.btn_app_install.clicked.connect(self.install_app_update)
        releases = QPushButton("Релизы на GitHub")
        releases.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(app_updater.RELEASES_PAGE)))
        for button in (self.btn_app_check, self.btn_app_install, releases):
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.chk_app_update = QCheckBox("Проверять обновления менеджера при запуске")
        self.chk_app_update.setChecked(bool(self.cfg.get("app_update_check", True)))
        self.chk_app_update.toggled.connect(lambda checked: self.set_cfg("app_update_check", checked))
        layout.addWidget(self.chk_app_update)
        self.busy_widgets += [self.btn_app_check, self.btn_app_install]
        return group

    def _build_settings_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(12)
        lay.addWidget(self._build_app_updates())

        gb = QGroupBox("Game Filter")
        g = QGridLayout(gb)
        self.gf_group = QButtonGroup(self)
        modes = [("disabled", "Выключен"), ("all", "TCP и UDP"), ("tcp", "Только TCP"), ("udp", "Только UDP")]
        self.gf_radio = {}
        for i, (key, text) in enumerate(modes):
            r = QRadioButton(text)
            self.gf_group.addButton(r)
            self.gf_radio[key] = r
            g.addWidget(r, 0, i)
        self.ed_tcp = QLineEdit(placeholderText="1024-65535")
        self.ed_udp = QLineEdit(placeholderText="1024-65535")
        g.addWidget(QLabel("TCP порты:"), 1, 0)
        g.addWidget(self.ed_tcp, 1, 1, 1, 3)
        g.addWidget(QLabel("UDP порты:"), 2, 0)
        g.addWidget(self.ed_udp, 2, 1, 1, 3)
        self.btn_gf = QPushButton("Сохранить и применить", objectName="primary")
        self.btn_gf.clicked.connect(self.on_save_gf)
        g.addWidget(self.btn_gf, 3, 0, 1, 4)
        lay.addWidget(gb)

        gb2 = QGroupBox("IPSet фильтр")
        h = QHBoxLayout(gb2)
        self.cmb_ipset = QComboBox()
        self.cmb_ipset.addItem("loaded — по списку IP", "loaded")
        self.cmb_ipset.addItem("none — выключен", "none")
        self.cmb_ipset.addItem("any — все IP", "any")
        self.btn_ipset = QPushButton("Применить")
        self.btn_ipset.clicked.connect(self.on_ipset_mode)
        self.btn_ipset_upd = QPushButton("Обновить IPSet список")
        self.btn_ipset_upd.clicked.connect(self.on_ipset_update)
        h.addWidget(self.cmb_ipset, 1)
        h.addWidget(self.btn_ipset)
        h.addWidget(self.btn_ipset_upd)
        lay.addWidget(gb2)

        gbh = QGroupBox("Файл hosts Windows")
        vh = QVBoxLayout(gbh)
        vh.addWidget(QLabel("Записи из репозитория (Discord, GitHub и др.) добавляются отдельным блоком — "
                            "ваши собственные строки не трогаются. Перед первым изменением создаётся "
                            "копия hosts.zapret_backup.", objectName="muted", wordWrap=True))
        hh = QHBoxLayout()
        self.btn_hosts = QPushButton("Обновить hosts", objectName="primary")
        self.btn_hosts.clicked.connect(self.on_hosts_update)
        self.btn_hosts_rm = QPushButton("Удалить записи zapret")
        self.btn_hosts_rm.clicked.connect(self.on_hosts_remove)
        bho = QPushButton("Открыть hosts")
        bho.clicked.connect(lambda: subprocess.Popen(["notepad.exe", str(zc.hosts_path())]))
        for b in (self.btn_hosts, self.btn_hosts_rm, bho):
            hh.addWidget(b)
        vh.addLayout(hh)
        lay.addWidget(gbh)

        gbt = QGroupBox("Окно и трей")
        vt = QVBoxLayout(gbt)
        self.chk_tray_close = QCheckBox("Сворачивать в трей при закрытии окна (крестик)")
        self.chk_tray_close.setChecked(bool(self.cfg.get("tray_on_close", True)))
        self.chk_tray_close.toggled.connect(lambda v: self.set_cfg("tray_on_close", v))
        self.chk_start_min = QCheckBox("Запускать свёрнутым в трей")
        self.chk_start_min.setChecked(bool(self.cfg.get("start_minimized", False)))
        self.chk_start_min.toggled.connect(lambda v: self.set_cfg("start_minimized", v))
        self.chk_autostart = QCheckBox("Запускать вместе с Windows (в фоне, сразу в трей)")
        self.chk_autostart.toggled.connect(self.on_autostart)
        for c in (self.chk_tray_close, self.chk_start_min, self.chk_autostart):
            vt.addWidget(c)
        vt.addWidget(QLabel("Если стоит первая галка, крестик прячет окно к часам, а служба и программа продолжают "
                            "работать. Полностью закрыть — правый клик по значку в трее → «Закрыть Zapret Manager». "
                            "Автозапуск делается через Планировщик заданий, поэтому окна UAC при входе не будет.",
                            objectName="muted", wordWrap=True))
        lay.addWidget(gbt)

        gb3 = QGroupBox("Прочее")
        v = QVBoxLayout(gb3)
        self.chk_updates = QCheckBox("Проверка обновлений при запуске .bat стратегий (check_updates.enabled)")
        self.chk_updates.toggled.connect(self.on_check_updates)
        v.addWidget(self.chk_updates)
        hl = QHBoxLayout()
        for name in zc.USER_LISTS:
            b = QPushButton(name)
            b.clicked.connect(lambda _, n=name: (self.z.ensure_user_lists(self.log),
                                                 self.open_path(self.zdir / "lists" / n)))
            hl.addWidget(b)
        v.addWidget(QLabel("Пользовательские списки (открыть в блокноте):", objectName="muted"))
        v.addLayout(hl)
        lay.addWidget(gb3)
        lay.addStretch(1)
        self.busy_widgets += [self.btn_gf, self.btn_ipset, self.btn_ipset_upd, self.btn_hosts, self.btn_hosts_rm]
        return w

    # ------------------------------------------------ вкладка «Исключения»
    def _build_excl_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(14, 14, 14, 14)
        outer.setSpacing(10)
        lay = QHBoxLayout()
        lay.setSpacing(12)

        gb = QGroupBox("Сайты")
        v = QVBoxLayout(gb)
        v.addWidget(QLabel("zapret не будет трогать эти сайты и все их поддомены. Помогает, когда без zapret "
                           "сайт работает, а с ним тормозит или не грузит картинки.",
                           objectName="muted", wordWrap=True))
        h = QHBoxLayout()
        self.ed_site = QLineEdit(placeholderText="Ссылка или домен (можно несколько через пробел)")
        self.ed_site.returnPressed.connect(self.on_site_add)
        b_add = QPushButton("Добавить", objectName="primary")
        b_add.clicked.connect(self.on_site_add)
        h.addWidget(self.ed_site, 1)
        h.addWidget(b_add)
        v.addLayout(h)
        self.lst_sites = QListWidget()
        self.lst_sites.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        v.addWidget(self.lst_sites, 1)
        h2 = QHBoxLayout()
        b_del = QPushButton("Удалить выбранное")
        b_del.clicked.connect(self.on_site_del)
        b_open = QPushButton("Открыть файл")
        b_open.clicked.connect(lambda: self.open_path(self.zdir / "lists" / zc.SITE_EXCLUDE_FILE))
        h2.addWidget(b_del)
        h2.addStretch(1)
        h2.addWidget(b_open)
        v.addLayout(h2)
        lay.addWidget(gb, 1)

        gb2 = QGroupBox("Игры и программы")
        v2 = QVBoxLayout(gb2)
        v2.addWidget(QLabel("Исключает серверы игры по IP — если с zapret игра лагает или не подключается. "
                            "Нажмите «Записать», запустите игру и зайдите в матч, затем остановите запись "
                            "и отметьте игру.", objectName="muted", wordWrap=True))
        self.btn_rec = QPushButton("●  Записать адреса игры", objectName="success")
        self.btn_rec.clicked.connect(self.on_rec_toggle)
        v2.addWidget(self.btn_rec)
        self.lbl_rec = QLabel("", objectName="muted", wordWrap=True)
        self.lbl_rec.setVisible(False)
        v2.addWidget(self.lbl_rec)
        sp = QHBoxLayout()
        self.lst_groups = QListWidget()
        self.lst_groups.currentRowChanged.connect(lambda _: self.show_group_ips())
        self.lst_ips = QListWidget()
        self.lst_ips.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        sp.addWidget(self.lst_groups, 1)
        sp.addWidget(self.lst_ips, 1)
        v2.addLayout(sp, 1)
        h3 = QHBoxLayout()
        b_ip = QPushButton("Добавить IP")
        b_ip.clicked.connect(self.on_ip_add)
        b_ipdel = QPushButton("Удалить адрес")
        b_ipdel.clicked.connect(self.on_ip_del)
        b_gdel = QPushButton("Удалить группу", objectName="danger")
        b_gdel.clicked.connect(self.on_group_del)
        for b in (b_ip, b_ipdel, b_gdel):
            h3.addWidget(b)
        v2.addLayout(h3)
        lay.addWidget(gb2, 1)
        outer.addLayout(lay, 1)

        hb = QHBoxLayout()
        self.lbl_excl = QLabel("", objectName="muted")
        self.btn_excl_apply = QPushButton("Применить изменения", objectName="primary")
        self.btn_excl_apply.clicked.connect(self.on_excl_apply)
        self.btn_excl_apply.setEnabled(False)
        hb.addWidget(self.lbl_excl, 1)
        hb.addWidget(self.btn_excl_apply)
        outer.addLayout(hb)

        self.recorder: zc.FlowRecorder | None = None
        self.rec_timer = QTimer(self, interval=700, timeout=self._rec_tick)
        self.excl_dirty = False
        self.busy_widgets += [self.btn_excl_apply]
        return w

    def game_groups(self) -> dict[str, list[str]]:
        g = self.cfg.get("game_excludes")
        return g if isinstance(g, dict) else {}

    def set_excl_dirty(self, dirty: bool):
        self.excl_dirty = dirty
        self.btn_excl_apply.setEnabled(dirty)
        self.lbl_excl.setText("Есть несохранённые в службе изменения — нажмите «Применить»" if dirty else "")

    def reload_excl(self):
        z = self.z
        self.lst_sites.clear()
        for d in sorted(zc.read_user_list(z, zc.SITE_EXCLUDE_FILE)):
            self.lst_sites.addItem(d)
        in_file = zc.read_user_list(z, zc.IP_EXCLUDE_FILE)
        grouped = {ip for ips in self.game_groups().values() for ip in ips}
        self._manual_ips = [ip for ip in in_file if ip not in grouped]
        cur = self.lst_groups.currentItem()
        cur_key = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        self.lst_groups.blockSignals(True)
        self.lst_groups.clear()
        for name, ips in sorted(self.game_groups().items(), key=lambda kv: kv[0].lower()):
            it = QListWidgetItem(f"🎮  {name}  ·  {len(ips)}")
            it.setData(Qt.ItemDataRole.UserRole, name)
            self.lst_groups.addItem(it)
        it = QListWidgetItem(f"✎  Вручную  ·  {len(self._manual_ips)}")
        it.setData(Qt.ItemDataRole.UserRole, "")
        self.lst_groups.addItem(it)
        self.lst_groups.blockSignals(False)
        row = 0
        for i in range(self.lst_groups.count()):
            if self.lst_groups.item(i).data(Qt.ItemDataRole.UserRole) == cur_key:
                row = i
        self.lst_groups.setCurrentRow(row)
        self.show_group_ips()

    def current_group(self) -> str | None:
        it = self.lst_groups.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def show_group_ips(self):
        self.lst_ips.clear()
        g = self.current_group()
        if g is None:
            return
        ips = self._manual_ips if g == "" else self.game_groups().get(g, [])
        for ip in sorted(ips, key=_ip_sort_key):
            self.lst_ips.addItem(ip)

    def _save_ips(self, groups: dict[str, list[str]], manual: list[str]):
        self.set_cfg("game_excludes", groups)
        entries = list(manual)
        for ips in groups.values():
            entries += ips
        try:
            self.z.ensure_user_lists()
            zc.write_user_list(self.z, zc.IP_EXCLUDE_FILE, entries)
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, f"Не удалось записать {zc.IP_EXCLUDE_FILE}: {e}")
            return
        self.set_excl_dirty(True)
        self.reload_excl()

    def on_site_add(self):
        raw = zc.split_entries(self.ed_site.text())
        if not raw:
            return
        good, bad = [], []
        for t in raw:
            d = zc.normalize_domain(t)
            (good if d else bad).append(d or t)
        if bad:
            QMessageBox.warning(self, APP_TITLE, "Не похоже на адрес сайта:\n" + "\n".join(bad) +
                                "\n\nIP-адреса добавляйте справа, в «Игры и программы» → «Добавить IP».")
        if not good:
            return
        cur = zc.read_user_list(self.z, zc.SITE_EXCLUDE_FILE)
        new = [d for d in good if d not in cur]
        try:
            self.z.ensure_user_lists()
            zc.write_user_list(self.z, zc.SITE_EXCLUDE_FILE, cur + new)
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, f"Не удалось записать {zc.SITE_EXCLUDE_FILE}: {e}")
            return
        self.ed_site.clear()
        if new:
            self.log("Исключены сайты: " + ", ".join(new))
            self.set_excl_dirty(True)
        self.reload_excl()

    def on_site_del(self):
        sel = {it.text() for it in self.lst_sites.selectedItems()}
        if not sel:
            return
        cur = zc.read_user_list(self.z, zc.SITE_EXCLUDE_FILE)
        zc.write_user_list(self.z, zc.SITE_EXCLUDE_FILE, [d for d in cur if d not in sel])
        self.log("Убраны из исключений: " + ", ".join(sorted(sel)))
        self.set_excl_dirty(True)
        self.reload_excl()

    def on_ip_add(self):
        g = self.current_group()
        where = "«Вручную»" if not g else f"«{g}»"
        text, ok = QInputDialog.getText(self, APP_TITLE, f"IP-адреса или подсети для группы {where}\n"
                                                         f"(например 34.120.5.7 или 34.120.5.0/24):")
        if not ok:
            return
        good, bad = [], []
        for t in zc.split_entries(text):
            n = zc.normalize_ip(t)
            (good if n else bad).append(n or t)
        if bad:
            QMessageBox.warning(self, APP_TITLE, "Не похоже на IP-адрес:\n" + "\n".join(bad))
        if not good:
            return
        groups = {k: list(v) for k, v in self.game_groups().items()}
        manual = list(self._manual_ips)
        target = manual if not g else groups.setdefault(g, [])
        target += [ip for ip in good if ip not in target]
        self._save_ips(groups, manual)

    def on_ip_del(self):
        sel = {it.text() for it in self.lst_ips.selectedItems()}
        g = self.current_group()
        if not sel or g is None:
            return
        groups = {k: [ip for ip in v if not (k == g and ip in sel)] for k, v in self.game_groups().items()}
        manual = [ip for ip in self._manual_ips if not (g == "" and ip in sel)]
        self._save_ips(groups, manual)

    def on_group_del(self):
        g = self.current_group()
        if not g:
            return
        if QMessageBox.question(self, APP_TITLE, f"Убрать игру «{g}» из исключений?") \
                != QMessageBox.StandardButton.Yes:
            return
        groups = {k: v for k, v in self.game_groups().items() if k != g}
        self._save_ips(groups, list(self._manual_ips))
        self.log(f"Игра «{g}» убрана из исключений")

    def on_excl_apply(self):
        if zc.service_state(zc.SERVICE_NAME) == "RUNNING":
            if self.need_admin():
                return
            z = self.z
            self.run_task(lambda w: zc.restart_service(w.log.emit, z),
                          on_done=lambda _: self.set_excl_dirty(False))
        else:
            self.log("Исключения сохранены — применятся при следующем включении zapret")
            self.set_excl_dirty(False)

    # запись соединений
    def _set_rec_button(self, recording: bool):
        self.btn_rec.setText("■  Остановить запись" if recording else "●  Записать адреса игры")
        self.btn_rec.setObjectName("danger" if recording else "success")
        self.btn_rec.style().unpolish(self.btn_rec)
        self.btn_rec.style().polish(self.btn_rec)
        self.lbl_rec.setVisible(recording)

    def _rec_tick(self):
        r = self.recorder
        if not r:
            return
        if not r.running:
            self.on_rec_toggle()  # поток упал — завершаем запись и показываем ошибку
            return
        self.lbl_rec.setText(f"Идёт запись… Запустите игру и зайдите в матч (минуты хватит). "
                             f"Найдено адресов: {r.count()}")

    def on_rec_toggle(self):
        if self.recorder is None:
            if self.need_admin():
                return
            rec = zc.FlowRecorder(self.z)
            try:
                rec.start()
            except Exception as e:  # noqa: BLE001
                show_error(self, str(e))
                return
            self.recorder = rec
            self.log("Запись соединений начата")
            self._set_rec_button(True)
            self._rec_tick()
            self.rec_timer.start()
            return
        rec, self.recorder = self.recorder, None
        self.rec_timer.stop()
        flows = rec.stop()
        self._set_rec_button(False)
        self.log(f"Запись соединений остановлена, программ: {len(flows)}")
        if rec.error:
            show_error(self, f"Запись прервалась: {rec.error}")
        if not flows:
            QMessageBox.information(self, APP_TITLE, "Новых соединений не было. Начните запись, "
                                                     "а потом запустите игру и зайдите в матч.")
            return
        dlg = RecordDialog(flows, self)
        if not dlg.exec():
            return
        name, entries = dlg.result_entries()
        groups = {k: list(v) for k, v in self.game_groups().items()}
        tgt = groups.setdefault(name, [])
        tgt += [e for e in entries if e not in tgt]
        self._save_ips(groups, list(self._manual_ips))
        for i in range(self.lst_groups.count()):
            if self.lst_groups.item(i).data(Qt.ItemDataRole.UserRole) == name:
                self.lst_groups.setCurrentRow(i)
        self.log(f"Игра «{name}»: в исключениях {len(tgt)} адресов")

    # ------------------------------------------------ config / избранное
    def set_cfg(self, key, value):
        self.cfg[key] = value
        save_config(self.cfg)

    def favorites(self) -> list[str]:
        return list(self.cfg.get("favorites", []))

    def toggle_favorite(self, name: str | None):
        if not name:
            return
        favs = self.favorites()
        if name in favs:
            favs.remove(name)
            self.log(f"Убрано из избранного: {name}")
        else:
            favs.append(name)
            self.log(f"Добавлено в избранное: {name}")
        self.set_cfg("favorites", favs)
        self.reload_all()

    def update_fav_button(self):
        name = self.selected_strategy()
        self.btn_fav.setText("♡  Убрать из избранного" if name in self.favorites() else "♥  В избранное")
        self.btn_fav.setEnabled(bool(name) and not (self.worker and self.worker.isRunning()))

    def on_strat_menu(self, pos):
        it = self.list_strat.itemAt(pos)
        name = it.data(Qt.ItemDataRole.UserRole) if it else None
        if not name:
            return
        self.list_strat.setCurrentItem(it)
        m = QMenu(self)
        m.addAction("Установить службу", self.on_install)
        m.addAction("♡  Убрать из избранного" if name in self.favorites() else "♥  Добавить в избранное",
                    lambda: self.toggle_favorite(name))
        m.exec(self.list_strat.viewport().mapToGlobal(pos))

    def last_strategy(self) -> str | None:
        name = self.cfg.get("last_strategy")
        return name if name and name in self.z.strategies() else None

    # ------------------------------------------------ трей
    def make_tray_icon(self, color: str) -> QIcon:
        base = QIcon(res("icon.ico")).pixmap(64, 64)
        if base.isNull():
            base = QPixmap(64, 64)
            base.fill(QColor("#3d6df2"))
        pm = QPixmap(base)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#17181c"), 4))
        p.setBrush(QColor(color))
        p.drawEllipse(36, 36, 26, 26)
        p.end()
        return QIcon(pm)

    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_icons = {"on": self.make_tray_icon(GREEN), "stopped": self.make_tray_icon(YELLOW),
                           "off": self.make_tray_icon(GREY)}
        self.tray = QSystemTrayIcon(self.tray_icons["off"], self)
        self.tray_menu = QMenu()
        self.tray_menu.aboutToShow.connect(self.build_tray_menu)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.on_tray_activated)
        self.tray.setToolTip(APP_TITLE)
        self.tray.show()

    def on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def tray_notify(self, text: str, error=False):
        if self.tray and not self.isVisible():
            self.tray.showMessage(APP_TITLE, text, QSystemTrayIcon.MessageIcon.Warning if error
                                  else QSystemTrayIcon.MessageIcon.Information, 4000)

    def build_tray_menu(self):
        m = self.tray_menu
        m.clear()
        z = self.z
        st = zc.service_state(zc.SERVICE_NAME)
        cur = zc.get_registered_strategy() if st else None
        busy = bool(self.worker and self.worker.isRunning())
        if not z.is_installed():
            head = m.addAction("zapret не установлен")
        elif st == "RUNNING":
            head = m.addAction(self.tray_icons["on"], f"zapret работает · {cur or '?'}")
        elif st:
            head = m.addAction(self.tray_icons["stopped"], f"служба zapret остановлена · {cur or '?'}")
        else:
            head = m.addAction(self.tray_icons["off"], "zapret выключен")
        head.setEnabled(False)
        if busy:
            m.addAction("⏳  Идёт операция, подождите…").setEnabled(False)
        m.addSeparator()

        if z.is_installed():
            if st:
                a = m.addAction("⏻  Выключить zapret", self.tray_turn_off)
            else:
                last = self.last_strategy()
                a = m.addAction(f"⏻  Включить zapret  ({last})" if last else "⏻  Включить zapret…", self.tray_turn_on)
            a.setEnabled(not busy)

            fm = m.addMenu("♥  Избранные стратегии")
            favs = [n for n in self.favorites() if n in z.strategies()]
            if not favs:
                fm.addAction("пусто — добавьте в окне (♥)").setEnabled(False)
            for n in favs:
                act = fm.addAction(n, lambda n=n: self.tray_install(n))
                act.setCheckable(True)
                act.setChecked(n == cur and st == "RUNNING")
                act.setEnabled(not busy)

            gf = z.game_filter()
            names = {"disabled": "Выключен", "all": "TCP и UDP", "tcp": "Только TCP", "udp": "Только UDP"}
            gm = m.addMenu(f"Game Filter: {names[gf['mode']]}")
            grp = QActionGroup(gm)
            for key, title in names.items():
                act = gm.addAction(title, lambda k=key: self.tray_set_game_filter(k))
                act.setCheckable(True)
                act.setChecked(gf["mode"] == key)
                act.setEnabled(not busy)
                grp.addAction(act)

            ipm_names = {"loaded": "loaded — по списку IP", "none": "none — выключен", "any": "any — все IP"}
            mode = z.ipset_mode()
            im = m.addMenu(f"IPSet: {mode}")
            igrp = QActionGroup(im)
            for key, title in ipm_names.items():
                act = im.addAction(title, lambda k=key: self.tray_set_ipset(k))
                act.setCheckable(True)
                act.setChecked(mode == key)
                act.setEnabled(not busy)
                igrp.addAction(act)
            m.addSeparator()

        m.addAction("Открыть окно", self.show_window)
        m.addAction("✕  Закрыть Zapret Manager", self.quit_app)

    def tray_guard(self) -> bool:
        if self.worker and self.worker.isRunning():
            self.tray_notify("Подождите, ещё выполняется предыдущая операция")
            return False
        if zc.IS_WIN and not zc.is_admin():
            self.show_window()
            self.need_admin()
            return False
        return True

    def install_strategy(self, name: str, notify=False):
        """Установка службы с записью последней стратегии."""
        z = self.z
        self.stop_test(quiet=True)

        def done(_):
            self.set_cfg("last_strategy", name)
            if notify:
                self.tray_notify(f"zapret включён: {name}")
        self.run_task(lambda w: zc.install_service(z, name, w.log.emit), on_done=done)

    def tray_install(self, name: str):
        if self.tray_guard():
            self.install_strategy(name, notify=True)

    def tray_turn_on(self):
        if not self.tray_guard():
            return
        last = self.last_strategy() or (zc.get_registered_strategy() if zc.get_registered_strategy() in self.z.strategies() else None)
        if not last:
            self.show_window()
            QMessageBox.information(self, APP_TITLE, "Ещё ни одна стратегия не запускалась. Выберите стратегию в списке "
                                                     "и нажмите «Установить службу».")
            return
        self.install_strategy(last, notify=True)

    def tray_turn_off(self):
        if not self.tray_guard():
            return
        cur = zc.get_registered_strategy()
        if cur:
            self.set_cfg("last_strategy", cur)
        self.stop_test(quiet=True)
        self.run_task(lambda w: (zc.remove_all_services(w.log.emit), w.log.emit("zapret выключен")),
                      on_done=lambda _: self.tray_notify("zapret выключен"))

    def tray_set_game_filter(self, mode: str):
        if not self.tray_guard():
            return
        z = self.z
        gf = z.game_filter()
        z.save_game_filter(mode, gf["tcp"], gf["udp"])
        self.log(f"Game Filter: {mode}")
        cur = zc.get_registered_strategy()
        if zc.service_state(zc.SERVICE_NAME) and cur and cur in z.strategies():
            self.install_strategy(cur)  # режим «запекается» в аргументы службы — переустанавливаем
            self.tray_notify(f"Game Filter: {mode}, служба переустанавливается…")
        else:
            self.reload_all()
            self.tray_notify(f"Game Filter: {mode} (применится при включении zapret)")

    def tray_set_ipset(self, mode: str):
        if not self.tray_guard():
            return
        z = self.z
        try:
            z.set_ipset_mode(mode)
        except Exception as e:
            self.log(f"✖ IPSet: {e}")
            self.tray_notify(str(e), error=True)
            if self.isVisible():
                show_error(self, str(e))
            return
        self.log(f"Режим IPSet: {z.ipset_mode()}")
        if zc.service_state(zc.SERVICE_NAME) == "RUNNING":
            # список IP winws читает при старте — перезапускаем службу
            self.run_task(lambda w: zc.restart_service(w.log.emit, z),
                          on_done=lambda _: self.tray_notify(f"IPSet: {mode}, служба перезапущена"))
        else:
            self.reload_all()
            self.tray_notify(f"IPSet: {mode} (применится при включении zapret)")

    def quit_app(self):
        if self.worker and self.worker.isRunning():
            self.show_window()
            QMessageBox.information(self, APP_TITLE, "Дождитесь завершения текущей операции.")
            return
        self.quitting = True
        self.close()

    # ------------------------------------------------ автозапуск
    def autostart_target(self) -> tuple[str, str]:
        """(команда, аргументы) для запуска этой копии программы в трее."""
        if getattr(sys, "frozen", False):
            return sys.executable, "--tray"
        exe = Path(sys.executable)
        w = exe.with_name("pythonw.exe")
        return str(w if w.exists() else exe), subprocess.list2cmdline([str(Path(__file__).resolve()), "--tray"])

    def sync_autostart_checkbox(self):
        cmd = zc.autostart_command() if zc.IS_WIN else None
        self.chk_autostart.blockSignals(True)
        self.chk_autostart.setChecked(cmd is not None)
        self.chk_autostart.blockSignals(False)
        # портабл-версию перенесли в другую папку — обновляем путь в задаче
        target, args = self.autostart_target()
        if cmd and cmd.lower() != target.lower() and zc.is_admin():
            try:
                zc.set_autostart(True, target, args, lambda _: None)
                write_log_file(f"Путь автозапуска обновлён: {target}")
            except Exception as e:
                write_log_file(f"Не удалось обновить автозапуск: {e}")

    def on_autostart(self, on: bool):
        if self.need_admin():
            self.sync_autostart_checkbox()
            return
        try:
            target, args = self.autostart_target()
            zc.set_autostart(on, target, args, self.log)
        except Exception as e:
            self.log(f"✖ Ошибка: {e}")
            show_error(self, str(e), traceback.format_exc())
        self.sync_autostart_checkbox()

    # ------------------------------------------------ helpers
    @property
    def z(self) -> zc.Zapret:
        return zc.Zapret(self.zdir)

    def log(self, text: str):
        self.log_box.appendPlainText(text)
        self.log_box.moveCursor(QTextCursor.MoveOperation.End)
        write_log_file(text)

    def set_busy(self, busy: bool):
        for wdg in self.busy_widgets:
            wdg.setEnabled(not busy)
        if not busy:
            self.update_buttons()

    def run_task(self, fn, *args, on_done=None, on_error=None, on_progress=None, quiet_fail=False, **kwargs):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, APP_TITLE, "Дождитесь завершения текущей операции.")
            return
        self.set_busy(True)
        w = Worker(fn, *args, **kwargs)
        state = {"ok": False, "res": None, "err": None, "tb": ""}
        w.log.connect(self.log)
        w.progress.connect(on_progress or self._on_progress)
        w.done.connect(lambda r: state.update(ok=True, res=r))
        w.failed.connect(lambda m, tb: state.update(err=m, tb=tb))

        def finished():
            self.worker = None
            self.set_busy(False)
            self.reload_all()
            if state["ok"]:
                if on_done:
                    on_done(state["res"])
            else:
                self.log(f"✖ Ошибка: {humanize_error(state['err'])}")
                if on_error:
                    on_error(state["err"])
                if not quiet_fail:
                    show_error(self, state["err"] or "Неизвестная ошибка", state["tb"])
        w.finished.connect(finished)
        self.worker = w
        w.start()

    def check_app_update_at_start(self):
        if not self.chk_app_update.isChecked():
            return
        if self.worker and self.worker.isRunning() or QApplication.activeModalWidget():
            QTimer.singleShot(1000, self.check_app_update_at_start)
            return
        self.check_app_update(automatic=True)

    def check_app_update(self, automatic=False):
        self.app_release = None
        self.btn_app_install.hide()
        self.lbl_app_update.setText("Проверяю релизы Zapret Manager на GitHub…")
        self.run_task(lambda _: app_updater.check_latest(APP_VERSION),
                      on_done=lambda release: self.show_app_update(release, automatic),
                      on_error=lambda message: self.lbl_app_update.setText(message),
                      quiet_fail=automatic)

    def show_app_update(self, release: app_updater.Release | None, automatic: bool):
        self.app_release = release
        if release is None:
            self.lbl_app_update.setText(f"Установлена последняя версия Zapret Manager {APP_VERSION}.")
            return
        message = f"Доступен Zapret Manager {release.version}."
        can_install = getattr(sys, "frozen", False) and bool(release.url)
        self.btn_app_install.setVisible(can_install)
        if not can_install:
            message += " Откройте релиз на GitHub."
        self.lbl_app_update.setText(message)
        self.log(message)
        if automatic and not self.isVisible():
            self.tray_notify(message)

    def install_app_update(self):
        release = self.app_release
        if not release or not release.url or not getattr(sys, "frozen", False):
            return
        dialog = QMessageBox(QMessageBox.Icon.Question, APP_TITLE,
                             f"Обновить Zapret Manager до {release.version} и перезапустить приложение?",
                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        if release.notes:
            dialog.setDetailedText(release.notes)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        if dialog.exec() != QMessageBox.StandardButton.Yes:
            return
        executable = Path(sys.executable)
        self.lbl_app_update.setText(f"Скачиваю Zapret Manager {release.version}…")

        def install(staged):
            try:
                app_updater.apply_update(executable, staged, release)
            except OSError as error:
                staged.unlink(missing_ok=True)
                self.lbl_app_update.setText("Не удалось запустить обновление Zapret Manager.")
                show_error(self, str(error), traceback.format_exc())
                return
            self.quit_app()

        self.run_task(lambda worker: app_updater.download_update(release, executable, worker.progress.emit),
                      on_done=install, on_error=lambda message: self.lbl_app_update.setText(message),
                      on_progress=lambda done, total: self.lbl_app_update.setText(
                          f"Скачиваю Zapret Manager {release.version} · {min(done * 100 // total, 100)} %"))

    def _on_progress(self, done: int, total: int):
        if total > 0:
            self.pbar.setMaximum(total)
            self.pbar.setValue(done)
            self.pbar.setFormat(f"{done // 1024} / {total // 1024} КБ")
        else:
            self.pbar.setMaximum(0)

    def need_admin(self) -> bool:
        if zc.IS_WIN and not zc.is_admin():
            QMessageBox.warning(self, APP_TITLE, "Нужны права администратора. Перезапустите программу от имени администратора.")
            return True
        return False

    def open_path(self, p: Path):
        if not p.exists():
            QMessageBox.warning(self, APP_TITLE, f"Не найдено: {p}")
            return
        if zc.IS_WIN:
            os.startfile(str(p))

    def selected_strategy(self) -> str | None:
        it = self.list_strat.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    # ------------------------------------------------ refresh
    def set_zdir(self, path: str):
        p = Path(path.strip().strip('"'))
        if p == self.zdir:
            return
        self.zdir = p
        self.cfg["zapret_dir"] = path_to_cfg(p)
        save_config(self.cfg)
        self.reload_all()

    def reload_all(self):
        z = self.z
        self.ed_dir.setText(str(self.zdir))
        cur = zc.get_registered_strategy() if zc.service_state(zc.SERVICE_NAME) else None
        sel = self.selected_strategy() or cur
        self.list_strat.blockSignals(True)
        self.list_strat.clear()
        names = z.strategies()
        favs = [n for n in self.favorites() if n in names]
        rest = [n for n in names if n not in favs]

        def add(name, fav):
            it = QListWidgetItem(("♥  " if fav else "     ") + name + ("     ★ сейчас" if name == cur else ""))
            it.setData(Qt.ItemDataRole.UserRole, name)
            if fav:
                it.setForeground(QColor("#ff8fb1"))
            if name == cur:
                f = it.font()
                f.setBold(True)
                it.setFont(f)
            self.list_strat.addItem(it)
            if name == sel:
                self.list_strat.setCurrentItem(it)

        for n in favs:
            add(n, True)
        if favs and rest:
            sep = QListWidgetItem("Другие стратегии")
            sep.setFlags(Qt.ItemFlag.NoItemFlags)
            sep.setForeground(QColor("#a6b3c8"))
            self.list_strat.addItem(sep)
        for n in rest:
            add(n, False)
        self.list_strat.blockSignals(False)
        self.update_fav_button()

        gf = z.game_filter()
        self.gf_radio.get(gf["mode"], self.gf_radio["disabled"]).setChecked(True)
        self.ed_tcp.setText(gf["tcp"])
        self.ed_udp.setText(gf["udp"])
        idx = self.cmb_ipset.findData(z.ipset_mode())
        self.cmb_ipset.setCurrentIndex(max(idx, 0))
        self.chk_updates.blockSignals(True)
        self.chk_updates.setChecked(z.check_updates_enabled())
        self.chk_updates.blockSignals(False)
        self.reload_excl()
        self.refresh_status()
        self.update_release_label()

    def refresh_status(self):
        st = zc.service_state(zc.SERVICE_NAME)
        if st is None:
            self.lbl_service.setText(dot(GREY, "не установлена"))
        elif st == "RUNNING":
            self.lbl_service.setText(dot(GREEN, "работает"))
        elif st == "STOPPED":
            self.lbl_service.setText(dot(RED, "остановлена"))
        else:
            self.lbl_service.setText(dot(YELLOW, st))
        engine = zc.service_engine() if st else None
        running = zc.process_running(engine) if engine else zc.engine_running()
        self.lbl_engine_name.setText(engine or "Ядро")
        self.lbl_engine.setText(dot(GREEN, "работает") if running else dot(GREY, "остановлено"))
        cur = zc.get_registered_strategy() if st else None
        self.lbl_strategy.setText(cur or "—")
        if cur and cur != self.cfg.get("last_strategy") and st == "RUNNING":
            self.set_cfg("last_strategy", cur)
        if self.tray:
            state = "on" if st == "RUNNING" else ("stopped" if st else "off")
            if state != self.tray_state:
                self.tray_state = state
                self.tray.setIcon(self.tray_icons[state])
            tip = {"on": f"zapret работает · {cur or '?'}", "stopped": "служба zapret остановлена",
                   "off": "zapret выключен"}[state]
            self.tray.setToolTip(f"{APP_TITLE}\n{tip}")
        z = self.z
        ver = z.version()
        self.lbl_version.setText(ver or dot(GREY, "не найден"))

        if z.is_installed():
            gf = z.game_filter()
            gf_text = {"disabled": dot(GREY, "выключен"), "all": dot(GREEN, "TCP + UDP"),
                       "tcp": dot(GREEN, "TCP"), "udp": dot(GREEN, "UDP")}[gf["mode"]]
            self.lbl_gf.setText(gf_text)
            self.lbl_gf.setToolTip(f"TCP: {gf['tcp']}\nUDP: {gf['udp']}")
            mode = z.ipset_mode()
            self.lbl_ipset.setText({"loaded": dot(GREEN, "loaded"), "none": dot(GREY, "none"),
                                    "any": dot(YELLOW, "any")}[mode])
        else:
            self.lbl_gf.setText("—")
            self.lbl_ipset.setText("—")
        hs = zc.hosts_status() if zc.IS_WIN else "absent"
        self.lbl_hosts.setText({"installed": dot(GREEN, "записи zapret есть"),
                                "manual": dot(YELLOW, "есть ручные записи"),
                                "absent": dot(GREY, "не изменён")}[hs])

        if self.test_proc and self.test_proc.poll() is not None:
            code = self.test_proc.returncode
            self.test_proc = None
            self.log(f"Тестовый запуск завершился (код {code})")
            try:
                tail = Path(self.test_out).read_text("utf-8", errors="replace").strip().splitlines()[-12:]
            except Exception:
                tail = []
            for l in tail:
                self.log("    " + l)
            if code != 0:
                show_error(self, "Ядро zapret завершилось сразу после запуска — стратегия не работает с текущими "
                                 "настройками.", "\n".join(tail))
        if self.tests_proc and self.tests_proc.poll() is not None:
            self.tests_proc = None
            self._after_tests()
        self.update_buttons()

    def update_buttons(self):
        if self.worker and self.worker.isRunning():
            return
        installed = self.z.is_installed()
        has_svc = zc.service_state(zc.SERVICE_NAME) is not None
        self.btn_get_zapret.setVisible(False)  # кнопки скачивания теперь в заглушке на месте списка
        self.strat_stack.setCurrentIndex(0 if installed else 1)
        self.lbl_strat_caption.setVisible(installed)
        self.btn_tests.setEnabled(installed and self.tests_proc is None)
        self.btn_console.setEnabled(installed)
        self.btn_install.setEnabled(installed)
        self.update_fav_button()
        self.btn_restart.setEnabled(has_svc)
        self.btn_test.setEnabled(installed or self.test_proc is not None)
        self.btn_test.setText("■  Остановить" if self.test_proc else "▶  Запустить")
        self.btn_test.setObjectName("danger" if self.test_proc else "success")
        self.btn_test.style().unpolish(self.btn_test)
        self.btn_test.style().polish(self.btn_test)

    # ------------------------------------------------ releases
    def load_releases(self):
        if self.worker and self.worker.isRunning():
            return
        self.log("Получение списка релизов с GitHub...")
        self.run_task(lambda w: zc.fetch_releases(), on_done=self._on_releases, quiet_fail=True)

    def latest_release(self) -> dict | None:
        return next((r for r in self.releases if not r.get("prerelease")), self.releases[0] if self.releases else None)

    def _on_releases(self, rels: list[dict]):
        self.releases = rels
        latest = self.latest_release()
        self.cmb_rel.clear()
        for r in rels:
            txt = r["version"] + (f"  ({r['date']})" if r["date"] else "")
            if r is latest:
                txt += "  · последняя стабильная" if not r.get("prerelease") else "  · последняя доступная"
            if r.get("prerelease"):
                txt += "  · предварительная"
            self.cmb_rel.addItem(txt, r)
        if latest:
            self.cmb_rel.setCurrentIndex(rels.index(latest))
            self.log(f"Последний релиз Flowseal на GitHub: {latest['version']}")
        self.update_release_label()

    def update_release_label(self):
        local = self.z.version()
        installed = self.z.is_installed()
        if not self.releases:
            self.lbl_upd.setText(f"Установлен Flowseal {local}" if local else ("Версия Flowseal неизвестна" if installed else "Flowseal не установлен"))
            self.btn_update.setText("Обновить" if installed else "Скачать и установить")
            return
        latest = self.latest_release()["version"]
        if not installed:
            self.lbl_upd.setText(f"zapret не найден в папке. Будет скачан релиз с GitHub.")
            self.btn_update.setText("Скачать и установить")
        elif not zc.version_tuple(local) or not zc.version_tuple(latest):
            self.lbl_upd.setText(f"Установлен Flowseal {local}" if local else "Версия Flowseal неизвестна")
            self.btn_update.setText("Установить выбранный релиз")
        elif zc.version_tuple(local) < zc.version_tuple(latest):
            self.lbl_upd.setText(f"<span style='color:{YELLOW}'>Доступно обновление Flowseal {local} → {latest}</span>")
            self.btn_update.setText("Обновить")
        else:
            self.lbl_upd.setText(f"<span style='color:{GREEN}'>Установлен Flowseal {local}</span>")
            self.btn_update.setText("Установить выбранный релиз")

    # ------------------------------------------------ actions
    def on_browse(self):
        d = QFileDialog.getExistingDirectory(self, "Папка zapret", str(self.zdir.parent))
        if d:
            self.set_zdir(d)

    def on_install(self):
        if self.need_admin():
            return
        name = self.selected_strategy()
        if not name:
            QMessageBox.information(self, APP_TITLE, "Выберите стратегию в списке.")
            return
        self.install_strategy(name)

    def on_restart(self):
        if self.need_admin():
            return
        # аргументы «запечены» в службу, поэтому переустанавливаем её с текущей стратегией
        cur = zc.get_registered_strategy()
        z = self.z
        if cur and cur in z.strategies():
            self.install_strategy(cur)
        else:
            self.run_task(lambda w: zc.restart_service(w.log.emit, z))

    def on_remove(self):
        if self.need_admin():
            return
        if QMessageBox.question(self, APP_TITLE, "Удалить службу zapret и драйвер WinDivert?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.stop_test(quiet=True)
        self.run_task(lambda w: (zc.remove_all_services(w.log.emit), w.log.emit("Службы удалены ✔")))

    def on_test_toggle(self):
        if self.test_proc:
            self.stop_test()
            return
        if self.need_admin():
            return
        name = self.selected_strategy()
        if not name:
            QMessageBox.information(self, APP_TITLE, "Выберите стратегию в списке.")
            return
        if zc.service_state(zc.SERVICE_NAME) == "RUNNING":
            QMessageBox.information(self, APP_TITLE, "Служба zapret уже работает. Удалите службу, чтобы проверить стратегию отдельно.")
            return
        try:
            z = self.z
            z.ensure_user_lists(self.log)
            cmd = z.service_bin_path(name)
            if missing := z.missing_files(cmd):
                raise RuntimeError("Стратегия ссылается на отсутствующие файлы:\n" + "\n".join(missing))
            zc.enable_tcp_timestamps()
            zc.kill_winws(self.log)
            import tempfile
            self.test_out = Path(tempfile.gettempdir()) / "zapret_manager_test.txt"
            out = open(self.test_out, "wb")
            self.test_proc = subprocess.Popen(cmd, cwd=str(z.bin), stdout=out, stderr=subprocess.STDOUT,
                                              creationflags=zc.CREATE_NO_WINDOW if zc.IS_WIN else 0)
            out.close()
            self.log(f"Тестовый запуск стратегии «{name}» (PID {self.test_proc.pid})")
        except Exception as e:
            self.log(f"✖ Ошибка: {e}")
            show_error(self, str(e), traceback.format_exc())
        self.update_buttons()

    def stop_test(self, quiet=False):
        if self.test_proc:
            try:
                self.test_proc.kill()
                self.test_proc.wait(5)
            except Exception:
                pass
            self.test_proc = None
            if not quiet:
                self.log("Тестовый запуск остановлен")
        self.update_buttons()

    def on_run_tests(self):
        if self.need_admin():
            return
        ps1 = self.zdir / "utils" / "test zapret.ps1"
        if not ps1.exists():
            QMessageBox.warning(self, APP_TITLE, f"Не найден {ps1}")
            return
        self.stop_test(quiet=True)
        if zc.service_state(zc.SERVICE_NAME) is not None:
            cur = zc.get_registered_strategy()
            txt = (f"Тесты не запускаются, пока установлена служба zapret.\n\n"
                   f"Удалить службу{f' (стратегия «{cur}»)' if cur else ''} на время тестов?\n"
                   f"После закрытия окна тестов программа предложит вернуть её обратно.")
            if QMessageBox.question(self, APP_TITLE, txt) != QMessageBox.StandardButton.Yes:
                return
            self.tests_prev_strategy = cur
            self.run_task(lambda w: zc.remove_all_services(w.log.emit), on_done=lambda _: self._launch_tests(ps1))
        else:
            self.tests_prev_strategy = None
            self._launch_tests(ps1)

    def _launch_tests(self, ps1: Path):
        self.tests_proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
            cwd=str(self.zdir), creationflags=subprocess.CREATE_NEW_CONSOLE if zc.IS_WIN else 0)
        self.log("Запущены тесты стратегий (отдельное окно PowerShell)")
        self.update_buttons()

    def _after_tests(self):
        self.log("Окно тестов закрыто")
        prev, self.tests_prev_strategy = self.tests_prev_strategy, None
        if prev and prev in self.z.strategies():
            if QMessageBox.question(self, APP_TITLE, f"Тесты завершены. Вернуть службу со стратегией «{prev}»?") \
                    == QMessageBox.StandardButton.Yes:
                z = self.z
                self.run_task(lambda w: zc.install_service(z, prev, w.log.emit))

    def on_service_bat(self):
        try:
            zc.open_service_bat(self.z)
            self.log("Открыто меню service.bat в отдельном окне")
        except Exception as e:
            QMessageBox.warning(self, APP_TITLE, str(e))

    def on_get_zapret(self, confirm=True):
        if self.need_admin():
            return
        if confirm and QMessageBox.question(
                self, APP_TITLE, f"Скачать последнюю версию zapret в\n{self.zdir}?") != QMessageBox.StandardButton.Yes:
            return
        zdir = self.zdir
        self.pbar.setMaximum(100)
        self.pbar.setValue(0)
        self.run_task(lambda w: zc.download_and_update(zdir, None, True, w.log.emit,
                                                       lambda d, t: w.progress.emit(d, t), APP_DIR),
                      on_done=self._on_update_done)

    def on_hosts_update(self):
        if self.need_admin():
            return
        def job(w):
            changed = zc.update_hosts(w.log.emit)
            w.log.emit("Проверка: какие адреса отдаёт Windows...")
            good, checked, bad = zc.hosts_resolve_check(w.log.emit)
            return changed, good, checked, bad
        self.run_task(job, on_done=self._on_hosts_done)

    def _on_hosts_done(self, res):
        changed, good, checked, bad = res
        head = "Файл hosts обновлён." if changed else "Файл hosts уже был актуален."
        if checked and good == checked:
            QMessageBox.information(self, APP_TITLE, f"{head}\n\nWindows использует новые записи ✔ "
                                    f"(проверено {checked} адреса).\n\nВажно: браузер с включённым «безопасным DNS» "
                                    f"(DNS over HTTPS) не смотрит в hosts — это нормально.")
        else:
            QMessageBox.warning(self, APP_TITLE, f"{head}\n\nНо Windows отдаёт не те адреса:\n" + "\n".join(bad) +
                                "\n\nЧто может мешать: VPN или DNS-прокси, Adguard, сторонний антивирус. "
                                "Проверьте через минуту ещё раз — DNS-кэш иногда обновляется не сразу.")

    def on_hosts_remove(self):
        if self.need_admin():
            return
        if QMessageBox.question(self, APP_TITLE, "Удалить из hosts записи, добавленные Zapret Manager?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.run_task(lambda w: zc.remove_hosts_block(w.log.emit))

    def on_update(self):
        if self.need_admin():
            return
        rel = self.cmb_rel.currentData()
        if not rel:
            QMessageBox.information(self, APP_TITLE, "Список релизов не загружен — нажмите ⟳.")
            return
        installed = self.z.is_installed()
        msg = (f"Обновить zapret до {rel['version']}?\n\nСлужба будет временно удалена и установлена снова "
               f"с той же стратегией." if installed else f"Скачать zapret {rel['version']} в\n{self.zdir}?")
        if QMessageBox.question(self, APP_TITLE, msg) != QMessageBox.StandardButton.Yes:
            return
        self.stop_test(quiet=True)
        self.pbar.setMaximum(100)
        self.pbar.setValue(0)
        zdir, keep = self.zdir, self.chk_keep.isChecked()
        self.run_task(lambda w: zc.download_and_update(zdir, rel, keep, w.log.emit,
                                                       lambda d, t: w.progress.emit(d, t), APP_DIR),
                      on_done=self._on_update_done)

    def _on_update_done(self, res: dict):
        self.pbar.setMaximum(100)
        self.pbar.setValue(100)
        self.pbar.setFormat("Готово")
        self.log(f"Готово. Версия Flowseal: {res.get('version') or 'неизвестна'}")
        if not self.releases:
            QTimer.singleShot(0, self.load_releases)
        if res.get("missing"):
            names = self.z.strategies()
            name, ok = QInputDialog.getItem(
                self, APP_TITLE, f"Стратегии «{res['strategy']}» больше нет.\nВыберите новую для службы:",
                names, 0, False)
            if ok and name:
                z = self.z
                self.run_task(lambda w: zc.install_service(z, name, w.log.emit))

    def on_save_gf(self):
        mode = next(k for k, r in self.gf_radio.items() if r.isChecked())
        tcp = self.ed_tcp.text().replace(" ", "") or "1024-65535"
        udp = self.ed_udp.text().replace(" ", "") or "1024-65535"
        for n, v in (("TCP", tcp), ("UDP", udp)):
            if not zc.valid_ports(v):
                QMessageBox.warning(self, APP_TITLE, f"Неверный формат {n} портов: {v}\nПример: 1024-1934,1936-65535")
                return
        self.z.save_game_filter(mode, tcp, udp)
        self.log(f"Game Filter: {mode}, TCP {tcp}, UDP {udp}")
        self.apply_to_service()

    def on_ipset_mode(self):
        try:
            self.z.set_ipset_mode(self.cmb_ipset.currentData())
            self.log(f"Режим IPSet: {self.z.ipset_mode()}")
            self.restart_if_running()
        except Exception as e:
            QMessageBox.warning(self, APP_TITLE, str(e))
        self.reload_all()

    def on_ipset_update(self):
        z = self.z

        def job(w):
            z.update_ipset_list(w.log.emit)
        self.run_task(job, on_done=lambda _: self.restart_if_running())

    def on_check_updates(self, on: bool):
        self.z.set_check_updates(on)

    def apply_to_service(self):
        """Game Filter меняет аргументы — службу нужно переустановить с той же стратегией."""
        cur = zc.get_registered_strategy()
        if zc.service_state(zc.SERVICE_NAME) and cur and cur in self.z.strategies():
            if QMessageBox.question(self, APP_TITLE, f"Переустановить службу со стратегией «{cur}», чтобы применить?") \
                    == QMessageBox.StandardButton.Yes and not self.need_admin():
                self.install_strategy(cur)
                return
        self.reload_all()

    def restart_if_running(self):
        if zc.service_state(zc.SERVICE_NAME) == "RUNNING" and not (self.worker and self.worker.isRunning()):
            if QMessageBox.question(self, APP_TITLE, "Перезапустить службу, чтобы применить изменения?") \
                    == QMessageBox.StandardButton.Yes and not self.need_admin():
                z = self.z
                self.run_task(lambda w: zc.restart_service(w.log.emit, z))

    def closeEvent(self, e):
        to_tray = self.tray is not None and self.cfg.get("tray_on_close", True) and not self.quitting
        if to_tray:
            e.ignore()
            self.hide()
            if not self.tray_hint_shown:
                self.tray_hint_shown = True
                self.tray.showMessage(APP_TITLE, "Программа свёрнута в трей и продолжает работать. "
                                                 "Правый клик по значку — меню.",
                                      QSystemTrayIcon.MessageIcon.Information, 4000)
            return
        if self.worker and self.worker.isRunning():
            self.quitting = False
            QMessageBox.information(self, APP_TITLE, "Дождитесь завершения операции.")
            e.ignore()
            return
        if self.test_proc:
            self.stop_test(quiet=True)
        if self.recorder is not None:
            self.recorder.stop()
            self.recorder = None
        if self.tray:
            self.tray.hide()
        write_log_file("==== выход ====")
        e.accept()
        QApplication.instance().quit()


INSTANCE_KEY = "ZapretManager-single-instance-" + (os.environ.get("USERNAME") or "user")


def already_running_dialog() -> bool:
    """Окно «уже запущен». True — показать окно уже открытой копии."""
    d = QDialog()
    d.setWindowTitle(APP_TITLE)
    v = QVBoxLayout(d)
    v.setContentsMargins(20, 18, 20, 16)
    h = QHBoxLayout()
    ic = QLabel()
    ic.setPixmap(d.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation).pixmap(36, 36))
    h.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
    h.addWidget(QLabel("<b style='font-size:12pt'>Zapret Manager уже запущен</b><br><br>"
                       "Скорее всего, он свёрнут в трей — значок у часов.<br>Показать уже открытое окно?"), 1)
    v.addLayout(h)
    b = QHBoxLayout()
    b.addStretch(1)
    ok = QPushButton("Показать окно", objectName="primary")
    ok.clicked.connect(d.accept)
    ok.setDefault(True)
    no = QPushButton("Отмена")
    no.clicked.connect(d.reject)
    b.addWidget(ok)
    b.addWidget(no)
    v.addLayout(b)
    d.setFixedWidth(430)
    return d.exec() == QDialog.DialogCode.Accepted


def main():
    start_in_tray = "--tray" in sys.argv
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setQuitOnLastWindowClosed(False)  # окно может быть спрятано в трей
    app.setStyle("Fusion")
    pal = QPalette()
    for role, col in [(QPalette.ColorRole.Window, "#1e2026"), (QPalette.ColorRole.WindowText, "#e6e8ee"),
                      (QPalette.ColorRole.Base, "#14151a"), (QPalette.ColorRole.AlternateBase, "#1e2026"),
                      (QPalette.ColorRole.Text, "#e6e8ee"), (QPalette.ColorRole.Button, "#2a2d36"),
                      (QPalette.ColorRole.ButtonText, "#e6e8ee"), (QPalette.ColorRole.Highlight, "#3d6df2"),
                      (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.ToolTipBase, "#26282e"),
                      (QPalette.ColorRole.ToolTipText, "#e6e8ee")]:
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    app.setStyleSheet(QSS)
    ico = Path(getattr(sys, "_MEIPASS", APP_DIR)) / "icon.ico"
    if ico.exists():
        app.setWindowIcon(QIcon(str(ico)))
    def excepthook(etype, value, tb):
        import traceback as _tb
        details = "".join(_tb.format_exception(etype, value, tb))
        write_log_file(details)
        try:
            show_error(QApplication.activeWindow(), f"Критическая ошибка: {value}", details)
        except Exception:
            pass
    sys.excepthook = excepthook

    # уже запущена другая копия? (проверяем до запроса прав администратора)
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(500):
        if not start_in_tray and already_running_dialog():
            sock.write(b"show")
            sock.flush()
            sock.waitForBytesWritten(1000)
        sock.disconnectFromServer()
        sys.exit(0)

    ensure_admin()

    win = MainWindow()
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.WorldAccessOption)  # чтобы достучалась и копия без прав админа
    QLocalServer.removeServer(INSTANCE_KEY)
    server.listen(INSTANCE_KEY)

    def on_conn():
        c = server.nextPendingConnection()
        if c is None:
            return
        c.readyRead.connect(lambda c=c: (win.show_window() if b"show" in bytes(c.readAll()) else None))
    server.newConnection.connect(on_conn)

    hidden = (start_in_tray or win.cfg.get("start_minimized", False)) and win.tray is not None
    if "--show-after-update" in sys.argv:
        hidden = False
    if hidden:
        write_log_file("Запуск в трее")
    else:
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
