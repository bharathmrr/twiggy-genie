"""Load restaurants and dishes from the dataset (JSON or CSV) into the database.

The loader maps common field names, so it works with the official
twiggy_genie_v1 files and with the small sample set in data/sample.
Run:  python -m app.seed  [path-to-data-dir]
"""
import csv
import json
import sys
from pathlib import Path

from . import config
from .db import Base, engine, session_scope
from .models import Dish, Restaurant


def _first(d: dict, *keys, default=None):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "y", "open")


def _list(v):
    if v is None or v == "":
        return []
    if isinstance(v, list):
        return [str(x).strip().lower() for x in v if str(x).strip()]
    s = str(v).strip()
    if s.startswith("["):
        try:
            return [str(x).strip().lower() for x in json.loads(s)]
        except Exception:
            pass
    for sep in ("|", ";", ","):
        if sep in s:
            return [x.strip().lower() for x in s.split(sep) if x.strip()]
    return [s.lower()]


def _diet_type(d: dict) -> str:
    v = str(_first(d, "diet_type", "veg_type", "type", "food_type", "veg_nonveg", "is_veg", "veg", default="")).strip().lower()
    if v in ("true", "1", "yes", "veg", "vegetarian", "v", "pure veg"):
        return "veg"
    if v in ("egg", "eggetarian", "contains egg"):
        return "egg"
    if v in ("false", "0", "no", "nonveg", "non-veg", "non_veg", "non veg", "nv"):
        return "nonveg"
    return "nonveg"


def _spice(v) -> int:
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        n = int(v)
        return max(0, min(3, n if n <= 3 else round(n / 5 * 3)))
    s = str(v).strip().lower()
    if s.isdigit():
        return _spice(int(s))
    return {"none": 0, "no": 0, "mild": 1, "low": 1, "medium": 2, "moderate": 2, "hot": 3, "high": 3,
            "spicy": 2, "very hot": 3, "extra hot": 3}.get(s, 0)


def _hours(v):
    """Accept '10:00-23:00' or {'open':'10:00','close':'23:00'}."""
    if not v:
        return None, None
    if isinstance(v, dict):
        return _first(v, "open", "opens_at", "from"), _first(v, "close", "closes_at", "to")
    s = str(v)
    if "-" in s:
        a, b = s.split("-", 1)
        return a.strip()[:5], b.strip()[:5]
    return None, None


def _read(path: Path) -> list[dict]:
    if path.suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k in ("restaurants", "dishes", "items", "data", "intents"):
                if k in data and isinstance(data[k], list):
                    return data[k]
        return data
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def find_file(data_dir: Path, stem: str) -> Path | None:
    for ext in (".json", ".csv"):
        hits = sorted(data_dir.rglob(f"*{stem}*{ext}"))
        if hits:
            return hits[0]
    return None


def load(data_dir: Path | None = None, reset: bool = True) -> tuple[int, int]:
    data_dir = Path(data_dir or (config.DATA_DIR if config.DATA_DIR.exists() else config.SAMPLE_DATA_DIR))
    rfile, dfile = find_file(data_dir, "restaurant"), find_file(data_dir, "dish")
    if not rfile or not dfile:
        raise SystemExit(f"Could not find restaurants and dishes files under {data_dir}")
    if reset:
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    restaurants, dishes = _read(rfile), _read(dfile)
    nested = []
    with session_scope() as s:
        for r in restaurants:
            rid = str(_first(r, "id", "restaurant_id", "rid"))
            loc = r.get("location") if isinstance(r.get("location"), dict) else {}
            o, c = _hours(_first(r, "hours", "opening_hours", "timings"))
            s.add(Restaurant(
                id=rid, name=_first(r, "name", "restaurant_name", default=rid),
                city=_first(r, "city", default=loc.get("city", "")),
                area=_first(r, "area", "locality", "neighbourhood", default=loc.get("area", "")),
                cuisines=_list(_first(r, "cuisines", "cuisine", default=[])),
                lat=float(_first(r, "lat", "latitude", default=loc.get("lat", loc.get("latitude"))) or 0) or None,
                lng=float(_first(r, "lng", "lon", "longitude", default=loc.get("lng", loc.get("lon", loc.get("longitude")))) or 0) or None,
                rating=float(_first(r, "rating", "avg_rating", default=0) or 0),
                is_open=_bool(_first(r, "is_open", "open", "accepting_orders", default=True), True)
                and not _bool(_first(r, "is_closed", "closed", default=False)),
                opens_at=_first(r, "opens_at", "open_time", default=o),
                closes_at=_first(r, "closes_at", "close_time", default=c),
                description=_first(r, "description", "about", "desc", default=""),
                extra={k: v for k, v in r.items() if k not in ("menu", "dishes")},
            ))
            for d in r.get("menu") or r.get("dishes") or []:
                nested.append({**d, "restaurant_id": rid})
        s.flush()
        count = 0
        for d in list(dishes) + nested:
            did = str(_first(d, "id", "dish_id", "item_id"))
            s.add(Dish(
                id=did, restaurant_id=str(_first(d, "restaurant_id", "rid", "restaurant")),
                name=_first(d, "name", "dish_name", "item_name", default=did),
                description=_first(d, "description", "desc", default=""),
                cuisine=str(_first(d, "cuisine", default="")),
                category=str(_first(d, "category", "course", default="")),
                diet_type=_diet_type(d),
                jain_friendly=_bool(_first(d, "jain_friendly", "is_jain", "jain", default=False)),
                spice_level=_spice(_first(d, "spice_level", "spice", "spiciness", default=0)),
                allergens=_list(_first(d, "allergens", "allergen", default=[])),
                price=int(float(_first(d, "price", "price_inr", "cost", default=0))),
                prep_time_min=int(float(_first(d, "prep_time_min", "prep_time", "prep_minutes", "preparation_time", default=15))),
                rating=float(_first(d, "rating", default=0) or 0),
                available=_bool(_first(d, "available", "in_stock", "is_available", default=True), True),
            ))
            count += 1
    return len(restaurants), count


if __name__ == "__main__":
    r, d = load(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print(f"Loaded {r} restaurants and {d} dishes")
