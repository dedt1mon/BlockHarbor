"""Automatic local imports and one-click recovery for declared missing dependencies.

A log can request an inspection. Only installed descriptors supply mod IDs,
and only a compatible, hash-verified catalog artifact can satisfy a request.
Neither logs nor the UI supply URLs, project IDs or paths to the installer.
"""
import re
import secrets

from . import build_errors, compatibility, lifecycle, modrinth
from .transfers import TransferCancelled

_SIGNAL = re.compile(
    r"Missing (?:or unsupported )?(?:mandatory |required )?(?:mod(?:s| files?)?\b|dependenc(?:y|ies))"
    r"|(?:requires|depends on)\b.{0,320}\b(?:missing|not installed|not present|absent)"
    r"|\b(?:requires version .{0,180} of|currently, .{1,100} is not installed)"
    r"|\bactually(?: found| detected)?\s*[:=]\s*['\[]?\s*(?:missing|not present)"
    r"|\bmodresolutionexception\b|\bmissing mandatory dependencies\b"
    r"|(?:не установлен|отсутствует|не хватает).{0,80}(?:мод|зависим)", re.I)
_KEY = re.compile(r"[a-z0-9][a-z0-9_.-]{0,95}")
_STALE = "Состав сборки изменился. Запусти игру ещё раз."


def signal(source_lines):
    return any(_SIGNAL.search(line) for _, line in source_lines)


def inspect(store, pid, *, sources=None):
    report = compatibility.instance_report(store, pid, refresh=True)
    needed = []
    for finding in report["findings"]:
        if finding.get("code") != "missing-dependency":
            continue
        if sources is not None and finding["source"]["file"] not in sources:
            continue
        key = (finding.get("search") or {}).get("query", "")
        if not _KEY.fullmatch(key) or ".." in key or key in compatibility._PLATFORM or key == "minecraft":
            continue
        row = {"id": key, "version": finding["constraint"], "source": finding["source"]["file"]}
        if row not in needed:
            needed.append(row)
    if len(needed) > 32 and sources is None:
        return {"items": [], "revision": ""}
    return {"items": needed, "revision": report["revision"]}


def validate(releases, staged, requirements, loader):
    if not requirements:
        return
    provided = {}
    for release in releases:
        path = staged.get(release.version)
        if path is not None and release.kind == "mods":
            meta = compatibility._metadata(path, modrinth.file_stamp(path), loader)
            for key, (_, version) in meta.provided.items():
                provided.setdefault(key, []).append(version)
    for row in requirements:
        if not any(compatibility._any_match(v, row["version"].split(" / ")) is True
                   for v in provided.get(row["id"], [])):
            raise modrinth.PlanConflict("В файлах каталога не подтверждён нужный мод: " + row["id"])


def install(app, pid, event, revision, status):
    def recheck():
        failure = app.game_exit or {}
        if failure.get("id") != event or failure.get("profile") != pid or not failure.get("checkMissing"):
            raise ValueError(_STALE)
        app.require_profile_idle(pid)
        found = inspect(app.store, pid)
        if not found["items"] or revision != found["revision"]:
            raise ValueError(_STALE)
        return found["items"]

    return _install(app, pid, recheck(), status, recheck, app.care.publish_addons)


def _install(app, pid, rows, status, recheck, publisher):
    profile = compatibility.installation_profile(app.store, pid)
    items = modrinth._descriptor_dependencies(profile, rows)

    def before():
        recheck()
        app.care.before_change(pid, "Установка недостающих модов")

    return modrinth.install_selection(
        app.store, pid, items, status, app.lock, before_publish=before, transfer=app.transfers,
        publisher=publisher, advisory=True, required_mods=rows,
        after_publish=lambda releases: [
            app.care.remember_project(pid, r, {"title": r.title, "description": r.description}) for r in releases
        ],
    )


