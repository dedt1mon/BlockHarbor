"""Small, persistent, per-build index of failed operations and Minecraft exits."""

import os
import re
import stat
import time
from pathlib import Path

from .diagnostics import RULES, read_log_chunk, redact

HISTORY_LIMIT = 50
_GAME_SIGNS = [(key, re.compile(pattern, re.I), title, advice)
               for key, pattern, title, _, advice in RULES]
_OPERATION_SIGNS = (
    ("disk", r"No space left|недостаточно места|not enough space|WinError 112", "На диске недостаточно места",
     "Освободи место на диске со сборкой и повтори операцию."),
    ("access", r"PermissionError|Permission denied|WinError (5|32)\b|доступ запрещ|отказано в доступе", "Нет доступа к файлу",
     "Закрой игру и другие программы, использующие этот файл. Проверь права записи в папку сборки."),
    ("integrity", r"контрольн\w* сумм|поврежд|checksum|hash mismatch", "Проверка файла не прошла",
     "Посмотри имя файла в подробностях и повтори загрузку из каталога."),
    ("dependency", r"зависимост|обязательн\w+ библиотек|dependency", "Проблема с зависимостью",
     "Открой каталог дополнений и проверь список обязательных библиотек для этой версии игры и загрузчика."),
    ("loader", r"нет поддерживаемой установки|не принимает сочетание|нет совместимого|incompatible|несовместим",
     "Версии компонентов не подходят друг другу", "Сверь версию игры и загрузчик с требованиями указанного компонента."),
    ("download", r"HTTP\s*\d{3}|timeout|timed out|тайм[\s-]?аут|ист[её]кло время ожидания|"
     r"соединени|не удалось скач|загрузка[^\n]*не завершена|интернет|сетев\w+ ошиб",
     "Не удалось получить файл или сведения о нём", "Посмотри имя файла или сервиса в подробностях. Проверь подключение и повтори загрузку."),
)
_GENERIC_LINE = re.compile(r"Caused by:|Exception in thread|\b(?:FATAL|ERROR)\b|(?:Exception|Error):", re.I)


# Java 8 Realms probes the account from the menu even for a local session.
# Restrict this exception to the poller at INFO level, never a stack, ERROR or FATAL.
_REALMS_POLL = re.compile(
    r"\[Realms Notification Availability checker(?: #\d+)?/INFO\](?: \[[^\]]+\])?: "
    r"Could not authorize you against Realms server: .*Failed to parse into SignedJWT: 0\s*$", re.I)
# Forge 14.21.1.2387 matches only the English 'Connection reset by peer'
# string. The same WinSock reset in another locale is logged as ERROR.
_DISPATCH = re.compile(r"\[Netty [^\]]+/ERROR\](?: \[[^\]]+\])?: NetworkDispatcher exception\s*$", re.I)
_RESET = re.compile(
    r"^\s*(?:java\.io\.IOException|java\.net\.SocketException):\s*"
    r"(?:удал[её]нный хост принудительно разорвал существующее подключение"
    r"|an existing connection was forcibly closed by the remote host|connection reset(?: by peer)?)[.!]?\s*$", re.I)
_STOPPING = re.compile(r"\[(?:Client|Render) thread/INFO\](?: \[[^\]]+\])?: Stopping!\s*$", re.I)
_FML_EXIT = re.compile(r"Java has been asked to exit \(code (-?\d+)\)", re.I)
_ROOT_ERROR = re.compile(
    r"Caused by:|Exception in thread|\bFATAL\b|#@[!?]@# Game crashed|"
    r"^\s*(?:[\w$]+\.)+[\w$]*(?:Exception|Error)\s*$", re.I)
_UNEXPLAINED = ("process-exit", "Причина завершения Minecraft не установлена",
                "Если игра закрылась сама, проверь logs/launcher-stderr.log и папку crash-reports "
                "этой сборки до следующего запуска.")
_DISCONNECTED = ("network-reset", "Соединение с игровым сервером прервалось",
                 "В журнале есть разрыв связи. Причина завершения игры не установлена. "
                 "Если мир открыт, попробуй подключиться снова. При повторении сравни журналы обоих игроков.")


def _recent_lines(folder, relative, started, *, from_start=False):
    # A mod can write arbitrary files or links. Read only a regular private log
    # inside this instance, with a bounded read and no waiting for special files.
    path = folder / relative
    try:
        if path.resolve() != folder.resolve() / relative:
            return []
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mtime + 1 < started:
            return []
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                return []
            lines = read_log_chunk(stream, 65536, tail=not from_start).splitlines()
        return [line[:1200] for line in (lines[:240] if from_start else lines[-240:])]
    except (OSError, ValueError, RuntimeError):
        return []


