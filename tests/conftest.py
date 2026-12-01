from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from shopstock.db import make_engine, session_factory

SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"
AS_OF = date(2026, 12, 1)


@pytest.fixture()
def session():
    engine = make_engine("sqlite:///:memory:")
    s = session_factory(engine)()
    try:
        yield s
    finally:
        s.close()
        engine.dispose()


@pytest.fixture(scope="session")
def demo_engine():
    from shopstock.demo import load_demo

    engine = make_engine("sqlite:///:memory:")
    s = session_factory(engine)()
    load_demo(s, as_of=AS_OF)
    s.commit()
    s.close()
    return engine


@pytest.fixture()
def demo_session(demo_engine):
    s = session_factory(demo_engine)()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture()
def sample_dir() -> Path:
    return SAMPLE
