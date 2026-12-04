"""
queries.py - the "what breaks if I change X?" questions, written in Cypher.

Every function takes an open Relate connection and returns plain Python data
(dicts and lists), so the CLI, the tests and later an AI agent can all use it.

"Workload" = anything that runs pods: a Deployment, StatefulSet, DaemonSet, CronJob
or Job. The real kind is stored in the node's 'kind' property.
"""

from __future__ import annotations

import relate

from .graph import GLOBAL_LABELS  # labels identified by name only (no namespace)

# A pipeline reaches workloads like this: it BUILDS an Image that workloads RUN.
# [:REUSES*0..5] means "follow 0 to 5 REUSES arrows". Zero hops = the workflow itself,
# so a shared workflow also reaches every pipeline that calls it (and their images).
_PIPELINE_TO_WORKLOAD = "<-[:REUSES*0..5]-(:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-"

# A SecretProviderClass reaches workloads directly (they mount it) or through the Secret it syncs.
# [:SYNCS*0..1] = "follow 0 or 1 SYNCS arrows": an optional step, in one pattern.
_SPC_TO_WORKLOAD = "-[:SYNCS*0..1]->()<-[:USES]-"

# How each kind of target reaches the workloads it directly affects.
# The text is the middle of a Cypher pattern: (t:<Label>)<pattern>(w:Workload)
DIRECT_PATTERNS = {
    "Secret": "<-[:USES]-",  # workloads that read the Secret
    "ConfigMap": "<-[:USES]-",  # workloads that read the ConfigMap
    "Service": "-[:SELECTS]->",  # workloads behind the Service
    "Image": "<-[:RUNS]-",  # workloads running the image
    "ServiceAccount": "<-[:RUNS_AS]-",  # workloads running as that identity
    "Workflow": _PIPELINE_TO_WORKLOAD,  # workloads whose image this pipeline (or its callers) builds
    "Action": "<-[:USES_ACTION]-(:Workflow)" + _PIPELINE_TO_WORKLOAD,  # same, starting from an Action
    # A SecretProviderClass reaches workloads two ways: pods that mount it (0 SYNCS hops, so the
    # empty () is the class itself), and pods that read the Secret it syncs (1 SYNCS hop).
    "SecretProviderClass": _SPC_TO_WORKLOAD,
    # A vault secret: every class that fetches it, then the same two ways as above.
    "VaultSecret": "<-[:FETCHES]-(:SecretProviderClass)" + _SPC_TO_WORKLOAD,
}

