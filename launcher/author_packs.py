"""Pinned publisher .mrpack releases, separate from user uploads and the live catalog."""
from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, unquote

PREFIX = "BHpack"
_REPOS = {"BYN9yKrV": "skywardmc/adrenaline", "paoFU4Vl": "skywardmc/additive"}


def _checked(data):
    if data.get("format") != 1:
        raise ValueError("Неизвестный формат каталога сборок.")
    projects, releases = {}, {}
    for item in data["projects"]:
        repo = _REPOS.get(item["project"])
        key = PREFIX + item["project"]
        if not repo or repo != item["repo"] or key in projects:
            raise ValueError("Неизвестный репозиторий сборки.")
        rows = []
        for r in item["releases"]:
            parsed = urlsplit(r["url"])
            path = re.fullmatch("/" + re.escape(repo) + r"/releases/download/([0-9]+[.][0-9]+[.][0-9]+)/([A-Za-z0-9+._-]+[.]mrpack)",
                                unquote(parsed.path))
            if (parsed.scheme != "https" or parsed.netloc != "github.com" or parsed.query or parsed.fragment
                    or not path or path[2] != item["title"] + "-" + r["number"] + ".mrpack"
                    or r["number"] != f'{path[1]}+mc{r["game"]}.{r["loader"]}'
                    or not re.fullmatch("[A-Za-z0-9]{8}", r["id"]) or r["id"] in releases
                    or type(r["size"]) is not int or not 0 < r["size"] <= 2**20
                    or not re.fullmatch("[0-9a-f]{128}", r["sha512"]) or not re.fullmatch("[0-9a-f]{40}", r["sha1"])):
                raise ValueError("Неверная запись выпуска GitHub.")
            row = {"id": r["id"], "project_id": key, "name": r["name"], "version_number": r["number"],
                   "version_type": "release", "game_versions": [r["game"]], "loaders": [r["loader"]],
                   "date_published": r["published"], "files": [{"primary": True, "filename": path[2],
                   "url": r["url"], "size": r["size"], "hashes": {"sha1": r["sha1"], "sha512": r["sha512"]}}]}
            rows.append(row)
            releases[row["id"]] = row
        if not rows:
            raise ValueError("У сборки нет проверенных выпусков.")
        projects[key] = {**item, "id": key, "project_type": "modpack", "releases": rows,
                         "author": repo.split("/")[0], "updated": max(r["date_published"] for r in rows)}
    return projects, releases


@lru_cache(maxsize=1)
def _catalog():
    return _checked(json.loads(Path(__file__).with_suffix(".json").read_text("utf-8")))


def project(key):
    item = _catalog()[0].get(key)
    if not item:
        raise ValueError("Сборка не входит в каталог GitHub.")
    return item


def release(key, version):
    row = _catalog()[1].get(version)
    if not row or row["project_id"] != key:
        raise ValueError("Выпуск не относится к выбранной сборке GitHub.")
    return row


def search(query, offset, version, loader, category, sort):
    words = query.casefold().split()
    hits = []
    for item in _catalog()[0].values():
        if category and category not in item["categories"]:
            continue
        text = " ".join([item["title"], item["description"], item["repo"], *item["descriptions"].values()]).casefold()
        if not all(word in text for word in words):
            continue
        games = [row["game_versions"][0] for row in item["releases"]
                 if (not loader or loader in row["loaders"]) and (not version or version in row["game_versions"])]
        if games:
            hits.append({k: item[k] for k in ("id", "title", "author", "description", "descriptions",
                                             "categories", "downloads", "follows", "published", "updated")} |
                        {"source": "github", "icon": item["icon"], "versions": games})
    if sort != "relevance":
        hits.sort(key=lambda h: h["published" if sort == "newest" else sort], reverse=True)
    return {"hits": hits[offset:offset + 12], "total": len(hits), "offset": offset, "limit": 12}
