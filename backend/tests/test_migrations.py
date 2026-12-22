"""The Alembic migration must build the same tables as the models."""

import subprocess
import sys

from sqlalchemy import create_engine, inspect

from app.config import ROOT_DIR
from app.db.models import Base


def test_alembic_upgrade_creates_all_tables(tmp_path):
    url = f"sqlite:///{tmp_path / 'migrated.db'}"
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT_DIR,
        env={"DATABASE_URL": url, "PATH": ""},
        check=True,
        capture_output=True,
    )
    tables = set(inspect(create_engine(url)).get_table_names())
    assert set(Base.metadata.tables) <= tables
