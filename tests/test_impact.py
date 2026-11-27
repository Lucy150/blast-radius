"""
Tests for graph.py + queries.py. They build the graph in memory (":memory:"),
so they never touch data/blast-radius.rl.
"""

import pytest  # gives us fixtures and pytest.raises

from blast_radius import graph, parse, queries


@pytest.fixture
def conn():
    """A fixture is set-up code pytest runs before each test that asks for it."""
    c = graph.open_db(":memory:")  # throwaway in-memory database
    facts = parse.extract_facts(parse.load_resources("sample-app/manifests"))
    graph.load_facts(c, facts)
    yield c  # the test runs here
    c.close()  # clean-up after the test


def test_redis_secret_blast_radius(conn):
    report = queries.impact(conn, "secret/redis-cart-auth")
    assert set(report["directly_affected"]) == {"cartservice", "redis-cart"}
    # frontend and checkoutservice call cartservice, so they feel it too.
    assert "frontend" in report["upstream_callers"]
    assert "checkoutservice" in report["upstream_callers"]
    # frontend is behind the public Ingress.
    assert any(p["ingress"] == "shop" for p in report["public_entry_points"])
    assert "team-checkout" in report["teams_to_notify"]


def test_unknown_target_is_not_found(conn):
    report = queries.impact(conn, "secret/does-not-exist")
    assert report["found"] is False


def test_bad_target_text_raises(conn):
    with pytest.raises(ValueError):
        queries.impact(conn, "nonsense")


def test_missing_dependencies(conn):
    rows = queries.missing_dependencies(conn)
    assert any(r["service"] == "shoppingassistantservice" for r in rows)
