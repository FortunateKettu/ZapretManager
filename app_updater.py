"""Обновление портативного Zapret Manager через GitHub Releases."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError

from zapret_core import CREATE_NO_WINDOW, download, http_get

REPO = "FortunateKettu/ZapretManager"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
ASSET_NAME = "ZapretManager.exe"


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    url: str = ""
    size: int = 0
    sha256: str = ""


def check_latest(current: str) -> Release | None:
    try:
        data = json.loads(http_get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=12))
    except HTTPError as error:
        if error.code == 404:
            raise RuntimeError("На GitHub пока нет публичного стабильного релиза Zapret Manager.") from error
        raise RuntimeError(f"GitHub вернул ошибку HTTP {error.code}.") from error

    tag = data.get("tag_name", "")
    match = re.fullmatch(r"v?(\d+\.\d+\.\d+)", tag)
    if not match or data.get("draft") or data.get("prerelease"):
        raise RuntimeError("GitHub вернул релиз без стабильного номера версии Zapret Manager.")
    version = match[1]
    if tuple(map(int, version.split("."))) <= tuple(map(int, current.split("."))):
        return None

    url = f"{RELEASES_PAGE}/download/{tag}/{ASSET_NAME}"
    notes = (data.get("body") or "").strip()[:2500]
    for asset in data.get("assets", []):
        if asset.get("name") != ASSET_NAME or asset.get("state") != "uploaded":
            continue
        digest = re.fullmatch(r"sha256:([a-f0-9]{64})", asset.get("digest") or "", re.I)
        size = asset.get("size", 0)
        if asset.get("browser_download_url") == url and digest and isinstance(size, int) and size > 0:
            return Release(version, notes, url, size, digest[1].lower())
    return Release(version, notes)


def download_update(release: Release, executable: Path, progress) -> Path:
    fd, filename = tempfile.mkstemp(prefix=f".{executable.stem}-update-", suffix=".tmp",
                                    dir=executable.parent)
    os.close(fd)
    staged = Path(filename)
    try:
        download(release.url, staged, lambda done, _: progress(done, release.size))
        with staged.open("rb") as stream:
            signature = stream.read(2)
            stream.seek(0)
            hasher = hashlib.sha256()
            while chunk := stream.read(256 * 1024):
                hasher.update(chunk)
        if signature != b"MZ" or staged.stat().st_size != release.size or hasher.hexdigest() != release.sha256:
            raise RuntimeError("Скачанный EXE не совпадает с файлом релиза GitHub.")
        return staged
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


# Пути передаются через окружение и используются как значения, без подстановки в код PowerShell.
_REPLACE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:ZM_UPDATE_EXE
$stage = $env:ZM_UPDATE_STAGE
$backup = $stage + '.old'
$replaced = $false
try {
    $parentApp = $null
    try { $parentApp = [Diagnostics.Process]::GetProcessById([int]$env:ZM_UPDATE_PID) }
    catch [ArgumentException] {}
    if ($parentApp -and !$parentApp.WaitForExit(30000)) {
        throw 'Zapret Manager did not exit.'
    }
    $stream = [IO.File]::OpenRead($stage)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
    finally { $stream.Dispose(); $sha.Dispose() }
    if ($digest -ne $env:ZM_UPDATE_SHA256) {
        throw 'The downloaded file failed SHA-256 verification.'
    }
    # У onefile-сборки внешний загрузчик может удерживать EXE чуть дольше Python-процесса.
    for ($attempt = 0; ; $attempt++) {
        try {
            [IO.File]::Replace($stage, $exe, $backup)
            $replaced = $true
            break
        } catch {
            if ($attempt -ge 20 -or ![IO.File]::Exists($stage) -or [IO.File]::Exists($backup)) {
                throw
            }
            Start-Sleep -Milliseconds 250
        }
    }
    $launch = [Diagnostics.ProcessStartInfo]::new($exe, '--show-after-update')
    $launch.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
    $launch.UseShellExecute = $false
    $launch.EnvironmentVariables['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    $newApp = [Diagnostics.Process]::Start($launch)
    if ($newApp.WaitForExit(1500)) {
        throw "The updated executable exited ($($newApp.ExitCode))."
    }
    Remove-Item -LiteralPath $backup -ErrorAction SilentlyContinue
} catch {
    $reason = $_.Exception.Message
    if ($replaced -or [IO.File]::Exists($backup)) {
        try {
            if ([IO.File]::Exists($exe)) {
                [IO.File]::Replace($backup, $exe, [NullString]::Value)
            } else {
                [IO.File]::Move($backup, $exe)
            }
        } catch {
            $reason += "`nRecovery file: $backup`n$($_.Exception.Message)"
        }
    }
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show("Не удалось установить обновление.`n`n$reason", 'Zapret Manager')
} finally {
    Remove-Item -LiteralPath $stage -ErrorAction SilentlyContinue
}
"""


def apply_update(executable: Path, staged: Path, release: Release) -> None:
    script = base64.b64encode(_REPLACE_SCRIPT.encode("utf-16-le")).decode("ascii")
    powershell = (Path(os.environ.get("SystemRoot", r"C:\Windows"))
                  / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    env = os.environ | {"ZM_UPDATE_EXE": str(executable), "ZM_UPDATE_STAGE": str(staged),
                        "ZM_UPDATE_PID": str(os.getpid()), "ZM_UPDATE_SHA256": release.sha256}
    env.pop("PSModulePath", None)  # Windows PowerShell выберет свои системные модули.
    subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
                     cwd=executable.parent, env=env, creationflags=CREATE_NO_WINDOW)
