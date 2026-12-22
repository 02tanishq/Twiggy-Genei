"""Load the Twiggy dataset into the database. Safe to re-run: rows are upserted by id."""

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Dish, Restaurant
from app.tools.guardrails import sanitize_description

BATCH = 500


def _upsert(db: Session, model, rows: list[dict]) -> None:
    insert = postgresql.insert if db.bind.dialect.name == "postgresql" else sqlite.insert
    for i in range(0, len(rows), BATCH):
        stmt = insert(model).values(rows[i : i + BATCH])
        update_cols = {c: stmt.excluded[c] for c in rows[0] if c != "id"}
        db.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols))


def seed(db: Session, data_dir: Path | None = None) -> dict:
    data_dir = data_dir or settings.data_dir
    restaurants = json.loads((data_dir / "restaurants.json").read_text())
    dishes = json.loads((data_dir / "dishes.json").read_text())

    restaurant_rows = []
    for r in restaurants:
        safe, flagged = sanitize_description(r["description"])
        restaurant_rows.append(
            {
                "id": r["id"],
                "name": r["name"],
                "city": r["city"],
                "cuisine": r["cuisine"],
                "description_raw": r["description"],
                "description_safe": safe,
                "injection_flagged": flagged,
                "lat": r["lat"],
                "lng": r["lng"],
                "rating": r["rating"],
                "open_hours": r["open_hours"],
                "is_open": r["is_open"],
                "price_band": r["price_band"],
            }
        )
    dish_rows = [
        {
            "id": d["id"],
            "restaurant_id": d["restaurant_id"],
            "name": d["name"],
            "veg_type": d["veg_type"],
            "jain_friendly": d["jain_friendly"],
            "spice_level": d["spice_level"],
            "allergens": sorted(d["allergens"]),
            "price": d["price"],
            "prep_minutes": d["prep_minutes"],
            "rating": d["rating"],
        }
        for d in dishes
    ]

    _upsert(db, Restaurant, restaurant_rows)
    _upsert(db, Dish, dish_rows)
    db.commit()

    return {
        "restaurants": db.scalar(select(func.count()).select_from(Restaurant)),
        "dishes": db.scalar(select(func.count()).select_from(Dish)),
        "injection_flagged": sorted(
            db.scalars(select(Restaurant.id).where(Restaurant.injection_flagged)).all()
        ),
    }
