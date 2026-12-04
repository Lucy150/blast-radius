"""
graph.py - write the Facts from parse.py into a Relate graph database.

Relate is an embedded graph database: it runs inside this Python process
(no server to install). We store everything in ONE file: data/blast-radius.rl
"""

from __future__ import annotations

from collections import defaultdict  # a dict that creates an empty list for new keys
from pathlib import Path

import relate  # the Relate Python package (pip install relate-db)

from .parse import Facts  # the "." means "from this same package"

# Where the graph is stored. A single .rl file is easy for judges to download and inspect.
DEFAULT_DB_PATH = Path("data") / "blast-radius.rl"

# Cypher does not allow a label or relationship type to be a $parameter,
# so we must put them into the query text. To stay safe we only allow
# names from these fixed lists (never anything typed by a user).
ALLOWED_LABELS = {
    "Workload", "Service", "Secret", "ConfigMap", "ServiceAccount", "Ingress", "Image", "Team", "Workflow", "Action",
    "SecretProviderClass",  # Secrets Store CSI driver: fetches secrets from an external vault
    "VaultSecret",  # one secret inside that vault, e.g. an Azure Key Vault secret
}
ALLOWED_RELS = {
    "OWNS", "RUNS", "RUNS_AS", "USES", "CALLS", "SELECTS", "ROUTES_TO", "DEPENDS_ON",
    "FETCHES",  # (SecretProviderClass)-[:FETCHES]->(VaultSecret): the class reads this vault secret
    "SYNCS",  # (SecretProviderClass)-[:SYNCS]->(Secret): the driver copies values into this K8s Secret
    "BUILDS",  # (Workflow)-[:BUILDS]->(Image): this pipeline pushes that image
    "REUSES",  # (Workflow)-[:REUSES]->(Workflow): a job calls a shared (reusable) workflow
    "USES_ACTION",  # (Workflow)-[:USES_ACTION]->(Action): a step runs e.g. actions/checkout@v4
}

# Images, Teams, Workflows, Actions and vault secrets are not inside a Kubernetes namespace,
# so they are identified by name only.
GLOBAL_LABELS = {"Image", "Team", "Workflow", "Action", "VaultSecret"}


def _check(name: str, allowed: set[str]) -> str:
    """Stop with an error if a label/relationship name is not in the allowed list."""
    if name not in allowed:
        raise ValueError(f"Unexpected name {name!r}")
    return name


def _key(label: str) -> str:
    """
    The Cypher map used to find a node uniquely.
    Namespaced resources: {name, namespace}. Images/Teams: {name} only.
    """
    return "{name: row.name}" if label in GLOBAL_LABELS else "{name: row.name, namespace: row.namespace}"


def open_db(path: str | Path = DEFAULT_DB_PATH, read_only: bool = False) -> relate.Connection:
    """Open (or create) the Relate database file and return a connection."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)  # make sure the data/ folder exists
    return relate.connect(str(path), read_only=read_only)


def load_facts(conn: relate.Connection, facts: Facts) -> None:
    """Write all nodes and edges into the database. Safe to run again: MERGE avoids duplicates."""

    # Start from an empty graph so the file always matches the current YAML exactly.
    # DETACH DELETE removes nodes together with their relationships.
    conn.execute("MATCH (n) DETACH DELETE n")

    # ---- Nodes ----
    # Group nodes by label, because each label needs its own query text.
    by_label: dict[str, list[dict]] = defaultdict(list)
    for n in facts.nodes:
        by_label[n.label].append({"name": n.name, "namespace": n.namespace, "props": n.props})

    for label, rows in by_label.items():
        _check(label, ALLOWED_LABELS)
        # UNWIND turns the list $rows into one row at a time (like a for-loop in Cypher).
        # MERGE = "find this node, or create it if it does not exist".
        # SET n += row.props copies extra properties (replicas, missing, ...) onto the node.
        conn.execute(
            f"UNWIND $rows AS row "
            f"MERGE (n:{label} {_key(label)}) "
            f"SET n += row.props",
            {"rows": rows},
        )

    # ---- Edges ----
    # Group edges by (source label, relationship, target label) for the same reason.
    by_shape: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for e in facts.edges:
        by_shape[(e.src_label, e.rel, e.dst_label)].append(
            {"src": e.src_name, "dst": e.dst_name, "namespace": e.namespace, "props": e.props}
        )

    for (src_label, rel, dst_label), rows in by_shape.items():
        _check(src_label, ALLOWED_LABELS)
        _check(rel, ALLOWED_RELS)
        _check(dst_label, ALLOWED_LABELS)
        # Build the lookup for each end: global labels match by name only.
        src_match = "{name: row.src}" if src_label in GLOBAL_LABELS else "{name: row.src, namespace: row.namespace}"
        dst_match = "{name: row.dst}" if dst_label in GLOBAL_LABELS else "{name: row.dst, namespace: row.namespace}"
        conn.execute(
            f"UNWIND $rows AS row "
            f"MATCH (a:{src_label} {src_match}) "  # find the start node
            f"MATCH (b:{dst_label} {dst_match}) "  # find the end node
            f"MERGE (a)-[r:{rel}]->(b) "  # create the arrow once
            f"SET r += row.props",  # store extra info on the arrow
            {"rows": rows},
        )

    # ---- Derived edges: Workload DEPENDS_ON Workload ----
    # "A calls Service S, and S selects workload B" means A depends on B.
    # Storing this shortcut lets us follow long chains with one simple pattern:
    #   (x)-[:DEPENDS_ON*1..10]->(y)
    conn.execute(
        "MATCH (a:Workload)-[:CALLS]->(:Service)-[:SELECTS]->(b:Workload) "
        "WHERE a <> b "
        "MERGE (a)-[:DEPENDS_ON]->(b)"
    )


def stats(conn: relate.Connection) -> dict:
    """Count nodes per label and relationships per type (handy for a quick check)."""
    nodes = conn.execute("MATCH (n) RETURN labels(n)[0] AS label, count(*) AS count ORDER BY label").fetchall()
    rels = conn.execute("MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS count ORDER BY type").fetchall()
    return {"nodes": {r["label"]: r["count"] for r in nodes}, "relationships": {r["type"]: r["count"] for r in rels}}
