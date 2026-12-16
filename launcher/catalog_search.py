"""Verify search hits against a release for the exact Minecraft/loader tuple.

Project-level facets can match a Forge release for one game version and a Fabric
release for another. Only the per-release metadata can confirm their combination.
The bounded, cached lookups never download a JAR or mutate a build.
"""

import concurrent.futures
import time
import threading
from functools import lru_cache
from http.client import HTTPException

from . import catalog_filters, catalog_sources, lifecycle, modrinth

VERIFY_BUDGET = 20.0
MAX_SEARCH_TASKS = 16
PAGE_WORKERS = 12
INITIAL_SEARCHES = 4


@lru_cache(maxsize=512)
def _confirmed(game, loader, kind, project, source, period, hint=()):
    profile = {"version": game, "loader": loader}
    if hint:
        # Search already provides trusted project metadata. Only the version
        # list needs another request; checking the exact game/loader tuple and
        # artifact hashes is still mandatory, including for installed cards.
        metadata = dict(zip(("project_type", "title", "description", "icon_url"), hint))
        metadata["id"] = project
        releases = modrinth._releases(profile, kind, project, source=source, metadata=metadata)
    else:
        releases = modrinth._releases(profile, kind, project, source=source)
    preferred = next((release for release in releases if release.channel == "release"), next(iter(releases), None))
    if preferred is None:
        return None
    return {"version": preferred.version, "channel": preferred.channel, "releases": tuple(releases)}


