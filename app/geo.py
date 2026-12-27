"""Distance and delivery-ETA helpers."""
import math
from datetime import datetime, timedelta, timezone

from . import config

IST = timezone(timedelta(hours=5, minutes=30))

# Fallback point per city when a user has no exact coordinates (e.g. eval users).
CITY_CENTERS = {
    "bengaluru": (12.9716, 77.5946), "bangalore": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090), "new delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
    "kolkata": (22.5726, 88.3639),
    "gurugram": (28.4595, 77.0266), "gurgaon": (28.4595, 77.0266),
}


def norm_city(city: str | None) -> str:
    c = (city or "").strip().lower()
    return {"bangalore": "bengaluru", "gurgaon": "gurugram", "new delhi": "delhi"}.get(c, c)


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def user_point(user) -> tuple[float, float] | None:
    if user.lat is not None and user.lng is not None:
        return (user.lat, user.lng)
    return CITY_CENTERS.get(norm_city(user.city))


def restaurant_point(r) -> tuple[float, float] | None:
    if r.lat is not None and r.lng is not None:
        return (r.lat, r.lng)
    return CITY_CENTERS.get(norm_city(r.city))


def distance_km(user, restaurant) -> float:
    u, r = user_point(user), restaurant_point(restaurant)
    if not u or not r:
        return 5.0  # unknown: assume a typical 5 km trip
    return round(haversine_km(u, r), 2)


def travel_minutes(km: float) -> int:
    return int(round(km / config.RIDER_SPEED_KMPH * 60)) + config.PICKUP_BUFFER_MIN


def delivery_eta(prep_minutes: int, km: float) -> int:
    """ETA = prep time + distance-based travel time (brief M2)."""
    return int(prep_minutes) + travel_minutes(km)


def delivery_fee(km: float) -> int:
    return 0 if km <= 3 else int(round(20 + 8 * (km - 3)))


def is_open_now(r, now: datetime | None = None) -> bool:
    if not r.is_open:
        return False
    if not r.opens_at or not r.closes_at:
        return True
    t = (now or datetime.now(IST)).astimezone(IST).strftime("%H:%M")
    if r.opens_at <= r.closes_at:
        return r.opens_at <= t < r.closes_at
    return t >= r.opens_at or t < r.closes_at  # open past midnight
