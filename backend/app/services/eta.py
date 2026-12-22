"""Delivery time: straight-line distance x road factor, at an average city speed."""

import math

ROAD_FACTOR = 1.3  # roads are longer than the straight line
SPEED_KMPH = 20.0  # average city delivery speed
EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def road_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    return haversine_km(lat1, lng1, lat2, lng2) * ROAD_FACTOR


def travel_minutes(lat1: float, lng1: float, lat2: float, lng2: float) -> int:
    return math.ceil(road_km(lat1, lng1, lat2, lng2) / SPEED_KMPH * 60)
