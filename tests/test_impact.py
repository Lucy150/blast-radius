"""
Tests for graph.py + queries.py. They build the graph in memory (":memory:"),
so they never touch data/blast-radius.rl.
"""

import pytest  # gives us fixtures and pytest.raises

from blast_radius import graph, parse, queries


# scope="module": build the graph ONCE for this whole file instead of once per test.
# Safe because these tests only read the graph, never change it.
@pytest.fixture(scope="module")
def conn():
    """A fixture is set-up code pytest runs before each test that asks for it."""
    c = graph.open_db(":memory:")  # throwaway in-memory database
    facts = parse.extract_facts(
        parse.load_resources("sample-app/manifests"),
        parse.load_workflows("sample-app/workflows"),  # include CI pipelines, like 'ingest'
    )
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


def test_shared_database_reaches_public_shop(conn):
    # postgres-orders-credentials -> order-service <- checkoutservice <- frontend <- Ingress shop
    report = queries.impact(conn, "secret/postgres-orders-credentials")
    assert "order-service" in report["directly_affected"]
    assert report["upstream_callers"]["frontend"] == 2  # checkoutservice is 1 hop, frontend 2
    assert {p["ingress"] for p in report["public_entry_points"]} >= {"shop", "api", "admin"}
    assert "order-service" in report["build_pipelines"]


def test_shared_workflow_affects_every_pipeline_that_reuses_it(conn):
    report = queries.impact(conn, "workflow/_build-and-push")
    assert "cartservice" in report["directly_affected"]  # cartservice.yml reuses it
    assert "adservice" not in report["directly_affected"]  # legacy pipeline: does not reuse it
    assert len(report["directly_affected"]) > 25


def test_old_action_version_finds_legacy_pipelines(conn):
    report = queries.impact(conn, "action/actions/checkout@v3")
    assert set(report["directly_affected"]) == {"adservice", "emailservice", "pdf-renderer", "reporting-service"}


def test_third_party_image_has_no_pipeline(conn):
    report = queries.impact(conn, "deployment/postgres-orders")
    assert report["build_pipelines"] == {}  # postgres:16.4 is pulled, not built here


def test_password_rotation_breaks_the_nightly_backup(conn):
    report = queries.impact(conn, "secret/postgres-orders-credentials")
    assert "db-backup" in report["directly_affected"]
    assert report["kinds"]["db-backup"] == "CronJob"
    assert report["kinds"]["postgres-orders"] == "StatefulSet"


def test_kind_aliases_find_the_same_workload(conn):
    a = queries.impact(conn, "statefulset/kafka")
    b = queries.impact(conn, "deployment/kafka")  # old habit: still works
    assert a["found"] and a["directly_affected"] == b["directly_affected"] == ["kafka"]
    assert a["target"]["kind"] == "StatefulSet"  # the report shows the real kind


def test_vault_rotation_finds_the_pod_the_secret_view_misses(conn):
    # The incident this feature exists for: rotate a Key Vault secret, restart every pod that reads it.
    vault = queries.impact(conn, "vaultsecret/shop-prod-kv/kafka-client-password")
    secret = queries.impact(conn, "secret/kafka-credentials")
    # search-indexer reads the password as a file from the CSI mount, not from the synced Secret.
    assert "search-indexer" in vault["directly_affected"]
    assert "search-indexer" not in secret["directly_affected"]
    # Everyone who reads the synced Secret is still found from the vault side.
    assert set(secret["directly_affected"]) < set(vault["directly_affected"])


def test_secret_provider_class_aliases(conn):
    a = queries.impact(conn, "spc/kafka-credentials-kv")
    b = queries.impact(conn, "secretproviderclass/kafka-credentials-kv")
    assert a["found"] and a["directly_affected"] == b["directly_affected"]
    assert "kafka" in a["directly_affected"]  # the broker itself mounts the class
