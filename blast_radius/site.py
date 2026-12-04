"""
site.py - build the one-page showcase (docs/index.html) from the Relate graph.

Judges should not have to clone and run anything to understand the project. So this
file asks the graph every question in advance (one impact report per Secret,
ConfigMap, Workload, Workflow and Action) and bakes the answers into a single
HTML page. GitHub Pages can then serve that page as a website.

Nothing on the page is invented: every number comes from queries.py running against
data/blast-radius.rl, the same code the CLI uses.
"""

from __future__ import annotations

import json  # turns the Python data into JSON text for the page
from pathlib import Path

import relate

from . import graph, queries

# The page template: HTML + CSS + JavaScript, with a placeholder where the data goes.
TEMPLATE = Path(__file__).parent / "site_template.html"
PLACEHOLDER = "/*__BLAST_DATA__*/null"  # the template's JavaScript reads `const DATA = <this>;`

# Kinds of things a person might change. Each gets a pre-computed impact report.
TARGET_LABELS = ["Secret", "ConfigMap", "VaultSecret", "SecretProviderClass", "Workload", "Workflow", "Action"]

# The stories shown as buttons at the top of the page: (target, title, why it matters).
SCENARIOS = [
    ("secret/postgres-orders-credentials", "Rotate the orders database password",
     "A routine security task. Six workloads read this password, including the 02:00 backup job, and many more depend on them."),
    ("vaultsecret/shop-prod-kv/kafka-client-password", "Rotate a password in Azure Key Vault",
     "Pods get it through a SecretProviderClass and only pick up a new value when they restart. "
     "search-indexer reads the mounted file directly, so checking who reads the Kubernetes Secret misses one pod to restart. The vault view does not."),
    ("workflow/_build-and-push", "Edit the shared CI build workflow",
     "One YAML file that most pipelines reuse. A typo here stops every team from shipping."),
    ("workload/otel-collector", "Upgrade the tracing collector",
     "Feels like plumbing, nobody lists it as a dependency. Every app we build sends data to it."),
    ("action/actions/checkout@v3", "GitHub retires actions/checkout@v3",
     "Which pipelines still pin the old version, and which customer-facing services do they ship?"),
    ("configmap/feature-flags", "Flip a feature flag",
     "Only two services read the flags, but nine others call them, from the mobile app to the checkout page."),
]

DEFAULT_REPO_URL = "https://github.com/Lucy150/blast-radius"


def build_data(conn: relate.Connection, repo_url: str = DEFAULT_REPO_URL) -> dict:
    """Ask the graph everything the page needs and return it as one dict."""
    # Every node we can change. labels(n)[0] = the node's label, e.g. "Secret".
    targets = conn.execute(
        "MATCH (n) WHERE labels(n)[0] IN $labels "
        "RETURN labels(n)[0] AS label, n.name AS name ORDER BY label, name",
        {"labels": TARGET_LABELS},
    ).fetchall()

    reports = {}
    for t in targets:
        key = f"{t['label'].lower()}/{t['name']}"  # e.g. "secret/redis-cart-auth" (the CLI format)
        report = queries.impact(conn, key)  # the exact same function 'impact' uses
        report["direct_query"] = queries.direct_query(t["label"])  # shown on the page under "How Relate answered"
        reports[key] = report

    # The service-to-service arrows, so the page can draw how the impact travels.
    depends_on = conn.execute(
        "MATCH (a:Workload)-[:DEPENDS_ON]->(b:Workload) RETURN a.name AS src, b.name AS dst ORDER BY src, dst"
    ).fetchall()
    # Which team owns each workload (shown when you hover a box).
    owners = conn.execute("MATCH (t:Team)-[:OWNS]->(w:Workload) RETURN w.name AS workload, t.name AS team").fetchall()

    return {
        "unbuilt": unbuilt_images(conn),
        "outdated_actions": outdated_actions(conn),
        "repo_url": repo_url,
        "stats": graph.stats(conn),  # node and relationship counts
        "scenarios": [{"target": k, "title": title, "why": why} for k, title, why in SCENARIOS if k in reports],
        "reports": reports,
        "depends_on": [[r["src"], r["dst"]] for r in depends_on],
        "owners": {r["workload"]: r["team"] for r in owners},
        "missing": queries.missing_dependencies(conn),
        "upstream_query": queries.UPSTREAM_QUERY,
    }


def unbuilt_images(conn: relate.Connection) -> list[dict]:
    """
    Workloads whose image comes from one of OUR registries, yet no pipeline builds it.
    "Our registries" = the registries our pipelines push to (e.g. ghcr.io). This skips
    public images like postgres:16.4, which nobody here is expected to build.
    """
    rows = conn.execute(
        "MATCH (d:Workload)-[:RUNS]->(i:Image) "
        # OPTIONAL MATCH keeps the row even when nothing matches (w is then null), like a LEFT JOIN.
        "OPTIONAL MATCH (w:Workflow)-[:BUILDS]->(i) "
        "RETURN d.name AS workload, i.name AS image, i.repo AS repo, count(w) AS builders ORDER BY workload"
    ).fetchall()
    # The registry is the part before the first '/', e.g. 'ghcr.io' in 'ghcr.io/example-shop/api'.
    ours = {r["repo"].split("/")[0] for r in rows if r["builders"] > 0}
    return [
        {"workload": r["workload"], "image": r["image"]}
        for r in rows
        if r["builders"] == 0 and r["repo"].split("/")[0] in ours
    ]


def outdated_actions(conn: relate.Connection) -> list[dict]:
    """Actions used at an older major version than other pipelines already use, e.g. checkout@v3 next to @v4."""
    rows = conn.execute(
        "MATCH (w:Workflow)-[:USES_ACTION]->(a:Action) RETURN a.name AS action, collect(DISTINCT w.name) AS workflows ORDER BY action"
    ).fetchall()
    # Group versions by action: {'actions/checkout': {3: row, 4: row}}. Only simple '@v<number>' tags count.
    by_base: dict[str, dict[int, dict]] = {}
    for r in rows:
        base, _, version = r["action"].partition("@")  # 'actions/checkout@v3' -> ('actions/checkout', '@', 'v3')
        if version[:1] == "v" and version[1:].isdigit():
            by_base.setdefault(base, {})[int(version[1:])] = r
    result = []
    for base, versions in sorted(by_base.items()):
        newest = max(versions)  # highest major version in use
        for v, r in sorted(versions.items()):
            if v < newest:
                result.append({"action": r["action"], "latest": f"{base}@v{newest}", "workflows": sorted(r["workflows"])})
    return result


def render(data: dict) -> str:
    """Put the data into the HTML template and return the finished page."""
    # ensure_ascii=False keeps characters readable; replacing "</" stops a name like
    # "</script>" from ending the <script> block early (a standard safety step).
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    html = TEMPLATE.read_text(encoding="utf-8")
    if PLACEHOLDER not in html:
        raise RuntimeError(f"{TEMPLATE} has no {PLACEHOLDER} placeholder")
    return html.replace(PLACEHOLDER, payload)


def write_site(db_path: str | Path, out_path: str | Path, repo_url: str = DEFAULT_REPO_URL) -> dict:
    """Read the graph file (read-only) and write the showcase page. Returns the data used."""
    conn = graph.open_db(db_path, read_only=True)  # the page never changes the graph
    try:
        data = build_data(conn, repo_url)
    finally:
        conn.close()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)  # create docs/ if needed
    out.write_text(render(data), encoding="utf-8", newline="\n")
    return data
