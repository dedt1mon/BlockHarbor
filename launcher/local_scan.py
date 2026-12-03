"""Opt-in-operation local scanning; never a startup or Play hook.

No file upload service is used. Defender is invoked only when its read-only
policy says NeverSend; system policy is never changed by the launcher.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

from . import lifecycle


class ScanBlocked(ValueError):
    def __init__(self, result):
        self.result = result
        super().__init__(result["message"])


def _result(status, message, *, blocked=False, engine=""):
    return {"status": status, "message": message, "blocked": blocked, "engine": engine}


def _regular(path):
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _defender():
    # Never search PATH, the selected archive, or the current working directory.
    base = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows Defender/Platform"
    candidates = []
    if base.is_dir():
        for directory in base.iterdir():
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:-[0-9]+)?", directory.name):
                candidates.append(directory / "MpCmdRun.exe")
    candidates.sort(key=lambda path: tuple(map(int, re.findall(r"\d+", path.parent.name))), reverse=True)
    candidates.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender/MpCmdRun.exe")
    return next((path for path in candidates if _regular(path) and not any(p.is_symlink() for p in path.parents)), None)


def _powershell(script, *, folder=None):
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not _regular(executable):
        raise OSError("Windows PowerShell недоступен.")
    env = os.environ.copy()
    # Provider credentials have no purpose in an antivirus subprocess.
    env.pop("BLOCKHARBOR_CURSEFORGE_API_KEY", None)
    if folder is not None:
        env["BLOCKHARBOR_SCAN_ROOT"] = str(folder)
    completed = lifecycle.run(
        [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new(); " + script],
        timeout=20, capture_output=True, env=env,
    )
    if completed.returncode != 0 or len(completed.stdout or b"") > 32768:
        raise OSError("Не удалось прочитать состояние локального антивируса.")
    return json.loads(completed.stdout.decode("utf-8-sig"))


def _preferences():
    return _powershell(
        "$p=Get-MpPreference; $s=Get-MpComputerStatus; "
        "@{consent=[int]$p.SubmitSamplesConsent; archivesDisabled=[bool]$p.DisableArchiveScanning; "
        "enabled=[bool]($s.AMServiceEnabled -and $s.AntivirusEnabled); "
        "signature=[string]$s.AntivirusSignatureVersion} | ConvertTo-Json -Compress"
    )


def _detected(folder):
    value = _powershell(
        "$r=[IO.Path]::GetFullPath($env:BLOCKHARBOR_SCAN_ROOT).TrimEnd('\\')+'\\'; "
        "$found=$false; foreach($t in @(Get-MpThreatDetection)) { foreach($v in @($t.Resources)) { "
        "if(([string]$v).IndexOf($r,[StringComparison]::OrdinalIgnoreCase) -ge 0) {$found=$true} } }; "
        "@{threat=$found} | ConvertTo-Json -Compress", folder=folder,
    )
    return isinstance(value, dict) and value.get("threat") is True


def scan(folder, *, status=lambda message: None):
    """Return explicit not-performed, or clean; block threats/ambiguous scan results."""
    lifecycle.check()
    if os.name != "nt":
        return _result("not-performed", "Антивирусное сканирование не выполнено: встроенная проверка Microsoft Defender доступна только на Windows.")
    try:
        executable = _defender()
    except OSError:
        return _result("not-performed", "Антивирусное сканирование не выполнено: нет доступа к локальному сканеру.")
    if executable is None:
        return _result("not-performed", "Антивирусное сканирование не выполнено: поддерживаемый локальный сканер Microsoft Defender не найден.")
    try:
        before = _preferences()
        if not isinstance(before, dict) or before.get("consent") != 2:
            return _result("not-performed", "Антивирусное сканирование не выполнено: не подтверждён локальный режим Defender без отправки образцов. Настройки защиты не изменены.")
        if before.get("enabled") is not True or before.get("archivesDisabled") is not False:
            return _result("not-performed", "Антивирусное сканирование не выполнено: Defender или проверка архивов недоступны.")
        status("Проверяем файлы локальным антивирусом…")
        # Captured scanner output is deliberately not exposed: it can contain
        # local paths. Exit 2 conflates detections and failures in the CLI.
        env = os.environ.copy()
        env.pop("BLOCKHARBOR_CURSEFORGE_API_KEY", None)
        completed = lifecycle.run(
            [str(executable), "-Scan", "-ScanType", "3", "-File", str(Path(folder).resolve()), "-DisableRemediation"],
            timeout=600, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
        )
        if completed.returncode != 0:
            try:
                detected = _detected(folder)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                detected = False
            result = (_result("threat", "Локальный антивирус обнаружил угрозу. Импорт заблокирован.", blocked=True, engine="Microsoft Defender")
                      if detected else _result("not-performed", "Антивирус сообщил об угрозе или ошибке проверки. Импорт заблокирован до успешной проверки.", blocked=True, engine="Microsoft Defender"))
            raise ScanBlocked(result)
        after = _preferences()
        if (not isinstance(after, dict) or after.get("consent") != 2 or after.get("enabled") is not True
                or after.get("archivesDisabled") is not False):
            raise ScanBlocked(_result("not-performed", "Настройки антивируса изменились во время проверки. Результат не подтверждён; повтори импорт.", blocked=True, engine="Microsoft Defender"))
        return _result("clean", "Угроз не обнаружено", engine="Microsoft Defender")
    except (lifecycle.OperationCancelled, ScanBlocked):
        raise
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return _result("not-performed", "Антивирусное сканирование не выполнено: сканер не ответил, не завершил проверку или не предоставил доступ.", engine="Microsoft Defender")
