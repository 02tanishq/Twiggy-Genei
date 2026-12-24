"""Food that fits the moment: the meal it is now in India, the season, and the weather in the
user's city.

General Indian food habits, not dataset facts: the dataset has no meal or weather tags, so this
only steers Genie's choice for open-ended requests ("something for dinner"). Search, the
guardrails and anything the user asked for always come first.

Weather comes from Open-Meteo (free, no API key), looked up at the centre of the city's
restaurants in the dataset, so nothing about the user leaves the server. A city's weather is
cached for 30 minutes; when the service is slow or down, the season stands in for it.
"""

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Restaurant

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

# (from hour, meal, what usually fits); checked in order, the last one wraps past midnight.
MEALS = [
    (5, "breakfast", "light breakfast dishes like idli, dosa, upma, poha or paratha"),
    (11, "lunch", "a filling meal: thali, curry with rice or roti, biryani"),
    (15, "evening snack", "snacks like chaat, samosa, pav bhaji, rolls or momos"),
    (19, "dinner", "a full meal: curries, biryani, noodles or fried rice"),
    (23, "late-night", "something easy late at night, like rolls, biryani or fried rice"),
]

# India's seasons by month, as the IMD counts them.
SEASONS = {1: "winter", 2: "winter", 3: "summer", 4: "summer", 5: "summer", 6: "monsoon",
           7: "monsoon", 8: "monsoon", 9: "monsoon", 10: "post-monsoon", 11: "post-monsoon",
           12: "winter"}  # fmt: skip

# How it feels outside, and what that calls for. Decided from the live temperature and rain;
# without weather, the season stands in (Chennai's winter is warm, which only live weather sees).
FEELS = {
    "cold": "something warm and hearty: dal, curries, biryani, hot parathas, idli sambar, "
    "gulab jamun; skip salads and chilled desserts",
    "hot": "something light and cooling: salads, lemon rice, chaat, fruit custard, rasmalai; go "
    "easy on heavy, very spicy food",
    "rainy": "hot comfort food and fried snacks: vada pav, pav bhaji, medu vada, hot noodles",
    "mild": "",
}
SEASON_FEEL = {"winter": "cold", "summer": "hot", "monsoon": "rainy", "post-monsoon": "mild"}
COLD_BELOW_C, HOT_FROM_C = 22, 32

# The new-chat example that fits the moment.
FEEL_WORDS = {
    "cold": "Something warm and hearty",
    "hot": "Something light and cooling",
    "rainy": "Something hot",
    "mild": "Something tasty",
}
MEAL_WORDS = {
    "breakfast": ("for breakfast", 200),
    "lunch": ("for lunch", 300),
    "evening snack": ("to snack on", 150),
    "dinner": ("for dinner", 400),
    "late-night": ("for a late-night bite", 300),
}

CACHE_SECONDS, RETRY_SECONDS = 30 * 60, 5 * 60
_cache: dict[str, tuple[float, dict | None]] = {}  # city -> (expires at, weather or None)


class Moment(BaseModel):
    """Now, for the user's city: what Genie's prompt, the app and get_meal_context show."""

    time: str  # "Fri 21:40 IST"
    meal: str
    meal_fits: str
    season: str
    city: str
    temp_c: int | None  # None when the weather service is off or failing
    sky: str | None
    feel: str  # cold, hot, rainy or mild
    feel_fits: str
    headline: str  # "Dinner time · 15°C and clear in Delhi · winter"
    example: str  # "Something warm and hearty for dinner under ₹400"

    def line(self) -> str:
        """The "Time now" line of Genie's context."""
        text = f"{self.time}, {self.meal} time: {self.meal_fits}. {self.city}: "
        text += f"{self.temp_c}°C, {self.sky}, {self.season}" if self.sky else self.season
        if self.feel_fits:
            text += f"; it feels {self.feel}, so lean to {self.feel_fits}"
        return text


def meal_now(now: datetime | None = None) -> tuple[str, str]:
    """(meal, what fits it) for the current hour in IST."""
    hour = (now or datetime.now(IST)).astimezone(IST).hour
    current = MEALS[-1]  # 23:00-05:00
    for start, meal, fits in MEALS:
        if 5 <= hour and hour >= start:
            current = (start, meal, fits)
    return current[1], current[2]


def sky(code: int) -> str:
    """WMO weather code -> a few words."""
    if code == 0:
        return "clear"
    if code in (1, 2):
        return "partly cloudy"
    if code == 3:
        return "cloudy"
    if code in (45, 48):
        return "foggy"
    if 51 <= code <= 57:
        return "drizzle"
    if 61 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    return "thunderstorm" if code >= 95 else "cloudy"


def feel(weather: dict | None, season: str) -> str:
    if weather is None:
        return SEASON_FEEL[season]
    if sky(weather["code"]) in ("drizzle", "rain", "thunderstorm"):
        return "rainy"
    if weather["temp_c"] < COLD_BELOW_C:
        return "cold"
    return "hot" if weather["temp_c"] >= HOT_FROM_C else "mild"


def weather(db: Session, city: str) -> dict | None:
    """{"temp_c", "code"} now in the city, or None if the weather service is off or failing."""
    if not settings.weather_url:
        return None
    hit = _cache.get(city)
    if hit and time.monotonic() < hit[0]:
        return hit[1]
    lat, lng = db.execute(
        select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(Restaurant.city == city)
    ).one()
    found = None
    if lat is not None:
        try:
            response = httpx.get(
                settings.weather_url,
                params={
                    "latitude": round(lat, 2),
                    "longitude": round(lng, 2),
                    "current": "temperature_2m,weather_code",
                },
                timeout=settings.weather_timeout_seconds,
            )
            response.raise_for_status()
            now = response.json()["current"]
            found = {"temp_c": round(now["temperature_2m"]), "code": int(now["weather_code"])}
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            log.warning("weather lookup for %s failed: %r", city, exc)
    # A failure is remembered for a shorter time, so a down service costs one timeout per 5 min.
    _cache[city] = (time.monotonic() + (CACHE_SECONDS if found else RETRY_SECONDS), found)
    return found


def moment(
    db: Session, city: str, budget: int | None = None, now: datetime | None = None
) -> Moment:
    now = (now or datetime.now(IST)).astimezone(IST)
    meal, meal_fits = meal_now(now)
    season = SEASONS[now.month]
    found = weather(db, city)
    how = feel(found, season)
    words, price = MEAL_WORDS[meal]
    price = min(price, budget) if budget else price
    where = f"{found['temp_c']}°C and {sky(found['code'])} in {city}" if found else city
    return Moment(
        time=f"{now:%a %H:%M} IST",
        meal=meal,
        meal_fits=meal_fits,
        season=season,
        city=city,
        temp_c=found["temp_c"] if found else None,
        sky=sky(found["code"]) if found else None,
        feel=how,
        feel_fits=FEELS[how],
        headline=f"{meal.capitalize()} time · {where} · {season}",
        example=f"{FEEL_WORDS[how]} {words} under ₹{price}",
    )
