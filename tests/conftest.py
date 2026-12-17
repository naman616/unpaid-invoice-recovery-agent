import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recovery import config, db, sample_data
from recovery.llm import MockLLM


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTBOX_PATH", str(tmp_path / "outbox.log"))
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


@pytest.fixture
def llm():
    return MockLLM()


@pytest.fixture
def loaded(conn):
    sample_data.load_sample(conn)
    return conn


def debtor_id(conn, name_part):
    return conn.execute("SELECT id FROM debtors WHERE name LIKE ?", (f"%{name_part}%",)).fetchone()["id"]