def _sequence(db):
    # Old databases used reusable SQLite rowids. Preserve their highest ID
    # before clearing so a delayed clear cannot erase a newly recorded error.
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('buildErrorSequence','0')")
    db.execute("""UPDATE settings SET value=CAST(MAX(CAST(value AS INTEGER),
                  (SELECT COALESCE(MAX(id),0) FROM build_errors)) AS TEXT)
                  WHERE key='buildErrorSequence'""")
    return int(db.execute("SELECT value FROM settings WHERE key='buildErrorSequence'").fetchone()[0])


def _save(store, pid, group, title, advice, stage, evidence):
    details = redact(evidence, store.root)[:2400]
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        sequence = _sequence(db) + 1
        db.execute("UPDATE settings SET value=? WHERE key='buildErrorSequence'", (str(sequence),))
        # Bind the entry to a still-existing build in this very transaction.
        db.execute("""INSERT INTO build_errors(id,pid,created,category,title,advice,stage,evidence)
                      SELECT ?,id,?,?,?,?,?,? FROM profiles WHERE id=?""",
                   (sequence, time.time(), group, title, advice, redact(stage, store.root)[:300], details, pid))
        db.execute("""DELETE FROM build_errors WHERE pid=? AND id NOT IN
                      (SELECT id FROM build_errors WHERE pid=? ORDER BY id DESC LIMIT ?)""",
                   (pid, pid, HISTORY_LIMIT))


_VERIFY_FILE = re.compile(r"^Не удалось проверить ([^:<>/\\\r\n]{1,210}\.(?:jar|zip|lzma|json)):", re.I)


def operation_stage(stage, message):
    # Concurrent download workers can report a different file between the
    # failure and its handler. The exception identifies the failed artifact.
    bad = _VERIFY_FILE.match(message)
    return "Проверка файла " + bad[1] if bad else stage


def record_operation(store, pid, stage, error):
    message = str(error)[:6000] or type(error).__name__
    for key, pattern, title, advice in _OPERATION_SIGNS:
        if re.search(pattern, message, re.I):
            break
    else:
        key, title = "operation", "Операция со сборкой не завершилась"
        advice = "Открой подробности ниже. В первой строке указано действие, во второй — сообщение лаунчера."
    _save(store, pid, key, title, advice, operation_stage(stage, message), message)


def record_steam(store, pid, reason, message, attempts, hosting, detail=""):
    from .steam_room_provider import safe_failure_detail
    # A persistent transport failure belongs in this build's history. It is
    # not a game crash. Never attach the helper's raw output or an account ID.
    stage = "Публикация мира в Steam" if hosting else "Поиск сетевой игры в Steam"
    diagnostic = safe_failure_detail(detail)
    details = f"{message}\nSteam LAN · {reason} · попыток {attempts}"
    if diagnostic:
        details += "\nSteam API · " + diagnostic
    _save(store, pid, "steam-lan", "Подключение к Steam не установлено",
          "BlockHarbor повторяет подключение автоматически.", stage, details)


_WORLD_REJECTION = re.compile(
    r"mismatched mod (?:channel )?list|mismatched (?:mod )?channels?"
    r"|channels? .{1,360}rejected (?:their |its )?(?:client|server) side version"
    r"|server requires .{1,220}(?:mods?|channels?) (?:that are )?missing"
    r"|missing mods? (?:on|from) (?:the )?client|incompatible FML modded server"
    r"|fml\.menu\.multiplayer\.incompatible|несовместим.{0,35}(?:набор|список) модов", re.I)


def record_world_rejection(store, pid, folder, started):
    # A connection error can return to Multiplayer without crashing the game.
    # Treat untrusted log messages as diagnostic evidence only, never as an
    # instruction to install files, close a JVM, or connect to any server.
    lines = _recent_lines(Path(folder), "logs/latest.log", started)
    found = [line for line in lines if re.search(r"/(?:ERROR|WARN)\]", line, re.I)
             and "[CHAT]" not in line and _WORLD_REJECTION.search(line)]
    if not found:
        return
    _save(store, pid, "world-mod-mismatch", "Состав модов при входе в мир различается",
          "Сверь версию Minecraft и загрузчик. Нажми «Доустановить моды» и введи код друга.",
          "Вход в сетевую игру", "\n".join("logs/latest.log · " + line[:520] for line in found[-4:]))


