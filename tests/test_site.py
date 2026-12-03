"""
Tests for site.py (the showcase page). Uses an in-memory graph, like test_impact.py.
"""

import json

import pytest

from blast_radius import graph, parse, site


@pytest.fixture(scope="module")
def data():
    """Build the graph in memory and collect everything the page shows."""
    conn = graph.open_db(":memory:")
    graph.load_facts(conn, parse.extract_facts(parse.load_resources("sample-app/manifests"), parse.load_workflows("sample-app/workflows")))
    yield site.build_data(conn)
    conn.close()


def test_every_scenario_has_a_report(data):
    # A typo in SCENARIOS would silently drop a button from the page.
    assert len(data["scenarios"]) == len(site.SCENARIOS)
    for s in data["scenarios"]:
        assert data["reports"][s["target"]]["found"]


def test_findings_come_from_the_graph(data):
    assert [u["deployment"] for u in data["unbuilt"]] == ["search-indexer"]  # postgres etc. are not "ours"
    assert any(a["action"] == "actions/checkout@v3" and a["latest"] == "actions/checkout@v4" for a in data["outdated_actions"])


def test_page_contains_the_data(data):
    html = site.render(data)
    assert site.PLACEHOLDER not in html  # the placeholder was replaced
    # The JSON inside the page must be valid, or the page shows nothing.
    payload = html.split("const DATA = ", 1)[1].split(";\n", 1)[0]
    assert json.loads(payload.replace("<\\/", "</"))["stats"]["nodes"]["Deployment"] == 44
