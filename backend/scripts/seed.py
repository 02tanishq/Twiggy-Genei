"""Seed the database from data/. Usage: uv run python backend/scripts/seed.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.seed import seed  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402

if __name__ == "__main__":
    with SessionLocal() as db:
        result = seed(db)
    print(
        f"seeded {result['restaurants']} restaurants, {result['dishes']} dishes; "
        f"injection flagged: {', '.join(result['injection_flagged'])}"
    )