def record_friend_mods(store, pid, reason):
    _save(store, pid, "friend-mods", "Не удалось доустановить моды друга",
          "Закройте Minecraft и нажмите «Доустановить моды» в ошибках сборки. Используйте код друга.",
          "Проверка модов перед подключением через Steam", reason)


def record_dependencies(store, pid, missing, errors):
    """Keep a failed automatic download visible in this build's history only."""
    def requirement(row):
        version = row["version"]
        return row["id"] + (f" {version}" if version and version != "*" else "")

    needs = list(dict.fromkeys(requirement(row) for row in missing))
    explanation = ", ".join(needs[:6]) + ("…" if len(needs) > 6 else "")
    details = "\n".join(f"{row['source']} → {requirement(row)}" for row in missing)
    for key, reason in errors.items():
        if any(row["id"] == key for row in missing):
            details += f"\n{key} · {reason[:350]}"
    _save(store, pid, "local-dependencies", "Не удалось установить обязательные зависимости",
          redact("Добавленные моды сохранены. Для запуска нужны " + explanation + ".", store.root)[:600],
          "Установка зависимостей для локальных модов", details)


def _latest_crash_file(folder, started):
    directory = folder / "crash-reports"
    try:
        if directory.resolve() != folder.resolve() / "crash-reports":
            return None
        # Minecraft's report names begin with a sortable date and time.
        with os.scandir(directory) as entries:
            name = max((entry.name for entry in entries
                        if re.fullmatch(r"crash-\d{4}-\d{2}-\d{2}_[\w.-]+\.txt", entry.name)
                        and entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_mtime + 1 >= started), default=None)
        return f"crash-reports/{name}" if name else None
    except (OSError, RuntimeError):
        return None


def _exit_result(code, rows):
    """Classify only this run. A nonzero process status is always retained."""
    def render(selected):
        return "\n".join(f"{source} · {line}" for source, line in selected[-3:])

    rows = [(source, line) for source, line in rows if not _REALMS_POLL.search(line)]
    # A disconnect is context, not proof that it ended the JVM. Pair the
    # precise two-line Netty exception before considering it routine noise.
    resets = []
    other = []
    for source, line in rows:
        if (_RESET.fullmatch(line) and other and other[-1][0] == source
                and _DISPATCH.search(other[-1][1])):
            resets = [other.pop(), (source, line)]
        else:
            other.append((source, line))

    root = [(s, line) for s, line in other if _ROOT_ERROR.search(line)]
    for key, pattern, title, advice in _GAME_SIGNS:
        # A transient lookup failure need not be related to a later exception.
        candidates = root if root and key == "network" else other
        matches = [(s, line) for s, line in candidates if pattern.search(line)]
        if matches:
            return key, title, advice, render(matches)
    generic = [(s, line) for s, line in other if _GENERIC_LINE.search(line)]
    if root or generic:
        return ("crash", "Minecraft завершился с ошибкой",
                "Открой подробности ниже и проверь последние строки журнала Minecraft.",
                render(root or generic))

    # On 1.12 the client logs 'Stopping!' before cleanup, not after it.
    # Never convert that marker into a success or erase the real exit code.
    closing = [(s, line) for s, line in other if _STOPPING.search(line)
               or ((m := _FML_EXIT.search(line)) and m[1] == str(code))]
    evidence = f"Код завершения процесса: {code}"
    if resets or closing:
        evidence += "\n" + render(resets + closing[-1:])
    return (*(_DISCONNECTED if resets else _UNEXPLAINED), evidence)


def _native_failure(folder, java_pid, started):
    """Only read the tracked JVM's own error file; never export VM args, paths or memory."""
    if type(java_pid) is not int or not 0 < java_pid <= 0xffffffff or not started:
        return None
    name = f"hs_err_pid{java_pid}.log"
    header = _recent_lines(folder, name, started, from_start=True)[:20]
    if not any(line.strip() == "# A fatal error has been detected by the Java Runtime Environment:"
               for line in header[:4]):
        return None
    marker = next((line for line in header[:8] if re.search(rf"\bpid={java_pid}\b", line)), None)
    if marker is None:
        return None
    # Extract an allowlisted signal and bare library name. Even the head of
    # hs_err can include credentials immediately below the problematic frame.
    signal = re.match(r"^#\s+(EXCEPTION_[A-Z_]{1,48}|SIG[A-Z]{2,12}|Internal Error)\b", marker)
    details = name + " · " + (signal[1] if signal else "JVM")
    for preceding, frame in zip(header, header[1:]):
        if preceding.strip() == "# Problematic frame:":
            module = re.match(r"^#\s+[CVv]\s+\[([\w.-]{1,90}\.(?:dll|exe|dylib|so(?:\.\d+)*))[+\]]", frame, re.I)
            if module:
                details += " · " + module[1]
            break
    return ("jvm-fatal", "Критическая ошибка виртуальной машины Java",
            "В подробностях указано имя журнала Java. Сохрани его до нового запуска. "
            "Перед отправкой удали параметры запуска и личные данные.", details)


