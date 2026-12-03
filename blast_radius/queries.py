"""
queries.py - the "what breaks if I change X?" questions, written in Cypher.

Every function takes an open Relate connection and returns plain Python data
(dicts and lists), so the CLI, the tests and later an AI agent can all use it.
"""

from __future__ import annotations

import relate

from .graph import GLOBAL_LABELS  # labels identified by name only (no namespace)

# A pipeline reaches Deployments like this: it BUILDS an Image that Deployments RUN.
# [:REUSES*0..5] means "follow 0 to 5 REUSES arrows". Zero hops = the workflow itself,
# so a shared workflow also reaches every pipeline that calls it (and their images).
_PIPELINE_TO_DEPLOYMENT = "<-[:REUSES*0..5]-(:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-"

# How each kind of target reaches the Deployments it directly affects.
# The text is the middle of a Cypher pattern: (t:<Label>)<pattern>(d:Deployment)
DIRECT_PATTERNS = {
    "Secret": "<-[:USES]-",  # Deployments that read the Secret
    "ConfigMap": "<-[:USES]-",  # Deployments that read the ConfigMap
    "Service": "-[:SELECTS]->",  # Deployments behind the Service
    "Image": "<-[:RUNS]-",  # Deployments running the image
    "ServiceAccount": "<-[:RUNS_AS]-",  # Deployments running as that identity
    "Workflow": _PIPELINE_TO_DEPLOYMENT,  # Deployments whose image this pipeline (or its callers) builds
    "Action": "<-[:USES_ACTION]-(:Workflow)" + _PIPELINE_TO_DEPLOYMENT,  # same, starting from an Action
}

# Short names people type on the command line, mapped to graph labels.
KIND_ALIASES = {
    "secret": "Secret",
    "configmap": "ConfigMap",
    "cm": "ConfigMap",
    "service": "Service",
    "svc": "Service",
    "deployment": "Deployment",
    "deploy": "Deployment",
    "image": "Image",
    "serviceaccount": "ServiceAccount",
    "sa": "ServiceAccount",
    "workflow": "Workflow",
    "wf": "Workflow",
    "action": "Action",
}

# How far to follow DEPENDS_ON chains. 10 hops is far more than any real app needs.
MAX_HOPS = 10


def parse_target(target: str) -> tuple[str, str]:
    """
    Split 'secret/redis-cart-auth' into ('Secret', 'redis-cart-auth').
    Images contain '/' and ':' themselves, so we split only on the FIRST '/'.
    """
    if "/" not in target:
        raise ValueError("Target must look like kind/name, e.g. secret/redis-cart-auth")
    kind, name = target.split("/", 1)  # maxsplit=1 keeps the rest of the name intact
    label = KIND_ALIASES.get(kind.lower())
    if not label:
        raise ValueError(f"Unknown kind {kind!r}. Use one of: {', '.join(sorted(KIND_ALIASES))}")
    return label, name


def direct_query(label: str) -> str:
    """
    The Cypher text that finds the Deployments a change to `label` touches directly.
    A separate function so the showcase page (site.py) can display the exact query we run.
    """
    if label == "Deployment":
        # Changing a Deployment affects only itself directly - if it exists.
        return "MATCH (d:Deployment {name: $name, namespace: $ns}) RETURN d.name AS name"
    match_t = "{name: $name}" if label in GLOBAL_LABELS else "{name: $name, namespace: $ns}"
    pattern = DIRECT_PATTERNS[label]  # label was checked by parse_target, so this is safe
    return f"MATCH (t:{label} {match_t}){pattern}(d:Deployment) RETURN DISTINCT d.name AS name ORDER BY name"


# Deployments that depend on the affected ones, through 1 to MAX_HOPS DEPENDS_ON arrows.
UPSTREAM_QUERY = (
    f"MATCH p = (up:Deployment)-[:DEPENDS_ON*1..{MAX_HOPS}]->(d:Deployment) "
    "WHERE d.name IN $names AND d.namespace = $ns AND NOT up.name IN $names "
    "RETURN up.name AS name, min(length(p)) AS hops ORDER BY hops, name"
)


