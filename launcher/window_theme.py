"""Desktop theme chosen from the same local preferences as ui/seasons.js."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from . import product

# Shell indices (zero based). Group zero is the downloaded file's build season.
ICON_INDEX = {"summer": 1, "winter": 2, "spring": 3, "autumn": 4}
BACKGROUNDS = {"winter": "#0d1520", "spring": "#18151e", "summer": "#101516", "autumn": "#191411"}


def season_for(choice, today=None):
    if isinstance(choice, str) and choice in ICON_INDEX:
        return choice
    month = (today or date.today()).month
    return ("winter", "spring", "summer", "autumn")[(month % 12) // 3]


def frame_theme(settings, today=None):
    # Do not interpret paths, resource IDs or Win32 message values supplied by the UI.
    from .experience import Experience
    p = Experience.resolve_preferences(settings)
    season = season_for(p.get("season"), today)
    base = p["themeColor"]
    if p["theme"] == "dark" and base == "#101516" and p["surfaceColor"] in (None, "#192021"):
        base = BACKGROUNDS[season]
    return season, p.get("detailColors", {}).get("mainBackground", base)


def icon_path(root: Path, season):
    if product.profile().development and season in ICON_INDEX:
        path = root / "ui" / ("icon-" + season + ".ico")
        if path.is_file():
            return path
    return root / "ui" / "icon.ico"
