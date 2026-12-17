"""One human-readable UTF-8 JSON file for the selected build's error history."""

from datetime import datetime, timezone
import json
import re

from . import build_errors, file_exports, product
from .diagnostics import redact
from .version import VERSION


def _clean(text, root):
    # Older rows may predate the current filters. Redact again at the boundary,
    # including untrusted text supplied by a mod and the visible build name.
    text = re.sub(r"(?i)(?:[a-z]:[\\/]users[\\/]|/(?:home|Users)/)[^\\/\r\n]+", "<user>", str(text))
    text = re.sub(r"(?i)\b(?:bearer|basic)\s+[\w.\-+/=]{8,}", "<credential>", text)
    text = re.sub(r"(?i)\b(?:set-cookie|cookie)\s*:[^\r\n]*", "<cookie>", text)
    text = re.sub(r"(?i)\b(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})\b", "<id>", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", text)
    return redact(text, root)


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds")


def save(store, pid):
    if not isinstance(pid, str) or not pid:
        raise ValueError("Сборка не найдена.")
    # One snapshot, including the name before a simultaneous rename. Release
    # the read transaction before any potentially slow writes to Downloads.
    with store.connection() as db:
        db.execute("BEGIN")
        profile = db.execute("SELECT name,version,loader FROM profiles WHERE id=?", (pid,)).fetchone()
        if profile is None:
            raise ValueError("Сборка не найдена.")
        rows = db.execute("""SELECT created,category,title,advice,stage,evidence FROM build_errors
                             WHERE pid=? AND category!='catalog-advice' ORDER BY id DESC LIMIT ?""",
                          (pid, build_errors.HISTORY_LIMIT)).fetchall()
    if not rows:
        raise ValueError("В этой сборке нет сохранённых ошибок.")

    def clean(value):
        return _clean(value, store.root)

    now = datetime.now().astimezone()
    events = []
    for row in rows:
        row = build_errors.visible_entry(row)
        stage = build_errors.operation_stage(row["stage"], row["evidence"])
        events.append({
            "time": _iso(row["created"]),
            "category": clean(row["category"]),
            "title": clean(row["title"]),
            "stage": clean(stage),
            "details": clean(row["evidence"]).splitlines(),
            "advice": clean(row["advice"]),
        })
    report = {
        "format": "BlockHarbor.BuildErrors/1",
        "exportedAt": now.isoformat(timespec="seconds"),
        "launcher": {"version": VERSION, "channel": product.profile().name, "revision": product.build_id()[:12]},
        "build": {"name": clean(profile["name"]), "minecraft": clean(profile["version"]),
                  "loader": clean(profile["loader"])},
        "count": len(events),
        "historyLimit": build_errors.HISTORY_LIMIT,
        "errors": events,
    }
    name = now.strftime("BlockHarbor-errors-%Y%m%d-%H%M%S.json")
    payload = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    try:
        path = file_exports.save_to_downloads(name, payload, atomic=True)
        # Check the delivered file too, including a user-selected portal path.
        # A truncated or changed export must never be reported as successful.
        with path.open("rb") as saved:
            raw = saved.read(len(payload) + 1)
        if raw != payload or json.loads(raw) != report:
            raise ValueError("Не удалось проверить сохранённый отчёт. История ошибок сохранена. Повтори выгрузку.")
    except OSError as exc:
        raise ValueError("Не удалось сохранить отчёт. Проверь свободное место и доступ к папке «Загрузки».") from exc
    return {"ok": True, "name": path.name, "count": len(events)}