def record_exit(store, pid, code, started, *, folder=None, slot=0, java_pid=None):
    if not code:
        return False
    folder = Path(folder) if folder is not None else store.folder(pid)
    source_lines = []
    report_lines = []
    if started:
        for source in ("logs/fml-client-latest.log", "logs/debug.log", "logs/latest.log", "logs/launcher-stderr.log"):
            for line in _recent_lines(folder, source, started):
                # Forge debug files also list optional class probes. Only read
                # actual errors, explicit shutdown markers and Java causes.
                if source in ("logs/fml-client-latest.log", "logs/debug.log"):
                    if re.search(r"/(?:DEBUG|TRACE)\]", line, re.I):
                        continue
                    if not (_GENERIC_LINE.search(line) or _ROOT_ERROR.search(line)
                            or _FML_EXIT.search(line) or _STOPPING.search(line)):
                        continue
                source_lines.append((source, line))
        report = _latest_crash_file(folder, started)
        if report:
            report_lines = [(report, line) for line in _recent_lines(folder, report, started, from_start=True)]
    from . import missing_mods
    check_missing = missing_mods.signal(source_lines + report_lines)
    stage = f"Завершение Minecraft · код {code}"
    if type(slot) is int and slot > 0:
        stage += f" · окно {slot + 1}"
    # A fresh crash report outranks earlier, unrelated socket errors.
    result = _native_failure(folder, java_pid, started)
    if result is None and report_lines:
        result = _exit_result(code, report_lines)
        if result[0] == "process-exit":
            # Some mod reports name only a description. Preserve its location
            # without copying arbitrary environment/command-line sections.
            stronger = _exit_result(code, source_lines)
            if stronger[0] in {"network-reset", "network", "process-exit"}:
                result = ("crash", "Minecraft сохранил отчёт о сбое",
                          "Открой файл отчёта, указанный в подробностях.", report)
            else:
                result = stronger
    if result is None:
        result = _exit_result(code, source_lines)
    key, title, advice, evidence = result
    _save(store, pid, key, title, advice, stage, evidence)
    return check_missing


def visible_entry(row):
    """Correct old R19 summaries in both views, without rewriting history."""
    if row["category"] != "crash":
        return row
    match = re.fullmatch(r"Завершение Minecraft · код (-?\d+)(?: · окно \d+)?", row["stage"])
    if not match:
        return row
    lines = [line.partition(" · ") for line in row["evidence"].splitlines()]
    if (not all(separator and source == "logs/latest.log" for source, separator, _ in lines)
            or not any(_REALMS_POLL.search(line) or _DISPATCH.search(line) for _, _, line in lines)):
        return row
    key, title, advice, evidence = _exit_result(match[1], [(s, line) for s, _, line in lines])
    return dict(row, category=key, title=title, advice=advice, evidence=evidence)


def history(store, pid):
    store.profile(pid)
    with store.connection() as db:
        rows = db.execute("""SELECT id,created,category,title,advice,stage,evidence FROM build_errors
                             WHERE pid=? AND category != 'catalog-advice' ORDER BY id DESC LIMIT ?""", (pid, HISTORY_LIMIT)).fetchall()
    groups = {}
    for row in rows:
        row = visible_entry(row)
        group = groups.setdefault(row["category"], {"title": row["title"], "advice": row["advice"], "events": []})
        group["events"].append({"created": row["created"], "stage": operation_stage(row["stage"], row["evidence"]),
                                "evidence": row["evidence"]})
    return {"groups": list(groups.values()), "limit": HISTORY_LIMIT, "lastId": rows[0]["id"] if rows else 0}


def clear(store, pid, through_id):
    if type(through_id) is not int or not 0 <= through_id <= 2**63 - 1:
        raise ValueError("Обнови историю ошибок перед очисткой.")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
            raise ValueError("Сборка не найдена.")
        _sequence(db)
        deleted = db.execute("DELETE FROM build_errors WHERE pid=? AND id<=?", (pid, through_id)).rowcount
    return {"ok": True, "cleared": deleted, "message": "История ошибок сборки очищена."}
