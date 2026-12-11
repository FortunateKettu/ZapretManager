"""
Логика работы с zapret-discord-youtube (Flowseal): стратегии, служба Windows,
настройки (Game Filter / IPSet), загрузка и обновление с GitHub.
GUI здесь нет — только функции, чтобы их можно было вызывать из потоков.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

IS_WIN = sys.platform == "win32"

REPO = "Flowseal/zapret-discord-youtube"
API_RELEASES = f"https://api.github.com/repos/{REPO}/releases?per_page=20"
VERSION_URL = f"https://raw.githubusercontent.com/{REPO}/main/.service/version.txt"
IPSET_URL = f"https://raw.githubusercontent.com/{REPO}/refs/heads/main/.service/ipset-service.txt"
ZIP_URL_TMPL = f"https://github.com/{REPO}/releases/download/{{v}}/zapret-discord-youtube-{{v}}.zip"
HOSTS_URL = f"https://raw.githubusercontent.com/{REPO}/refs/heads/main/.service/hosts"
HOSTS_BEGIN = "# >>> zapret-discord-youtube (Zapret Manager) >>>"
HOSTS_END = "# <<< zapret-discord-youtube (Zapret Manager) <<<"

SERVICE_NAME = "zapret"
ENGINE_NAME = re.compile(r"winws\d*\.exe", re.I)
STRATEGY_START = re.compile(r'^\s*@?start\s+(?:"[^"]*"\s+)?(?:/\w+\s+)*"([^"]+)"\s*(.*)$', re.I)
REG_KEY = r"SYSTEM\CurrentControlSet\Services\zapret"
REG_VALUE = "zapret-discord-youtube"
IPSET_NONE_MARK = "203.0.113.113/32"
USER_LISTS = ["ipset-exclude-user.txt", "list-general-user.txt", "list-exclude-user.txt"]

CREATE_NO_WINDOW = 0x08000000
UA = {"User-Agent": "ZapretManager/1.0", "Cache-Control": "no-cache"}


# ---------------------------------------------------------------- utils
def natural_key(s: str):
    # как в service.bat: числа дополняются нулями до 8 знаков
    return re.sub(r"\d+", lambda m: m.group(0).zfill(8), s.lower())


def version_tuple(v: str | None):
    match = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?([a-z]?)(?:-(alpha|beta|rc)[.-]?(\d+))?", v or "", re.I)
    if not match:
        return ()
    major, minor, patch, revision, stage, number = match.groups()
    rank = {"alpha": 0, "beta": 1, "rc": 2, "": 3}
    return int(major), int(minor), int(patch or 0), rank[(stage or "").lower()], int(number or 0), revision.lower()


def run_hidden(cmd, **kw):
    if IS_WIN:
        kw.setdefault("creationflags", CREATE_NO_WINDOW)
    return subprocess.run(cmd, capture_output=True, **kw)


_SSL_CTX = None


def _temp_path(prefix: str, suffix: str = "") -> Path:
    """Имя временного файла. mkstemp оставляет файл ОТКРЫТЫМ, а на Windows открытый файл
    заблокирован для других программ (schtasks, curl) и не удаляется — поэтому сразу закрываем."""
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix)
    os.close(fd)
    return Path(name)


def _ssl_context():
    """Сертификаты Windows + встроенный набор certifi.
    На свежей Windows хранилище корневых сертификатов заполняется не сразу,
    из-за чего проверка HTTPS падала с CERTIFICATE_VERIFY_FAILED."""
    global _SSL_CTX
    if _SSL_CTX is None:
        import ssl
        ctx = ssl.create_default_context()
        try:
            import certifi
            ctx.load_verify_locations(cafile=certifi.where())
        except Exception:
            pass
        _SSL_CTX = ctx
    return _SSL_CTX


def _is_ssl_error(e: Exception) -> bool:
    t = f"{type(e).__name__} {e}".upper()
    return "SSL" in t or "CERTIFICATE" in t


def _curl_download(url: str, dest: Path, timeout: int) -> None:
    """Запасной путь: встроенный в Windows curl.exe (проверяет сертификаты средствами самой Windows)."""
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    if not curl.exists():
        raise RuntimeError("curl.exe не найден")
    r = run_hidden([str(curl), "-L", "-f", "-sS", "--ssl-revoke-best-effort", "--max-time", str(timeout),
                    "-A", UA["User-Agent"], "-o", str(dest), url])
    if r.returncode != 0:
        raise RuntimeError(f"curl: {(r.stderr or b'').decode('cp866', 'replace').strip()}")


def http_get(url: str, timeout=20) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
            return r.read()
    except Exception as e:
        if not (IS_WIN and _is_ssl_error(e)):
            raise
        tmp = _temp_path("zm_")
        try:
            _curl_download(url, tmp, timeout)
            return tmp.read_bytes()
        finally:
            tmp.unlink(missing_ok=True)


def download(url: str, dest: Path, progress=None, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(64 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except Exception as e:
        if not (IS_WIN and _is_ssl_error(e)):
            raise
        _curl_download(url, dest, max(timeout, 120))
        if progress:
            n = dest.stat().st_size
            progress(n, n)


# ---------------------------------------------------------------- GitHub
def fetch_releases() -> list[dict]:
    """[{version, name, date, url}] — от новых к старым."""
    out = []
    try:
        data = json.loads(http_get(API_RELEASES))
        for rel in data:
            if rel.get("draft"):
                continue
            zips = [a for a in rel.get("assets", []) if a["name"].lower().endswith(".zip")]
            if not zips:
                continue
            tag = rel["tag_name"]
            asset = next((a for a in zips if a["name"].lower() ==
                          f"zapret-discord-youtube-{tag}.zip".lower()), zips[0])
            out.append({
                "version": tag,
                "name": rel.get("name") or rel["tag_name"],
                "date": (rel.get("published_at") or "")[:10],
                "url": asset["browser_download_url"],
                "prerelease": rel.get("prerelease", False),
            })
    except Exception:
        # API недоступен (лимит запросов и т.п.) — берём версию из version.txt
        out = []
    if not out:
        v = http_get(VERSION_URL).decode().strip()
        if not re.fullmatch(r"[\w.\-]+", v or ""):
            raise RuntimeError("Не удалось узнать последнюю версию zapret на GitHub")
        out.append({"version": v, "name": v, "date": "", "url": ZIP_URL_TMPL.format(v=v), "prerelease": False})
    return out


# ---------------------------------------------------------------- Windows service (ctypes)
SERVICE_STATES = {1: "STOPPED", 2: "START_PENDING", 3: "STOP_PENDING", 4: "RUNNING",
                  5: "CONTINUE_PENDING", 6: "PAUSE_PENDING", 7: "PAUSED"}

if IS_WIN:
    from ctypes import wintypes
    import winreg

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    class SERVICE_STATUS(ctypes.Structure):
        _fields_ = [(n, wintypes.DWORD) for n in (
            "dwServiceType", "dwCurrentState", "dwControlsAccepted", "dwWin32ExitCode",
            "dwServiceSpecificExitCode", "dwCheckPoint", "dwWaitHint")]

    class SERVICE_DESCRIPTIONW(ctypes.Structure):
        _fields_ = [("lpDescription", wintypes.LPWSTR)]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    H = wintypes.HANDLE
    advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    advapi32.OpenSCManagerW.restype = H
    advapi32.OpenServiceW.argtypes = [H, wintypes.LPCWSTR, wintypes.DWORD]
    advapi32.OpenServiceW.restype = H
    advapi32.CreateServiceW.argtypes = [H, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPDWORD,
                                        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR]
    advapi32.CreateServiceW.restype = H
    advapi32.StartServiceW.argtypes = [H, wintypes.DWORD, ctypes.c_void_p]
    advapi32.StartServiceW.restype = wintypes.BOOL
    advapi32.ControlService.argtypes = [H, wintypes.DWORD, ctypes.POINTER(SERVICE_STATUS)]
    advapi32.ControlService.restype = wintypes.BOOL
    advapi32.QueryServiceStatus.argtypes = [H, ctypes.POINTER(SERVICE_STATUS)]
    advapi32.QueryServiceStatus.restype = wintypes.BOOL
    advapi32.DeleteService.argtypes = [H]
    advapi32.DeleteService.restype = wintypes.BOOL
    advapi32.CloseServiceHandle.argtypes = [H]
    advapi32.CloseServiceHandle.restype = wintypes.BOOL
    advapi32.ChangeServiceConfig2W.argtypes = [H, wintypes.DWORD, ctypes.c_void_p]
    advapi32.ChangeServiceConfig2W.restype = wintypes.BOOL
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = H
    kernel32.Process32FirstW.argtypes = [H, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [H, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [H]

SC_MANAGER_CONNECT = 0x0001
SC_MANAGER_ALL_ACCESS = 0xF003F
SERVICE_QUERY_STATUS = 0x0004
SERVICE_ALL_ACCESS = 0xF01FF
ERROR_SERVICE_DOES_NOT_EXIST = 1060
ERROR_SERVICE_NOT_ACTIVE = 1062
ERROR_SERVICE_ALREADY_RUNNING = 1056
ERROR_SERVICE_MARKED_FOR_DELETE = 1072


class WinError(Exception):
    pass


def _err(msg):
    code = ctypes.get_last_error()
    return WinError(f"{msg}: [{code}] {ctypes.FormatError(code).strip()}")


def is_admin() -> bool:
    if not IS_WIN:
        return True
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def service_state(name: str) -> str | None:
    """RUNNING / STOPPED / ... или None если службы нет."""
    if not IS_WIN:
        return None
    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        return None
    try:
        h = advapi32.OpenServiceW(scm, name, SERVICE_QUERY_STATUS)
        if not h:
            return None
        try:
            st = SERVICE_STATUS()
            if not advapi32.QueryServiceStatus(h, ctypes.byref(st)):
                return None
            return SERVICE_STATES.get(st.dwCurrentState, str(st.dwCurrentState))
        finally:
            advapi32.CloseServiceHandle(h)
    finally:
        advapi32.CloseServiceHandle(scm)


def stop_and_delete_service(name: str, log=print, timeout=15) -> bool:
    """Останавливает и удаляет службу. True если служба была."""
    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_ALL_ACCESS)
    if not scm:
        raise _err("OpenSCManager")
    try:
        h = advapi32.OpenServiceW(scm, name, SERVICE_ALL_ACCESS)
        if not h:
            if ctypes.get_last_error() == ERROR_SERVICE_DOES_NOT_EXIST:
                return False
            raise _err(f"OpenService {name}")
        try:
            st = SERVICE_STATUS()
            if advapi32.ControlService(h, 1, ctypes.byref(st)):  # SERVICE_CONTROL_STOP
                log(f"Остановка службы {name}...")
                t0 = time.time()
                while time.time() - t0 < timeout:
                    advapi32.QueryServiceStatus(h, ctypes.byref(st))
                    if st.dwCurrentState == 1:
                        break
                    time.sleep(0.3)
            elif ctypes.get_last_error() not in (ERROR_SERVICE_NOT_ACTIVE,):
                log(f"  не удалось остановить {name}: {ctypes.FormatError(ctypes.get_last_error()).strip()}")
            if advapi32.DeleteService(h):
                log(f"Служба {name} удалена")
            elif ctypes.get_last_error() != ERROR_SERVICE_MARKED_FOR_DELETE:
                raise _err(f"DeleteService {name}")
            return True
        finally:
            advapi32.CloseServiceHandle(h)
    finally:
        advapi32.CloseServiceHandle(scm)


def _open_service(name: str, access=SERVICE_ALL_ACCESS):
    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_ALL_ACCESS)
    if not scm:
        raise _err("OpenSCManager")
    h = advapi32.OpenServiceW(scm, name, access)
    if not h:
        e = _err(f"OpenService {name}")
        advapi32.CloseServiceHandle(scm)
        raise e
    return scm, h


def _query(h) -> SERVICE_STATUS:
    st = SERVICE_STATUS()
    advapi32.QueryServiceStatus(h, ctypes.byref(st))
    return st


def process_running(exe: str) -> bool:
    if not IS_WIN:
        return False
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return False
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            if pe.szExeFile.lower() == exe.lower():
                return True
            ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
        return False
    finally:
        kernel32.CloseHandle(snap)


def service_engine() -> str | None:
    image = get_service_image_path() or ""
    match = re.match(r'^"([^"]+)"|^(\S+)', image)
    if match:
        name = Path(match.group(1) or match.group(2)).name
        if ENGINE_NAME.fullmatch(name):
            return name
    return None


def engine_running() -> bool:
    return any(process_running(name) for name in engine_names())


def engine_names() -> set[str]:
    return {"winws.exe", "winws2.exe", service_engine() or "winws.exe"}


def wait_winws_gone(log=print, timeout=6.0, kill=True) -> bool:
    deadline = time.monotonic() + timeout
    names = engine_names()
    while running := [name for name in names if process_running(name)]:
        if kill:
            for name in running:
                run_hidden(["taskkill", "/IM", name, "/F"])
                log(f"Завершение процесса {name}")
            kill = False
        if time.monotonic() >= deadline:
            log("⚠ Ядро zapret не завершилось")
            return False
        time.sleep(0.25)
    return True


def kill_winws(log=print):
    wait_winws_gone(log, kill=True)


class hold_windivert:
    """Держит открытым «пустой» хэндл WinDivert, пока перезапускается служба zapret.

    Драйвер WinDivert выгружается сам, как только закрыт последний хэндл (т.е. когда winws.exe
    остановлен). Если в этот момент есть долгоживущие соединения (запущенная игра — Fortnite и т.п.),
    выгрузка «зависает»: старые WFP-callout'ы ещё заняты, и новый winws не может зарегистрировать
    свои — служба падает с кодом 0x8032000A (FWP_E_IN_USE), помогает только перезагрузка.
    Пока мы держим свой хэндл, драйвер не выгружается вовсе, и новый winws просто подключается к нему.
    Фильтр "false" + SNIFF: никакой трафик не перехватывается. Любая ошибка — не критична."""

    def __init__(self, z: "Zapret | None", log=print):
        self.z, self.log = z, log
        self.dll = None
        self.h = None

    def __enter__(self):
        if not IS_WIN or self.z is None or ctypes.sizeof(ctypes.c_void_p) != 8:
            return self
        dll_path = self.z.bin / "WinDivert.dll"
        if not dll_path.exists():
            return self
        try:
            self.dll = ctypes.WinDLL(str(dll_path), use_last_error=True)
            self.dll.WinDivertOpen.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int16, ctypes.c_uint64]
            self.dll.WinDivertOpen.restype = ctypes.c_void_p
            self.dll.WinDivertClose.argtypes = [ctypes.c_void_p]
            self.dll.WinDivertClose.restype = ctypes.c_int
            h = self.dll.WinDivertOpen(b"false", 0, 0, 0x1)  # LAYER_NETWORK, prio 0, FLAG_SNIFF
            if h in (None, ctypes.c_void_p(-1).value):
                code = ctypes.get_last_error()
                self.log(f"  (не удалось удержать драйвер WinDivert на время перезапуска: код {code})")
            else:
                self.h = h
        except Exception as e:  # noqa: BLE001
            self.log(f"  (удержание драйвера WinDivert недоступно: {e})")
        return self

    def __exit__(self, *exc):
        try:
            if self.h is not None:
                self.dll.WinDivertClose(self.h)
        except Exception:  # noqa: BLE001
            pass
        self.h = None
        try:
            if self.dll is not None:  # отпускаем DLL, чтобы обновление могло заменить файлы bin
                kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
                kernel32.FreeLibrary(self.dll._handle)
        except Exception:  # noqa: BLE001
            pass
        self.dll = None
        return False


def get_registered_strategy() -> str | None:
    if not IS_WIN:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REG_KEY) as k:
            return winreg.QueryValueEx(k, REG_VALUE)[0]
    except OSError:
        return None


def get_service_image_path() -> str | None:
    if not IS_WIN:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REG_KEY) as k:
            return winreg.QueryValueEx(k, "ImagePath")[0]
    except OSError:
        return None


def set_registered_strategy(name: str):
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REG_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, REG_VALUE, 0, winreg.REG_SZ, name)


def remove_all_services(log=print):
    """То же, что пункт «Remove Services» в service.bat."""
    stop_and_delete_service(SERVICE_NAME, log)
    kill_winws(log)
    for drv in ("WinDivert", "WinDivert14"):
        try:
            stop_and_delete_service(drv, log)
        except WinError as e:
            log(f"  {e}")


def enable_tcp_timestamps():
    r = run_hidden(["netsh", "interface", "tcp", "show", "global"], text=True, errors="replace")
    if "timestamps" in r.stdout.lower() and re.search(r"timestamps.*enabled", r.stdout, re.I):
        return
    run_hidden(["netsh", "interface", "tcp", "set", "global", "timestamps=enabled"])


# ---------------------------------------------------------------- zapret folder
class Zapret:
    def __init__(self, root: Path | str):
        self.root = Path(root)

    @property
    def bin(self):
        return self.root / "bin"

    @property
    def lists(self):
        return self.root / "lists"

    @property
    def utils(self):
        return self.root / "utils"

    def is_installed(self) -> bool:
        return self.bin.is_dir() and any(
            p.is_file() and ENGINE_NAME.fullmatch(p.name) for p in self.bin.iterdir()
        )

    def ensure_user_lists(self, log=None) -> list[str]:
        """То же, что «:load_user_lists» в service.bat: в архиве релиза этих файлов НЕТ,
        их создаёт service.bat/любой general*.bat. Без них winws сразу завершается (код 1067)."""
        defaults = {
            "ipset-exclude-user.txt": "203.0.113.113/32\r\n",
            "list-general-user.txt": "# Never leave this file empty\r\ndomain.example.abc\r\n",
            "list-exclude-user.txt": "domain.example.abc\r\n",
        }
        created = []
        if not self.lists.exists():
            return created
        for name, text in defaults.items():
            p = self.lists / name
            if not p.exists():
                p.write_text(text, encoding="utf-8", newline="")
                created.append(name)
        if created and log:
            log(f"Созданы пользовательские списки: {', '.join(created)}")
        return created

    def missing_files(self, command: str) -> list[str]:
        """Файлы, на которые ссылается стратегия, но которых нет на диске."""
        out = []
        for path in re.findall(r'"([^"]+)"', command):
            p = Path(path.lstrip("@"))
            if not p.is_absolute():
                p = self.bin / p
            if (p.is_absolute() and p.suffix and
                    (re.search(r'[/\\]', path) or p.suffix.lower() == ".exe")) and not p.exists():
                out.append(str(p))
        return out

    def dry_run(self, command: str, timeout=20) -> tuple[bool, str]:
        """winws --dry-run: проверка параметров без запуска обхода. (ok, вывод winws)"""
        if not IS_WIN:
            return True, ""
        try:
            probe = command + " --dry-run"
            r = run_hidden(probe, cwd=str(self.bin), timeout=timeout)
            conflict = b"A copy of winws2 is already running with the same filter"
            if r.returncode and conflict in (r.stdout + r.stderr).splitlines():
                # Повторяем только проверку. Команда рабочей службы сохраняет защиту от дублей.
                r = run_hidden(probe + " --wf-dup-check=0", cwd=str(self.bin), timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, "Проверка параметров не ответила вовремя"
        out = (r.stdout + r.stderr).decode("utf-8", errors="replace").strip()
        if (r.returncode != 0 and command.split('"', 2)[1].lower().endswith("winws.exe")
                and "dry-run" in out and ("unrecognized" in out or "unknown" in out)):
            return True, ""  # старая версия winws без --dry-run
        return r.returncode == 0, out

    def version(self) -> str | None:
        f = self.root / "service.bat"
        if not f.exists():
            return None
        m = re.search(r'LOCAL_VERSION=([^"\r\n]+)', f.read_text("utf-8", errors="replace"))
        return m.group(1).strip() if m else None

    def strategies(self) -> list[str]:
        if not self.root.exists():
            return []
        names = []
        for script in self.root.glob("*.bat"):
            if script.name.lower().startswith("service"):
                continue
            with script.open(encoding="utf-8-sig", errors="replace") as stream:
                if any((start := STRATEGY_START.match(line)) and ENGINE_NAME.search(start[1])
                       for line in stream):
                    names.append(script.stem)
        return sorted(names, key=natural_key)

    # ---- game filter (utils/game_filter.enabled), логика как в service.bat
    def game_filter(self) -> dict:
        res = {"mode": "disabled", "tcp": "1024-65535", "udp": "1024-65535"}
        f = self.utils / "game_filter.enabled"
        if not f.exists():
            return res
        tcp_c = udp_c = None
        for line in f.read_text("utf-8", errors="replace").splitlines():
            k, _, v = line.strip().partition("=")
            k = k.strip().lower()
            v = v.strip()
            if k == "mode" and v:
                res["mode"] = v.lower()
            elif k == "all":
                res["mode"] = "all"
            elif k in ("tcp", "udp"):
                if not v:
                    res["mode"] = k
                elif k == "tcp":
                    tcp_c = v
                else:
                    udp_c = v
        if tcp_c and valid_ports(tcp_c):
            res["tcp"] = tcp_c.replace(" ", "")
        if udp_c and valid_ports(udp_c):
            res["udp"] = udp_c.replace(" ", "")
        if res["mode"] not in ("all", "tcp", "udp"):
            res["mode"] = "disabled"
        return res

    def save_game_filter(self, mode: str, tcp: str, udp: str):
        self.utils.mkdir(parents=True, exist_ok=True)
        (self.utils / "game_filter.enabled").write_text(
            f"mode={mode}\r\ntcp={tcp}\r\nudp={udp}\r\n", encoding="utf-8")

    def game_filter_vars(self) -> dict:
        gf = self.game_filter()
        v = {"GameFilter": "12", "GameFilterTCP": "12", "GameFilterUDP": "12"}
        if gf["mode"] == "all":
            v = {"GameFilter": gf["tcp"], "GameFilterTCP": gf["tcp"], "GameFilterUDP": gf["udp"]}
        elif gf["mode"] == "tcp":
            v = {"GameFilter": gf["tcp"], "GameFilterTCP": gf["tcp"], "GameFilterUDP": "12"}
        elif gf["mode"] == "udp":
            v = {"GameFilter": gf["udp"], "GameFilterTCP": "12", "GameFilterUDP": gf["udp"]}
        return v

    # ---- check updates flag
    def check_updates_enabled(self) -> bool:
        return (self.utils / "check_updates.enabled").exists()

    def set_check_updates(self, on: bool):
        f = self.utils / "check_updates.enabled"
        if on:
            self.utils.mkdir(parents=True, exist_ok=True)
            f.write_text("ENABLED \r\n")
        elif f.exists():
            f.unlink()

    # ---- ipset
    @property
    def ipset_file(self):
        return self.lists / "ipset-all.txt"

    @property
    def ipset_backup(self):
        return self.lists / "ipset-all.txt.backup"

    def ipset_mode(self) -> str:
        f = self.ipset_file
        if not f.exists():
            return "any"
        if f.stat().st_size > 64 * 1024:  # полноценный список — не читаем 500 КБ каждые 2 секунды
            return "loaded"
        text = f.read_text("utf-8", errors="replace")
        if not text.strip():
            return "any"
        return "none" if IPSET_NONE_MARK in text else "loaded"

    def set_ipset_mode(self, target: str):
        cur = self.ipset_mode()
        if cur == target:
            return
        if target == "loaded":
            if not self.ipset_backup.exists():
                raise RuntimeError("Нет резервной копии списка. Сначала обновите IPSet список.")
            os.replace(self.ipset_backup, self.ipset_file)
            return
        if cur == "loaded":
            os.replace(self.ipset_file, self.ipset_backup)
        self.ipset_file.write_text(IPSET_NONE_MARK + "\r\n" if target == "none" else "", encoding="utf-8")

    def update_ipset_list(self, log=print):
        data = http_get(IPSET_URL, timeout=30)
        if not data.strip():
            raise RuntimeError("Получен пустой список")
        # если IPSet выключен (none/any) — кладём свежий список в .backup, режим не трогаем
        target = self.ipset_file if self.ipset_mode() == "loaded" else self.ipset_backup
        target.write_bytes(data)
        log(f"IPSet список обновлён: {target.name} ({len(data.splitlines())} строк)")

    def _strategy_source(self, strategy: str) -> tuple[Path, str]:
        if not strategy or Path(strategy).name != strategy:
            raise RuntimeError("Некорректное имя стратегии")
        root = str(self.root.resolve()) + os.sep
        variables = {k.lower(): v for k, v in self.game_filter_vars().items()}
        variables["~dp0"] = root
        var_pattern = r'%~dp0|%[A-Za-z_][A-Za-z_0-9]*%'

        def expand(text: str) -> str:
            return re.sub(var_pattern, lambda m: variables.get(
                m[0].strip("%").lower(), m[0]), text, flags=re.I)

        lines = (self.root / f"{strategy}.bat").read_text("utf-8-sig", errors="replace").splitlines()
        for i, line in enumerate(lines):
            assignment = re.fullmatch(r'\s*@?set\s+"(\w+)=(%~dp0[^"%]*)"\s*', line, re.I)
            if assignment:
                variables[assignment[1].lower()] = expand(assignment[2])
            start = STRATEGY_START.match(line)
            if not start or not ENGINE_NAME.search(start[1]):
                continue
            executable = Path(expand(start[1]))
            if not executable.is_absolute():
                executable = self.bin / executable
            executable = executable.resolve()
            if (not ENGINE_NAME.fullmatch(executable.name) or
                    not executable.is_relative_to(self.root.resolve()) or not executable.is_file()):
                raise RuntimeError(f"В стратегии «{strategy}» не найдено ядро: {executable}")
            fragments = [start[2].strip()]
            for following in lines[i + 1:]:
                if not fragments[-1].endswith("^"):
                    break
                if following.strip():
                    fragments.append(following.strip())
            if fragments[-1].endswith("^"):
                raise RuntimeError(f"В стратегии «{strategy}» не закончена команда запуска")
            args = " ".join(part.removesuffix("^").strip() for part in fragments)
            if re.search(r'%YoutubeWS(?:Options|Profile)%', args, re.I):
                variables.update(self._youtube_ws_vars())
            args = expand(args).strip()
            unresolved = re.findall(var_pattern, args, re.I)
            if unresolved:
                raise RuntimeError("Не удалось подставить переменные стратегии: " + ", ".join(sorted(set(unresolved))))
            if not args.startswith("--"):
                raise RuntimeError(f"В стратегии «{strategy}» отсутствуют параметры запуска")
            return executable, args
        raise RuntimeError(f"В стратегии «{strategy}» не найдена команда запуска ядра zapret")

    def _youtube_ws_vars(self) -> dict[str, str]:
        # Официальная подкоманда вычисляет параметры по настройкам текущего релиза.
        service = self.root / "service.bat"
        if not service.is_file() or '=="load_youtube_ws"' not in service.read_text(
                "utf-8-sig", errors="replace").lower():
            raise RuntimeError("В service.bat отсутствует поддержка параметров YouTube WS")
        env = os.environ.copy()
        env.pop("YoutubeWSOptions", None)
        env.pop("YoutubeWSProfile", None)
        command = "chcp 65001 >nul & call .\\service.bat load_youtube_ws && set YoutubeWS"
        result = run_hidden([_sys32("cmd.exe"), "/d", "/v:off", "/c", command],
                            cwd=str(self.root), env=env, timeout=8)
        values = {}
        for line in result.stdout.decode("utf-8", errors="replace").splitlines():
            key, _, value = line.partition("=")
            values[key.lower()] = value
        if result.returncode or not values.get("youtubewsmode"):
            raise RuntimeError("Не удалось прочитать настройки YouTube WS из service.bat")
        return {key: values.get(key, "") for key in ("youtubewsoptions", "youtubewsprofile")}

    @staticmethod
    def _for_tokens(line: str) -> list[str]:
        """Как cmd разбивает набор в «for %%i in (...)»: разделители пробел/таб/,/;/=, кавычки группируют."""
        toks, cur, inq = [], "", False
        for ch in line:
            if ch == '"':
                inq = not inq
                cur += ch
            elif not inq and ch in " \t,;=":
                if cur:
                    toks.append(cur)
                cur = ""
            else:
                cur += ch
        if cur:
            toks.append(cur)
        return toks

    def _legacy_servicebat_args(self, command: str) -> str:
        """Аргументы ровно в том виде, в каком их собирает service.bat (кавычки как \\")."""
        dp0 = str(self.root.resolve()) + "\\"
        args = ""
        mergeargs = 0
        for arg in self._for_tokens(command):
            if arg in ("^", "^^"):
                continue
            if arg.startswith("--") and mergeargs != 0:
                mergeargs = 0
            if arg.startswith('"'):
                arg = arg[1:-1]
                if ":" in arg:
                    arg = f'\\"{arg}\\"'
                elif arg.startswith("@"):
                    arg = f'\\"@{dp0}{arg[1:]}\\"'
                else:
                    arg = f'\\"{dp0}{arg}\\"'
            if mergeargs == 1:
                args += "," + arg
            elif mergeargs == 3:
                args += "=" + arg
                mergeargs = 1
            else:
                args += " " + arg
            if arg.startswith("--"):
                mergeargs = 2
            elif mergeargs >= 1:
                if mergeargs == 2:
                    mergeargs = 1
                if arg.lower() in ("sni", "host", "altorder"):
                    mergeargs = 3
        return args.strip()

    def service_bin_path(self, strategy: str) -> str:
        """Команда для ImagePath службы и отдельного тестового запуска."""
        executable, args = self._strategy_source(strategy)
        if executable.name.lower() == "winws.exe":
            args = self._legacy_servicebat_args(args).replace('\\"', '"')
        else:
            args = "--chdir " + args
        return f'"{executable}" {args}'



def valid_ports(s: str) -> bool:
    s = s.replace(" ", "")
    if not s:
        return False
    for item in s.split(","):
        m = re.fullmatch(r"([1-9]\d{0,4})(?:-([1-9]\d{0,4}))?", item)
        if not m:
            return False
        a = int(m.group(1))
        b = int(m.group(2) or a)
        if a > 65535 or b > 65535 or a > b:
            return False
    return True


# ---------------------------------------------------------------- hosts
def hosts_path() -> Path:
    """Путь к hosts из реестра (DataBasePath), как его ищет сама Windows."""
    if IS_WIN:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters") as k:
                db = winreg.QueryValueEx(k, "DataBasePath")[0]
            if db:
                return Path(os.path.expandvars(db)) / "hosts"
        except OSError:
            pass
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"


def _norm(line: str) -> str:
    return " ".join(line.split()).lower()


def _hosts_entries(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]


def _read_hosts() -> str:
    p = hosts_path()
    if not p.exists():
        return ""
    return p.read_bytes().decode("utf-8", errors="replace")


def _strip_block(text: str, remote: list[str] | None = None) -> list[str]:
    """Убирает наш блок и (если передан remote) ручные копии тех же строк."""
    out, inside = [], False
    rset = {_norm(x) for x in (remote or [])}
    for line in text.splitlines():
        s = line.strip()
        if s == HOSTS_BEGIN:
            inside = True
            continue
        if s == HOSTS_END:
            inside = False
            continue
        if inside or (rset and _norm(line) in rset):
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


def hosts_status() -> str:
    """'installed' — наш блок есть, 'manual' — строки есть без нашего блока, 'absent' — нет."""
    text = _read_hosts()
    if HOSTS_BEGIN in text:
        return "installed"
    if re.search(r"^\s*[0-9a-f:.]+\s+(discord|.*googlevideo|.*github)", text, re.I | re.M):
        return "manual"
    return "absent"


def _write_hosts(lines: list[str], log=print, expect_block: bool = True):
    p = hosts_path()
    bak = p.with_name("hosts.zapret_backup")
    if p.exists() and not bak.exists():
        shutil.copy(p, bak)
        log(f"Резервная копия hosts: {bak}")
    try:
        if p.exists():
            os.chmod(p, 0o666)  # снимаем «только чтение», если стоит
        data = ("\r\n".join(lines) + "\r\n").encode("utf-8")
        with open(p, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except PermissionError:
        raise RuntimeError("Нет доступа к hosts. Возможно, запись блокирует антивирус "
                           "(Защитник Windows: «HostsFileHijack») — разрешите изменение и повторите.")
    # проверяем, что записалось именно то, что нужно
    if (HOSTS_BEGIN in _read_hosts()) != expect_block:
        raise RuntimeError(f"Файл {p} не изменился после записи. Возможно, его блокирует антивирус.")
    run_hidden(["ipconfig", "/flushdns"])


def update_hosts(log=print) -> bool:
    """Скачивает hosts из репозитория и вписывает его отдельным блоком. True если были изменения."""
    remote_text = http_get(f"{HOSTS_URL}?t={int(time.time())}", timeout=30).decode("utf-8", errors="replace")
    remote = _hosts_entries(remote_text)
    if not remote:
        raise RuntimeError("Получен пустой hosts из репозитория")
    current = _read_hosts()
    m = re.search(re.escape(HOSTS_BEGIN) + r"(.*?)" + re.escape(HOSTS_END), current, re.S)
    if m and [_norm(x) for x in _hosts_entries(m.group(1))] == [_norm(x) for x in remote]:
        log(f"hosts уже актуален ({len(remote)} записей)")
        return False
    lines = _strip_block(current, remote)
    lines += ["", HOSTS_BEGIN, *remote, HOSTS_END]
    _write_hosts(lines, log)
    log(f"hosts записан: {hosts_path()} ({len(remote)} записей), DNS-кэш очищен")
    # Защитник Windows может откатить изменения hosts через пару секунд после записи
    time.sleep(3)
    if HOSTS_BEGIN not in _read_hosts():
        raise RuntimeError("Записи появились в hosts, но через несколько секунд были удалены. Скорее всего, "
                           "это сделал Защитник Windows (угроза «SettingsModifier:Win32/HostsFileHijack»). "
                           "Разрешите её в «Журнале защиты» или добавьте файл hosts в исключения, затем повторите.")
    log("Через 3 секунды записи на месте ✔")
    return True


def hosts_resolve_check(log=print) -> tuple[int, int, list[str]]:
    """Проверяем, что Windows реально отдаёт адреса из hosts. (совпало, проверено, расхождения)"""
    import socket
    expected: dict[str, set[str]] = {}
    text = _read_hosts()
    m = re.search(re.escape(HOSTS_BEGIN) + r"(.*?)" + re.escape(HOSTS_END), text, re.S)
    if not m:
        return 0, 0, []
    for line in _hosts_entries(m.group(1)):
        parts = line.split()
        if len(parts) >= 2 and ":" not in parts[0]:
            expected.setdefault(parts[1].lower(), set()).add(parts[0])
    good, checked, bad = 0, 0, []
    for host in [h for h in ("discord.com", "github.com", "updates.discord.com") if h in expected] or list(expected)[:3]:
        checked += 1
        try:
            got = {ai[4][0] for ai in socket.getaddrinfo(host, 443, socket.AF_INET)}
        except OSError as e:
            bad.append(f"{host}: не удалось получить адрес ({e})")
            continue
        if got & expected[host]:
            good += 1
            log(f"  {host} → {', '.join(sorted(got))} ✔ (из hosts)")
        else:
            bad.append(f"{host}: Windows отдаёт {', '.join(sorted(got))}, а в hosts {', '.join(sorted(expected[host]))}")
            log(f"  {host} → {', '.join(sorted(got))} ✖ (не из hosts)")
    return good, checked, bad


def remove_hosts_block(log=print):
    current = _read_hosts()
    if HOSTS_BEGIN not in current:
        log("В hosts нет записей Zapret Manager")
        return
    _write_hosts(_strip_block(current), log, expect_block=False)
    log("Записи zapret удалены из hosts, DNS-кэш очищен ✔")


# ---------------------------------------------------------------- автозапуск с Windows
AUTOSTART_TASK = "ZapretManager"


def _xml_escape(t: str) -> str:
    return (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def autostart_command() -> str | None:
    """Команда, которую сейчас запускает задача автозапуска (или None, если задачи нет)."""
    if not IS_WIN:
        return None
    r = run_hidden(["schtasks", "/Query", "/TN", AUTOSTART_TASK, "/XML"])
    if r.returncode != 0:
        return None
    raw = r.stdout
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        xml = raw.decode("utf-16", errors="replace")
    elif b"\x00" in raw[:200]:  # UTF-16 без метки
        xml = raw.decode("utf-16-le", errors="replace")
    else:
        xml = raw.decode("utf-8", errors="replace")
    m = re.search(r"<Command>(.*?)</Command>", xml, re.S)
    return m.group(1).strip().replace("&amp;", "&") if m else ""


def set_autostart(enabled: bool, command: str, arguments: str = "--tray", log=print):
    """Задача Планировщика: запуск при входе пользователя, с наивысшими правами (без окна UAC)."""
    if not enabled:
        r = run_hidden(["schtasks", "/Delete", "/TN", AUTOSTART_TASK, "/F"])
        if r.returncode == 0:
            log("Автозапуск выключен")
        return
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")
    workdir = str(Path(command).parent)
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Zapret Manager: запуск в трее при входе в Windows</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{_xml_escape(user)}</UserId><Delay>PT5S</Delay></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{_xml_escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <Enabled>true</Enabled>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_escape(command)}</Command>
      <Arguments>{_xml_escape(arguments)}</Arguments>
      <WorkingDirectory>{_xml_escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    tmp = _temp_path("zm_task_", ".xml")
    try:
        tmp.write_bytes(xml.encode("utf-16"))
        r = run_hidden(["schtasks", "/Create", "/TN", AUTOSTART_TASK, "/XML", str(tmp), "/F"])
        if r.returncode != 0:
            msg = (r.stdout + r.stderr).decode("cp866", errors="replace").strip()
            raise RuntimeError(f"Не удалось создать задачу автозапуска: {msg}")
        log("Автозапуск включён: программа будет стартовать в трее при входе в Windows")
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass  # мусорный временный файл не повод ломать включение автозапуска


# ---------------------------------------------------------------- service.bat
def open_service_bat(z: "Zapret"):
    """Открывает оригинальное консольное меню service.bat в отдельном окне."""
    bat = z.root / "service.bat"
    if not bat.exists():
        raise RuntimeError(f"Не найден {bat}")
    # мы уже администраторы — передаём «admin», чтобы bat не запрашивал UAC повторно
    subprocess.Popen(f'cmd.exe /c ""{bat}" admin"', cwd=str(z.root),
                     creationflags=subprocess.CREATE_NEW_CONSOLE if IS_WIN else 0)


# ---------------------------------------------------------------- high level operations
def _sys32(exe: str) -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / exe)


def _run_cmdline(cmdline: str, log=print, quiet=False) -> int:
    """Запуск командной строки как есть (без переквотирования Python), вывод — в лог."""
    r = run_hidden(cmdline)
    out = (r.stdout + r.stderr).decode("cp866", errors="replace").strip()
    if out and not quiet:
        for l in out.splitlines():
            if l.strip():
                log("    " + l.strip())
    return r.returncode


def install_service(z: Zapret, strategy: str, log=print):
    """Установка службы тем же способом, что и service.bat (sc create / sc start)."""
    z.ensure_user_lists(log)
    command = z.service_bin_path(strategy)
    binpath = command.replace('"', '\\"')
    log(f"Установка службы со стратегией «{strategy}»")
    missing = z.missing_files(command)
    if missing:
        raise WinError("Стратегия ссылается на файлы, которых нет:\n" + "\n".join(missing) +
                       "\n\nПереустановите zapret на вкладке «Загрузка и обновление».")
    ok, out = z.dry_run(command)
    if out:
        log("  проверка параметров (winws --dry-run):")
        for l in out.splitlines()[-15:]:
            log("    " + l)
    if not ok:
        raise WinError("Стратегия не прошла проверку параметров:\n" + "\n".join(out.splitlines()[-10:]))
    log(f"  binPath: {command}")
    enable_tcp_timestamps()

    with hold_windivert(z, log):
        _install_service_steps(binpath, strategy, log)
    log("Готово ✔")


def _install_service_steps(binpath: str, strategy: str, log):
    # net stop / sc delete — как в service.bat
    if service_state(SERVICE_NAME) is not None:
        log("Остановка и удаление старой службы zapret...")
        _run_cmdline(f'"{_sys32("net.exe")}" stop {SERVICE_NAME}', log, quiet=True)
        _run_cmdline(f'"{_sys32("sc.exe")}" delete {SERVICE_NAME}', log, quiet=True)
        t0 = time.time()
        while service_state(SERVICE_NAME) is not None and time.time() - t0 < 15:
            time.sleep(0.3)
    wait_winws_gone(log, kill=True)  # тестовый/ручной winws, если был

    sc = _sys32("sc.exe")
    rc = _run_cmdline(f'"{sc}" create {SERVICE_NAME} binPath= "{binpath}" DisplayName= "zapret" start= auto', log)
    if rc != 0:
        raise WinError(f"sc create завершился с кодом {rc} (подробности в логе)")
    _run_cmdline(f'"{sc}" description {SERVICE_NAME} "Zapret DPI bypass software"', log, quiet=True)
    set_registered_strategy(strategy)
    log("Служба создана, запуск...")
    _run_cmdline(f'"{sc}" start {SERVICE_NAME}', log, quiet=True)
    check_service_alive(log)


def check_service_alive(log=print, timeout=10.0):
    """Ждём, что служба в RUNNING и winws.exe жив хотя бы пару секунд. Ничего не ломает при неудаче."""
    t0 = time.time()
    ok_since = None
    st = None
    while time.time() - t0 < timeout:
        st = service_state(SERVICE_NAME)
        if st == "RUNNING" and process_running(service_engine() or "winws.exe"):
            ok_since = ok_since or time.time()
            if time.time() - ok_since >= 2:
                log("Служба zapret работает ✔")
                return
        else:
            ok_since = None
            if st in ("STOPPED", None) and time.time() - t0 > 2:
                break
        time.sleep(0.3)
    code = ""
    c = None
    try:
        scm, h = _open_service(SERVICE_NAME, SERVICE_QUERY_STATUS)
        q = _query(h)
        c = q.dwServiceSpecificExitCode if q.dwWin32ExitCode == 1066 else q.dwWin32ExitCode
        code = f", код выхода {c} (0x{c:08X})"
        advapi32.CloseServiceHandle(h)
        advapi32.CloseServiceHandle(scm)
    except Exception:
        pass
    hint = _EXIT_HINTS.get(c) if code else None
    if hint:
        raise WinError(f"Служба установлена, но не работает (состояние {st or 'нет'}{code}).\n{hint}")
    raise WinError(f"Служба установлена, но не работает (состояние {st or 'нет'}{code}). "
                   f"Попробуйте другую стратегию. Если не помогает — «Удалить службы» и проверьте конфликты "
                   f"(VPN, Adguard, Killer, другой обход с WinDivert).")


_EXIT_HINTS = {
    0x8032000A: "Драйвер WinDivert не смог перезапуститься: старая копия ещё не выгрузилась, потому что её держат "
                "открытые соединения (обычно запущенная игра, например Fortnite). Стратегия тут ни при чём. "
                "Закройте игру и подождите полминуты, затем нажмите «Установить службу» ещё раз; "
                "если не помогло — перезагрузите ПК. Чтобы не повторялось, не выключайте zapret и не "
                "нажимайте «Удалить службы», пока игра запущена.",
    1275: "Windows или античит заблокировал загрузку драйвера WinDivert (ERROR_DRIVER_BLOCKED). "
          "Закройте игру с античитом и попробуйте снова.",
    577: "Windows не приняла подпись драйвера WinDivert (код 577). Переустановите zapret.",
}


def restart_service(log=print, z: "Zapret | None" = None):
    """Перезапуск без изменения аргументов (например, после обновления списков)."""
    if service_state(SERVICE_NAME) is None:
        raise RuntimeError("Служба не установлена")
    if z is not None:
        z.ensure_user_lists(log)
    with hold_windivert(z, log):
        _run_cmdline(f'"{_sys32("net.exe")}" stop {SERVICE_NAME}', log, quiet=True)
        wait_winws_gone(log, kill=True)
        _run_cmdline(f'"{_sys32("sc.exe")}" start {SERVICE_NAME}', log, quiet=True)
        check_service_alive(log)
    log("Служба перезапущена")


def _extract_release(zip_path: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest)
    if Zapret(dest).is_installed():
        return dest
    roots = [script.parent for script in dest.rglob("service.bat")
             if Zapret(script.parent).is_installed()]
    return roots[0] if len(roots) == 1 else dest


def download_and_update(zdir: Path, release: dict | None, keep_user: bool = True,
                        log=print, progress=None, app_dir: Path | None = None) -> dict:
    """
    Полный цикл обновления:
      1) запомнить стратегию из реестра, 2) скачать и распаковать релиз,
      3) удалить службы (zapret + WinDivert), 4) заменить файлы (старые → zapret_backup),
      5) вернуть пользовательские списки/настройки, 6) установить службу с той же стратегией.
    """
    zdir = Path(zdir)
    z = Zapret(zdir)
    if release is None:
        log("Получение последней версии с GitHub...")
        rels = fetch_releases()
        release = next((r for r in rels if not r.get("prerelease")), rels[0])
    had_install = z.is_installed()
    old_ver = z.version()
    # при первой установке чужие службы (например, zapret из другой папки) не трогаем
    had_service = had_install and service_state(SERVICE_NAME) is not None
    strategy = get_registered_strategy() if had_service else None

    img = get_service_image_path()
    if had_service and img and str(zdir.resolve()).lower() not in img.lower():
        log(f"⚠ Служба сейчас указывает на другую папку: {img}")

    log(f"Текущая версия: {old_ver or 'не установлен'} → {release['version']}")
    if strategy:
        log(f"Запомнена стратегия: «{strategy}»")

    tmp = Path(tempfile.mkdtemp(prefix="zapret_upd_"))
    try:
        zip_path = tmp / "release.zip"
        log(f"Скачивание {release['url']}")
        download(release["url"], zip_path, progress)
        log(f"Скачано {zip_path.stat().st_size // 1024} КБ, распаковка...")
        new_root = _extract_release(zip_path, tmp / "x")
        candidate = Zapret(new_root)
        if not candidate.is_installed() or not candidate.strategies():
            raise RuntimeError("В архиве отсутствуют ядро или стратегии zapret. Текущая установка сохранена.")

        # --- сохраняем пользовательское
        saved: dict[str, bytes] = {}
        ipset_mode = "loaded"
        check_upd = True
        extra_bats: list[Path] = []
        if had_install and keep_user:
            for name in USER_LISTS:
                p = z.lists / name
                if p.exists():
                    saved["lists/" + name] = p.read_bytes()
            for name in ("game_filter.enabled", "youtube_ws.enabled"):
                setting = z.utils / name
                if setting.is_file():
                    saved["utils/" + name] = setting.read_bytes()
            ipset_mode = z.ipset_mode()
            check_upd = z.check_updates_enabled()
            new_bats = {p.name.lower() for p in new_root.glob("*.bat")}
            extra_bats = [p for p in zdir.glob("*.bat")
                          if p.name.lower() not in new_bats and not p.name.lower().startswith(("general", "service"))]
            for p in extra_bats:
                saved[p.name] = p.read_bytes()
            log(f"Сохранено пользовательских файлов: {len(saved)}, режим IPSet: {ipset_mode}")

        # Проверяем выбранную стратегию на новых файлах до остановки старой службы.
        for rel, data in saved.items():
            path = new_root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        candidate.ensure_user_lists()
        candidates = candidate.strategies()
        to_check = strategy if strategy in candidates else candidates[0]
        command = candidate.service_bin_path(to_check)
        if missing := candidate.missing_files(command):
            raise WinError("В новом релизе отсутствуют файлы стратегии:\n" + "\n".join(missing))
        ok, output = candidate.dry_run(command)
        if not ok:
            raise WinError("Новый релиз не прошёл проверку стратегии:\n" + output)

        # --- останавливаем всё
        if IS_WIN and had_install:
            log("Удаление службы zapret и драйвера WinDivert...")
            remove_all_services(log)
            time.sleep(1)

        # --- заменяем файлы
        backup = zdir.parent / (zdir.name + "_backup")
        inside = app_dir is not None and Path(app_dir).resolve().is_relative_to(zdir.resolve())
        replaced = False
        if zdir.exists() and not inside:
            try:
                if backup.exists():
                    shutil.rmtree(backup)
                os.rename(zdir, backup)
                shutil.copytree(new_root, zdir, copy_function=shutil.copy)
                replaced = True
                log(f"Старая версия сохранена в {backup}")
            except OSError as e:
                log(f"Не удалось переименовать папку ({e}), обновляю поверх...")
                if not zdir.exists() and backup.exists():
                    os.rename(backup, zdir)
        if not replaced:
            if zdir.exists():
                new_names = {p.name.lower() for p in new_root.glob("*.bat")}
                for p in zdir.glob("general*.bat"):
                    if p.name.lower() not in new_names:
                        p.unlink()
            shutil.copytree(new_root, zdir, dirs_exist_ok=True, copy_function=shutil.copy)
        log("Файлы обновлены")

        if had_install and keep_user:
            z.set_check_updates(check_upd)
            if ipset_mode != z.ipset_mode():  # в свежем релизе режим может быть другим (например, none)
                try:
                    z.set_ipset_mode(ipset_mode)
                except Exception as e:
                    log(f"⚠ Не удалось вернуть режим IPSet «{ipset_mode}»: {e}")
            if saved:
                log("Пользовательские списки и настройки восстановлены")

        z.ensure_user_lists(log)

        # --- снова ставим ту же стратегию
        result = {"version": z.version(), "strategy": strategy, "missing": False}
        if strategy and IS_WIN:
            if strategy in z.strategies():
                install_service(z, strategy, log)
            else:
                log(f"⚠ Стратегии «{strategy}» нет в новой версии — выберите другую")
                result["missing"] = True
        elif not had_service:
            log("Выберите стратегию и нажмите «Установить службу»")
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- исключения (сайты / игры)
import ipaddress
import threading
import urllib.parse

SITE_EXCLUDE_FILE = "list-exclude-user.txt"
IP_EXCLUDE_FILE = "ipset-exclude-user.txt"
# строки-заглушки Flowseal: файлы не должны быть пустыми, в интерфейсе их не показываем
LIST_PLACEHOLDERS = {"domain.example.abc", "203.0.113.113/32"}
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$")


def read_user_list(z: "Zapret", name: str) -> list[str]:
    """Записи пользовательского списка без комментариев, пустых строк и заглушек."""
    p = z.lists / name
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s and not s.startswith(("#", ";", "//")) and s not in LIST_PLACEHOLDERS and s not in out:
            out.append(s)
    return out


def write_user_list(z: "Zapret", name: str, entries: list[str]):
    """Перезаписывает список: комментарии из файла сохраняются, пустым файл не бывает (иначе winws не стартует)."""
    p = z.lists / name
    comments = []
    if p.exists():
        comments = [l.rstrip() for l in p.read_text(encoding="utf-8", errors="replace").splitlines()
                    if l.strip().startswith(("#", ";", "//"))]
    uniq = []
    for e in entries:
        if e and e not in uniq and e not in LIST_PLACEHOLDERS:
            uniq.append(e)
    placeholder = "203.0.113.113/32" if name.startswith("ipset") else "domain.example.abc"
    lines = comments + (uniq or [placeholder])
    p.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8", newline="")


def normalize_domain(s: str) -> str | None:
    """«https://www.Site.cc/post/1» → «site.cc». Поддомены winws исключает сам."""
    s = s.strip().strip("'\"").lower()
    if not s:
        return None
    if "://" not in s:
        s = "http://" + s
    try:
        host = urllib.parse.urlsplit(s).hostname or ""
    except ValueError:
        return None
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")  # кириллические домены → punycode
    except UnicodeError:
        return None
    if not _DOMAIN_RE.match(host) or re.fullmatch(r"[0-9.]+", host):
        return None  # IP-адрес — это не домен, его место в списке IP
    return host


def normalize_ip(s: str) -> str | None:
    """IP или подсеть → каноническая запись (одиночный IP без /32)."""
    s = s.strip()
    if not s:
        return None
    try:
        net = ipaddress.ip_network(s, strict=False)
    except ValueError:
        return None
    if net.num_addresses == 1:
        return str(net.network_address)
    return str(net)


def split_entries(text: str) -> list[str]:
    return [t for t in re.split(r"[\s,;]+", text) if t]


def is_public_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_global and not a.is_multicast


def ip_to_net24(ip: str) -> str:
    a = ipaddress.ip_address(ip)
    if a.version == 4:
        return str(ipaddress.ip_network(f"{ip}/24", strict=False))
    return str(ipaddress.ip_network(f"{ip}/64", strict=False))


def process_names() -> dict[int, str]:
    """PID → имя exe для всех процессов."""
    out = {}
    if not IS_WIN:
        return out
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return out
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            out[pe.th32ProcessID] = pe.szExeFile
            ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        kernel32.CloseHandle(snap)
    return out


class _WDFlow(ctypes.Structure):
    _fields_ = [("EndpointId", ctypes.c_uint64), ("ParentEndpointId", ctypes.c_uint64),
                ("ProcessId", ctypes.c_uint32), ("LocalAddr", ctypes.c_uint32 * 4),
                ("RemoteAddr", ctypes.c_uint32 * 4), ("LocalPort", ctypes.c_uint16),
                ("RemotePort", ctypes.c_uint16), ("Protocol", ctypes.c_uint8)]


class _WDAddress(ctypes.Structure):
    _fields_ = [("Timestamp", ctypes.c_int64), ("Bits", ctypes.c_uint32),
                ("Reserved2", ctypes.c_uint32), ("Union", ctypes.c_uint8 * 64)]


class FlowRecorder:
    """Запись новых сетевых соединений всех программ через слой FLOW драйвера WinDivert.

    Только наблюдение (SNIFF | RECV_ONLY): трафик не задерживается и не меняется.
    Видит и TCP, и UDP — в отличие от netstat, где у UDP нет адреса сервера."""

    LAYER_FLOW = 2
    FLAG_SNIFF, FLAG_RECV_ONLY = 0x1, 0x4
    EVENT_FLOW_ESTABLISHED = 1

    def __init__(self, z: "Zapret"):
        self.z = z
        self.dll = None
        self.h = None
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()
        self.flows: dict[str, dict[str, set]] = {}   # exe → {ip: {"udp:7777", ...}}
        self.error: str | None = None
        self._names: dict[int, str] = {}
        self._names_t = 0.0

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def count(self) -> int:
        with self.lock:
            return sum(len(v) for v in self.flows.values())

    def start(self):
        if not IS_WIN:
            raise WinError("Запись соединений работает только в Windows")
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            raise WinError("Нужна 64-битная сборка программы")
        dll_path = self.z.bin / "WinDivert.dll"
        if not dll_path.exists():
            raise WinError(f"Не найден {dll_path} — сначала скачайте zapret")
        self.dll = ctypes.WinDLL(str(dll_path), use_last_error=True)
        d = self.dll
        d.WinDivertOpen.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int16, ctypes.c_uint64]
        d.WinDivertOpen.restype = ctypes.c_void_p
        d.WinDivertRecv.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.POINTER(_WDAddress)]
        d.WinDivertRecv.restype = ctypes.c_int
        d.WinDivertShutdown.argtypes = [ctypes.c_void_p, ctypes.c_int]
        d.WinDivertShutdown.restype = ctypes.c_int
        d.WinDivertClose.argtypes = [ctypes.c_void_p]
        d.WinDivertClose.restype = ctypes.c_int
        d.WinDivertHelperFormatIPv4Address.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint]
        d.WinDivertHelperFormatIPv6Address.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_char_p, ctypes.c_uint]
        h = d.WinDivertOpen(b"!loopback", self.LAYER_FLOW, 0, self.FLAG_SNIFF | self.FLAG_RECV_ONLY)
        if h in (None, ctypes.c_void_p(-1).value):
            code = ctypes.get_last_error()
            self._free()
            hint = (" Драйвер не загрузился — возможно, его блокирует античит. Включите zapret и "
                    "начните запись до запуска игры.") if code in (577, 1275, 2) else ""
            raise WinError(f"Не удалось открыть WinDivert (код {code}).{hint}")
        self.h = h
        self.flows, self.error = {}, None
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _name(self, pid: int) -> str:
        n = self._names.get(pid)
        if n is None and time.time() - self._names_t > 0.5:
            self._names = process_names()
            self._names_t = time.time()
            n = self._names.get(pid)
        return n or f"PID {pid}"

    def _ip(self, a) -> str | None:
        buf = ctypes.create_string_buffer(64)
        # IPv4 хранится как IPv4-mapped IPv6 (::ffff:a.b.c.d)
        if a[1] == 0xFFFF and a[2] == 0 and a[3] == 0:
            self.dll.WinDivertHelperFormatIPv4Address(a[0], buf, 64)
        elif a[2] == 0xFFFF and a[0] == 0 and a[1] == 0:
            self.dll.WinDivertHelperFormatIPv4Address(a[3], buf, 64)
        else:
            self.dll.WinDivertHelperFormatIPv6Address(a, buf, 64)
        s = buf.value.decode("ascii", errors="replace")
        return s or None

    def _loop(self):
        addr = _WDAddress()
        try:
            while self.h is not None:
                if not self.dll.WinDivertRecv(self.h, None, 0, None, ctypes.byref(addr)):
                    code = ctypes.get_last_error()
                    if code not in (232, 6, 995):  # NO_DATA / INVALID_HANDLE / OPERATION_ABORTED — это остановка
                        self.error = f"WinDivertRecv: код {code}"
                    break
                if (addr.Bits >> 8) & 0xFF != self.EVENT_FLOW_ESTABLISHED:
                    continue
                f = _WDFlow.from_buffer_copy(bytes(addr.Union)[:ctypes.sizeof(_WDFlow)])
                ip = self._ip(f.RemoteAddr)
                if not ip or not is_public_ip(ip):
                    continue
                proto = {6: "tcp", 17: "udp"}.get(f.Protocol, str(f.Protocol))
                exe = self._name(f.ProcessId)
                with self.lock:
                    self.flows.setdefault(exe, {}).setdefault(ip, set()).add(f"{proto}:{f.RemotePort}")
        except Exception as e:  # noqa: BLE001
            self.error = str(e)

    def stop(self) -> dict[str, dict[str, set]]:
        h, self.h = self.h, None
        if h is not None:
            try:
                self.dll.WinDivertShutdown(h, 3)  # WINDIVERT_SHUTDOWN_BOTH — будит поток из Recv
            except Exception:  # noqa: BLE001
                pass
            if self.thread:
                self.thread.join(2)
            try:
                self.dll.WinDivertClose(h)
            except Exception:  # noqa: BLE001
                pass
        self.thread = None
        self._free()
        with self.lock:
            return {k: {ip: set(p) for ip, p in v.items()} for k, v in self.flows.items()}

    def _free(self):
        try:
            if self.dll is not None:
                kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
                kernel32.FreeLibrary(self.dll._handle)
        except Exception:  # noqa: BLE001
            pass
        self.dll = None