# Short names people type on the command line, mapped to graph labels.
# Every workload kind maps to the one "Workload" label (names are unique per namespace
# in our graph, so 'statefulset/kafka' and 'workload/kafka' find the same node).
KIND_ALIASES = {
    "secret": "Secret",
    "configmap": "ConfigMap",
    "cm": "ConfigMap",
    "service": "Service",
    "svc": "Service",
    "workload": "Workload",
    "deployment": "Workload",
    "deploy": "Workload",
    "statefulset": "Workload",
    "sts": "Workload",
    "daemonset": "Workload",
    "ds": "Workload",
    "cronjob": "Workload",
    "cj": "Workload",
    "job": "Workload",
    "image": "Image",
    "serviceaccount": "ServiceAccount",
    "sa": "ServiceAccount",
    "workflow": "Workflow",
    "wf": "Workflow",
    "action": "Action",
    "secretproviderclass": "SecretProviderClass",
    "spc": "SecretProviderClass",
    "vaultsecret": "VaultSecret",  # e.g. vaultsecret/shop-prod-kv/kafka-client-password
    "kv": "VaultSecret",  # short form for Azure Key Vault users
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
    The Cypher text that finds the workloads a change to `label` touches directly.
    A separate function so the showcase page (site.py) can display the exact query we run.
    """
    if label == "Workload":
        # Changing a workload affects only itself directly - if it exists.
        return "MATCH (w:Workload {name: $name, namespace: $ns}) RETURN w.name AS name"
    match_t = "{name: $name}" if label in GLOBAL_LABELS else "{name: $name, namespace: $ns}"
    pattern = DIRECT_PATTERNS[label]  # label was checked by parse_target, so this is safe
    return f"MATCH (t:{label} {match_t}){pattern}(w:Workload) RETURN DISTINCT w.name AS name ORDER BY name"


# Workloads that depend on the affected ones, through 1 to MAX_HOPS DEPENDS_ON arrows.
UPSTREAM_QUERY = (
    f"MATCH p = (up:Workload)-[:DEPENDS_ON*1..{MAX_HOPS}]->(w:Workload) "
    "WHERE w.name IN $names AND w.namespace = $ns AND NOT up.name IN $names "
    "RETURN up.name AS name, min(length(p)) AS hops ORDER BY hops, name"
)


def directly_affected(conn: relate.Connection, label: str, name: str, namespace: str) -> list[str]:
    """Workloads touched directly by the change."""
    rows = conn.execute(direct_query(label), {"name": name, "ns": namespace}).fetchall()
    return [r["name"] for r in rows]


def upstream_callers(conn: relate.Connection, workloads: list[str], namespace: str) -> dict[str, int]:
    """
    Workloads that depend on the affected ones, directly or through a chain.
    Returns {workload_name: number_of_hops_away}; 1 = calls it directly.
    """
    if not workloads:
        return {}
    rows = conn.execute(UPSTREAM_QUERY, {"names": workloads, "ns": namespace}).fetchall()
    return {r["name"]: r["hops"] for r in rows}


def workload_kinds(conn: relate.Connection, workloads: list[str], namespace: str) -> dict[str, str]:
    """The real Kubernetes kind of each workload: {'kafka': 'StatefulSet', 'cartservice': 'Deployment'}."""
    if not workloads:
        return {}
    rows = conn.execute(
        "MATCH (w:Workload) WHERE w.name IN $names AND w.namespace = $ns RETURN w.name AS name, w.kind AS kind",
        {"names": workloads, "ns": namespace},
    ).fetchall()
    return {r["name"]: r["kind"] for r in rows}


def public_entry_points(conn: relate.Connection, workloads: list[str], namespace: str) -> list[dict]:
    """Ingresses (public URLs) that route to any of the given workloads."""
    if not workloads:
        return []
    rows = conn.execute(
        "MATCH (i:Ingress)-[r:ROUTES_TO]->(s:Service)-[:SELECTS]->(w:Workload) "
        "WHERE w.name IN $names AND w.namespace = $ns "
        "RETURN DISTINCT i.name AS ingress, r.host AS host, s.name AS service, w.name AS workload "
        "ORDER BY ingress",
        {"names": workloads, "ns": namespace},
    ).fetchall()
    return [dict(r) for r in rows]


def owning_teams(conn: relate.Connection, workloads: list[str], namespace: str) -> dict[str, list[str]]:
    """Which team owns which affected workload: {team: [workloads]}."""
    if not workloads:
        return {}
    rows = conn.execute(
        "MATCH (t:Team)-[:OWNS]->(w:Workload) "
        "WHERE w.name IN $names AND w.namespace = $ns "
        "RETURN t.name AS team, collect(w.name) AS workloads ORDER BY team",
        {"names": workloads, "ns": namespace},
    ).fetchall()
    return {r["team"]: sorted(r["workloads"]) for r in rows}


def build_pipelines(conn: relate.Connection, workloads: list[str], namespace: str) -> dict[str, list[str]]:
    """
    CI pipelines that build the images of the given workloads: {workflow: [workloads]}.
    These are the pipelines you run to ship a fix (or that a broken change will fail).
    """
    if not workloads:
        return {}
    rows = conn.execute(
        "MATCH (wf:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-(w:Workload) "
        "WHERE w.name IN $names AND w.namespace = $ns "
        # collect(DISTINCT x) gathers the x values of each group into one list, without repeats.
        "RETURN wf.name AS workflow, collect(DISTINCT w.name) AS workloads ORDER BY workflow",
        {"names": workloads, "ns": namespace},
    ).fetchall()
    return {r["workflow"]: sorted(r["workloads"]) for r in rows}


def impact(conn: relate.Connection, target: str, namespace: str = "default") -> dict:
    """
    The main question: if I change `target`, what is affected?
    Combines the queries above into one report (a plain dict).
    """
    label, name = parse_target(target)
    direct = directly_affected(conn, label, name, namespace)
    upstream = upstream_callers(conn, direct, namespace)
    everything = direct + list(upstream)  # all affected workloads
    kinds = workload_kinds(conn, everything, namespace)
    # For a workload target, show its real kind ("StatefulSet") instead of the label "Workload".
    shown_kind = kinds.get(name, label) if label == "Workload" else label
    return {
        "target": {"kind": shown_kind, "name": name, "namespace": namespace},
        "found": bool(direct),
        "directly_affected": direct,
        "upstream_callers": upstream,
        "kinds": kinds,  # {workload: 'Deployment' | 'StatefulSet' | 'DaemonSet' | 'CronJob' | 'Job'}
        "public_entry_points": public_entry_points(conn, everything, namespace),
        "teams_to_notify": owning_teams(conn, everything, namespace),
        "build_pipelines": build_pipelines(conn, direct, namespace),  # only direct: those images change
    }


def missing_dependencies(conn: relate.Connection) -> list[dict]:
    """Services that workloads call but that do not exist in the manifests."""
    rows = conn.execute(
        "MATCH (w:Workload)-[c:CALLS]->(s:Service {missing: true}) "
        "RETURN s.name AS service, w.name AS caller, c.env AS env_var ORDER BY service, caller"
    ).fetchall()
    return [dict(r) for r in rows]
