"""ETA formula and the order lifecycle windows (pure functions)."""

from datetime import timedelta

import pytest

from app.db.models import Order, utcnow
from app.services.eta import haversine_km, road_km, travel_minutes
from app.services.orders import milestones, order_status


def test_haversine_known_distance():
    bengaluru, mumbai = (12.9716, 77.5946), (19.0760, 72.8777)
    assert haversine_km(*bengaluru, *mumbai) == pytest.approx(845, abs=5)
    assert haversine_km(*bengaluru, *bengaluru) == 0


def test_travel_minutes_uses_road_factor_and_city_speed():
    # 0.09 degrees of latitude is 10.0 km straight, 13.01 km by road: 39.03 min, rounded up
    assert road_km(12.0, 77.0, 12.09, 77.0) == pytest.approx(13.0, abs=0.1)
    assert travel_minutes(12.0, 77.0, 12.09, 77.0) == 40
    assert travel_minutes(12.0, 77.0, 12.0, 77.0) == 0


def test_milestones_end_exactly_at_the_eta():
    steps = milestones(prep_minutes=15, travel_minutes=20)
    assert [name for name, _ in steps] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert dict(steps)["OUT_FOR_DELIVERY"] == 15
    assert dict(steps)["DELIVERED"] == 15 + 20  # = eta_minutes


@pytest.mark.parametrize(
    ("minutes", "status"),
    [
        (0, "PLACED"),
        (0.9, "PLACED"),
        (1, "ACCEPTED"),
        (2.9, "ACCEPTED"),
        (3, "PREPARING"),
        (14.9, "PREPARING"),
        (15, "OUT_FOR_DELIVERY"),
        (34.9, "OUT_FOR_DELIVERY"),
        (35, "DELIVERED"),
        (500, "DELIVERED"),
    ],
)
def test_status_windows(minutes, status):
    now = utcnow()
    order = Order(placed_at=now - timedelta(minutes=minutes), prep_minutes=15, travel_minutes=20)
    assert order_status(order, now) == status


def test_cancelled_wins_over_the_clock():
    now = utcnow()
    order = Order(
        placed_at=now - timedelta(minutes=500),
        prep_minutes=15,
        travel_minutes=20,
        cancelled_at=now - timedelta(minutes=499),
    )
    assert order_status(order, now) == "CANCELLED"