def directly_affected(conn: relate.Connection, label: str, name: str, namespace: str) -> list[str]:
    """Deployments touched directly by the change."""
    rows = conn.execute(direct_query(label), {"name": name, "ns": namespace}).fetchall()
    return [r["name"] for r in rows]


def upstream_callers(conn: relate.Connection, deployments: list[str], namespace: str) -> dict[str, int]:
    """
    Deployments that depend on the affected ones, directly or through a chain.
    Returns {deployment_name: number_of_hops_away}; 1 = calls it directly.
    """
    if not deployments:
        return {}
    rows = conn.execute(UPSTREAM_QUERY, {"names": deployments, "ns": namespace}).fetchall()
    return {r["name"]: r["hops"] for r in rows}


def public_entry_points(conn: relate.Connection, deployments: list[str], namespace: str) -> list[dict]:
    """Ingresses (public URLs) that route to any of the given Deployments."""
    if not deployments:
        return []
    rows = conn.execute(
        "MATCH (i:Ingress)-[r:ROUTES_TO]->(s:Service)-[:SELECTS]->(d:Deployment) "
        "WHERE d.name IN $names AND d.namespace = $ns "
        "RETURN DISTINCT i.name AS ingress, r.host AS host, s.name AS service, d.name AS deployment "
        "ORDER BY ingress",
        {"names": deployments, "ns": namespace},
    ).fetchall()
    return [dict(r) for r in rows]


def owning_teams(conn: relate.Connection, deployments: list[str], namespace: str) -> dict[str, list[str]]:
    """Which team owns which affected Deployment: {team: [deployments]}."""
    if not deployments:
        return {}
    rows = conn.execute(
        "MATCH (t:Team)-[:OWNS]->(d:Deployment) "
        "WHERE d.name IN $names AND d.namespace = $ns "
        "RETURN t.name AS team, collect(d.name) AS deployments ORDER BY team",
        {"names": deployments, "ns": namespace},
    ).fetchall()
    return {r["team"]: sorted(r["deployments"]) for r in rows}


def build_pipelines(conn: relate.Connection, deployments: list[str], namespace: str) -> dict[str, list[str]]:
    """
    CI pipelines that build the images of the given Deployments: {workflow: [deployments]}.
    These are the pipelines you run to ship a fix (or that a broken change will fail).
    """
    if not deployments:
        return {}
    rows = conn.execute(
        "MATCH (w:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-(d:Deployment) "
        "WHERE d.name IN $names AND d.namespace = $ns "
        # collect(DISTINCT x) gathers the x values of each group into one list, without repeats.
        "RETURN w.name AS workflow, collect(DISTINCT d.name) AS deployments ORDER BY workflow",
        {"names": deployments, "ns": namespace},
    ).fetchall()
    return {r["workflow"]: sorted(r["deployments"]) for r in rows}


def impact(conn: relate.Connection, target: str, namespace: str = "default") -> dict:
    """
    The main question: if I change `target`, what is affected?
    Combines the queries above into one report (a plain dict).
    """
    label, name = parse_target(target)
    direct = directly_affected(conn, label, name, namespace)
    upstream = upstream_callers(conn, direct, namespace)
    everything = direct + list(upstream)  # all affected Deployments
    return {
        "target": {"kind": label, "name": name, "namespace": namespace},
        "found": bool(direct),
        "directly_affected": direct,
        "upstream_callers": upstream,
        "public_entry_points": public_entry_points(conn, everything, namespace),
        "teams_to_notify": owning_teams(conn, everything, namespace),
        "build_pipelines": build_pipelines(conn, direct, namespace),  # only direct: those images change
    }


def missing_dependencies(conn: relate.Connection) -> list[dict]:
    """Services that Deployments call but that do not exist in the manifests."""
    rows = conn.execute(
        "MATCH (d:Deployment)-[c:CALLS]->(s:Service {missing: true}) "
        "RETURN s.name AS service, d.name AS caller, c.env AS env_var ORDER BY service, caller"
    ).fetchall()
    return [dict(r) for r in rows]
