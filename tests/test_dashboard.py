"""Smoke test: the dashboard renders on an empty store and on the demo store without errors."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parent.parent / "dashboard" / "app.py")


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    from shopstock import db

    monkeypatch.setenv("SSP_DATABASE_URL", f"sqlite:///{tmp_path / 'dash.db'}")
    db.get_engine.cache_clear()
    yield
    db.get_engine.cache_clear()


def test_welcome_page_on_empty_store(fresh_db):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any("Welcome" in t.value for t in at.title)


def test_overview_on_demo_store(fresh_db):
    from shopstock.db import session_scope
    from shopstock.demo import load_demo

    with session_scope() as s:
        load_demo(s)
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any("Pine & Pour" in t.value for t in at.title)
    assert len(at.metric) >= 8
