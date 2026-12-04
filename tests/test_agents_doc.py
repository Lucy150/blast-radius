"""
Tests that every Cypher example in AGENTS.md still runs and returns rows.
AI agents copy these queries, so a broken example would mislead them.
"""

import re  # regular expressions, to find the ```cypher blocks
from pathlib import Path

import pytest

from blast_radius import graph, parse

# Every block that starts with ```cypher and ends with ``` (re.S lets '.' match newlines too).
QUERIES = re.findall(r"```cypher\n(.*?)```", Path("AGENTS.md").read_text(encoding="utf-8"), re.S)


@pytest.fixture(scope="module")
def conn():
    """The same graph 'ingest' builds, in memory."""
    c = graph.open_db(":memory:")
    graph.load_facts(c, parse.extract_facts(parse.load_resources("sample-app/manifests"), parse.load_workflows("sample-app/workflows")))
    yield c
    c.close()


def test_agents_doc_has_examples():
    assert len(QUERIES) >= 10  # if this drops, the regex or the doc changed


# parametrize: pytest runs the test once per query, and reports each one separately.
@pytest.mark.parametrize("query", QUERIES, ids=[f"query{i + 1}" for i in range(len(QUERIES))])
def test_example_query_returns_rows(conn, query):
    rows = conn.execute(query).fetchall()
    assert rows, f"No rows for:\n{query}"  # every example is written to find something in the sample