class LocalImports:
    """Bounded, single-use references to local files committed by this window.

    The picker sends files separately. Resolve only after all selected JARs are
    on disk so an included library is never downloaded over the user's copy.
    Both methods run under the window's mutation lock.
    """
    limit = 4096

    def __init__(self):
        self.pending = {}

    def remember(self, pid, name, stamp):
        token = secrets.token_hex(16)
        if len(self.pending) >= self.limit:
            self.pending.pop(next(iter(self.pending)))
        self.pending[token] = (pid, name, stamp)
        return token

    def start(self, app, pid, receipts):
        if (not isinstance(pid, str) or not isinstance(receipts, list)
                or not 1 <= len(receipts) <= self.limit
                or not all(isinstance(t, str) and len(t) == 32 and t in self.pending
                           and self.pending[t][0] == pid for t in receipts)
                or len(set(receipts)) != len(receipts)):
            raise ValueError("Список добавленных модов устарел.")
        sources = {self.pending[t][1]: self.pending[t][2] for t in receipts}
        result = app.start_job(
            lambda status: resolve_imports(app, pid, sources, status),
            profile=pid, job_data={"kind": "local-dependencies", "profileId": pid},
            cancellable=True,
        )
        for token in receipts:
            self.pending.pop(token)
        return result


def resolve_imports(app, pid, sources, status):
    """Install independent requirements separately. A failed lookup or transfer
    must never undo the caller's original files or another successful group.
    """
    folder = app.store.content_folder(pid, "mods")

    def check_sources():
        lifecycle.check()
        app.require_profile_idle(pid)
        for name, stamp in sources.items():
            file = folder / name
            if file.is_symlink() or not file.is_file() or modrinth.file_stamp(file) != stamp:
                raise ValueError("Состав сборки изменился. Установка зависимостей остановлена.")

    def current():
        check_sources()
        return inspect(app.store, pid, sources=sources)

    def publish(profile, pending):
        # This pass can only fill gaps. Existing versions, including a just
        # uploaded JAR, may be changed only by an explicit catalog operation.
        if any(release.replaces for release, _, _ in pending):
            raise modrinth.PlanConflict("Для установки зависимости потребуется заменить имеющийся мод.")
        return app.care.publish_addons(profile, pending)

    status("Проверяем обязательные зависимости…")
    # Most manual additions need no external files. Avoid re-reading every
    # installed JAR when the incoming descriptors only refer to the loader.
    check_sources()
    profile = app.store.profile(pid)

    def has_requirements(name, stamp):
        lifecycle.check()
        meta = compatibility._metadata(folder / name, stamp, profile["loader"], profile["version"])
        return any(relation == "required" and key != "minecraft" and key not in compatibility._PLATFORM
                   for relation, key, _ in meta.rules)

    snapshot = {"items": []}
    if any(has_requirements(name, stamp) for name, stamp in sources.items()):
        snapshot = inspect(app.store, pid, sources=sources)
    errors = {}
    # Bound distinct remote lookups, not the number of selected JARs that
    # declare the same library. Preserve any remaining IDs for Build Errors.
    keys = list(dict.fromkeys(row["id"] for row in snapshot["items"]))
    for key in keys[:32]:
        lifecycle.check()
        rows = [row for row in snapshot["items"] if row["id"] == key]
        if not rows:
            continue  # supplied by an earlier release or one of its nested JARs

        def recheck():
            if current()["revision"] != snapshot["revision"]:
                raise ValueError(_STALE)

        try:
            _install(app, pid, rows, status, recheck, publish)
        except lifecycle.OperationCancelled:
            raise
        except TransferCancelled as exc:
            raise lifecycle.OperationCancelled() from exc
        except modrinth.CatalogUnavailable as exc:
            # A single offline or rate-limited catalog must not impose the
            # full network timeout once per required ID.
            errors[key] = str(exc)
            break
        except (ValueError, OSError) as exc:
            errors[key] = str(exc) or type(exc).__name__
        snapshot = current()
    unresolved = snapshot["items"]
    if unresolved:
        build_errors.record_dependencies(app.store, pid, unresolved, errors)
    return {"ok": True, "message": f"Добавлено файлов: {len(sources)}.",
            "missingDependencies": len(unresolved)}