class SearchService:
    """One bounded pool per window; a new query supersedes the previous query."""

    def __init__(self, owner=None):
        self.scope = lifecycle.CancellationScope()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(MAX_SEARCH_TASKS)
        self.initial_slots = threading.BoundedSemaphore(INITIAL_SEARCHES)
        self.pool = None
        self.active = None
        self.closed = False
        self.remove_owner = lambda: None
        self.remove_owner = owner.on_cancel(self.close) if owner else lambda: None

    def close(self):
        with self.lock:
            self.closed = True
            pool = self.pool
        self.scope.cancel()
        if pool:
            pool.shutdown(wait=False, cancel_futures=True)
        self.remove_owner()

    def _invoke(self, scope, function, args):
        with lifecycle.bind(scope):
            lifecycle.check()
            if function is not modrinth.search:
                return function(*args)
            # Superseded, uninterruptible DNS lookups must not monopolize
            # the entire pool. A verified page can fan out in a single wave.
            if not self.initial_slots.acquire(blocking=False):
                raise modrinth.CatalogError("Каталог завершает предыдущие запросы. Повтори поиск через несколько секунд.")
            try:
                return function(*args)
            finally:
                self.initial_slots.release()

    def _submit(self, scope, function, *args):
        if not self.slots.acquire(blocking=False):
            raise modrinth.CatalogError("Каталог завершает предыдущие запросы. Повтори поиск через несколько секунд.")
        try:
            with self.lock:
                self.scope.check()
                if self.closed:
                    raise lifecycle.OperationCancelled("Поиск закрыт.")
                if self.pool is None:
                    with lifecycle.bind(self.scope):
                        self.pool = lifecycle.Executor(max_workers=PAGE_WORKERS, thread_name_prefix="bh-catalog-check")
                future = self.pool.submit(self._invoke, scope, function, args)
        except BaseException:
            self.slots.release()
            raise
        # Do not release slots merely because an obsolete query was cancelled:
        # its work may still be queued behind an uninterruptible DNS lookup.
        future.add_done_callback(lambda _future: self.slots.release())
        return future

    @staticmethod
    def _result(future, deadline):
        while True:
            lifecycle.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise modrinth.CatalogError("Каталог не ответил за отведённое время. Повтори поиск.")
            try:
                return future.result(timeout=min(.1, remaining))
            except concurrent.futures.TimeoutError:
                if future.done():
                    return future.result()

    def search(self, profile, kind, query, offset, filters=None, sort="relevance", source="community", *, installed_files=()):
        selected_loaders = catalog_filters.loader_selection(kind, filters)
        owner = lifecycle.current_scope()
        scope = lifecycle.CancellationScope()
        remove = self.scope.on_cancel(scope.cancel)
        remove_caller = owner.on_cancel(scope.cancel) if owner else lambda: None
        with self.lock:
            previous, self.active = self.active, scope
        if previous:
            previous.cancel()
        accepted, unavailable = {}, False
        # This deadline includes the original project search as well as the
        # per-release checks, rather than granting each phase its own budget.
        deadline = time.monotonic() + VERIFY_BUDGET
        try:
            with lifecycle.bind(scope):
                page = self._result(self._submit(scope, modrinth.search, profile, kind, query, offset, filters, sort, source), deadline)
                unique = {}
                for hit in page["hits"]:
                    unique.setdefault(hit["id"], hit)
                jobs = {}
                for project, hit in unique.items():
                    lifecycle.check()
                    try:
                        hint = (hit["projectType"], hit.get("title", ""), hit.get("description", ""), hit.get("icon", "")) if "projectType" in hit else ()
                        future = self._submit(scope, _confirmed, profile["version"], profile["loader"], kind, project,
                                              hit.get("source", source), int(time.monotonic() // 300), hint)
                    except modrinth.CatalogError:
                        unavailable = True
                        break
                    jobs[future] = project
                pending = set(jobs)
                while pending and time.monotonic() < deadline:
                    lifecycle.check()
                    done, pending = concurrent.futures.wait(pending, timeout=min(.1, max(0, deadline - time.monotonic())),
                                                            return_when=concurrent.futures.FIRST_COMPLETED)
                    for future in done:
                        try:
                            match = future.result()
                        except lifecycle.OperationCancelled:
                            raise
                        except (ValueError, OSError, HTTPException, KeyError, TypeError):
                            unavailable = True
                        else:
                            if match:
                                if selected_loaders:
                                    matching = tuple(release for release in match["releases"]
                                                     if set(getattr(release, "loaders", ())) & set(selected_loaders))
                                    if not matching:
                                        continue
                                    preferred = next((release for release in matching if release.channel == "release"), matching[0])
                                    match = {"version": preferred.version, "channel": preferred.channel, "releases": matching}
                                accepted[jobs[future]] = match
                unavailable |= bool(pending)
                lifecycle.check()
        finally:
            scope.cancel()
            remove()
            remove_caller()
            with self.lock:
                if self.active is scope:
                    self.active = None
        hits = []
        by_size = modrinth._by_size(installed_files)
        for project, hit in unique.items():
            if project not in accepted:
                continue
            match = accepted[project]
            # Release metadata has already been fetched for compatibility. Match
            # local bytes against it without one more network request per card.
            installed = None
            options = []
            for release in match["releases"]:
                choice = next((candidate for candidate in modrinth._choices(release)
                               if modrinth._installed(by_size.get(candidate.size, ()), candidate)), None) if by_size else None
                if choice and installed is None:
                    installed = choice
                if len(options) < 8 and isinstance(release, modrinth.Package):
                    options.append(modrinth._display_version(choice or release, choice is not None))
                if len(options) >= 8 and (installed or not by_size):
                    break
            hits.append({**hit, "compatibility": "release-metadata", "recommendedVersion": match["version"],
                         "versions": options, "versionsComplete": len(options) == len(match["releases"]),
                         "installed": installed is not None, "installedVersion": installed.version if installed else ""})
        result = {**page, "hits": hits,
                  "verified": True, "totalIsEstimate": True,
                  **catalog_sources.describe(profile, kind, query, source,
                                             primary_unavailable=page.get("primaryUnavailable", False))}
        if unavailable:
            result.update(partial=True, message="Часть выпусков не удалось проверить. Показаны только дополнения с подтверждённой версией Minecraft и загрузчиком; повтори поиск позже.")
        return result


def search(profile, kind, query, offset, filters=None, sort="relevance", source="community"):
    """Convenience for non-window callers; the HTTP API retains its own service."""
    service = SearchService(lifecycle.current_scope())
    try:
        return service.search(profile, kind, query, offset, filters, sort, source)
    finally:
        service.close()
