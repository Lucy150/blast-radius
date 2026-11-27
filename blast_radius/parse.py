"""
parse.py - turn Kubernetes YAML files into graph "facts" (nodes and edges).

This file does NOT talk to the database. It only reads YAML and returns plain
Python data. Keeping it separate makes it easy to test (see tests/test_parse.py).

The flow is:
    YAML files  ->  load_resources()  ->  list of dicts (one per Kubernetes object)
    list of dicts  ->  extract_facts()  ->  Facts (nodes + edges)
"""

# "from __future__ import annotations" lets us write type hints like list[str]
# and refer to classes before they are defined. It only affects type hints.
from __future__ import annotations

# dataclass: a shortcut for writing small classes that just hold data.
# field: lets a dataclass attribute start as an empty list.
from dataclasses import dataclass, field

# Path: a nicer way to work with file paths than plain strings (works on Windows too).
from pathlib import Path

# yaml: the PyYAML library, which turns YAML text into Python dicts and lists.
import yaml

# The Kubernetes namespace to use when a resource does not say which one it is in.
DEFAULT_NAMESPACE = "default"


@dataclass
class Node:
    """One thing in the graph, e.g. a Deployment called 'cartservice'."""

    label: str  # the node type, e.g. "Deployment", "Secret", "Team"
    name: str  # the resource name, e.g. "cartservice"
    namespace: str = ""  # Kubernetes namespace; empty for Image and Team
    props: dict = field(default_factory=dict)  # any extra properties to store


@dataclass
class Edge:
    """One relationship between two nodes, e.g. cartservice -USES-> redis-cart-auth."""

    src_label: str  # label of the node the arrow starts from
    src_name: str  # name of the node the arrow starts from
    rel: str  # relationship type, e.g. "USES", "CALLS"
    dst_label: str  # label of the node the arrow points to
    dst_name: str  # name of the node the arrow points to
    namespace: str = ""  # namespace shared by both ends (empty for Image/Team ends)
    props: dict = field(default_factory=dict)  # extra info, e.g. which env var


@dataclass
class Facts:
    """Everything we learned from the YAML: all nodes and all edges."""

    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)


def load_resources(manifest_dir: str | Path) -> list[dict]:
    """Read every .yaml/.yml file in a folder (and its subfolders) and return a list of Kubernetes objects."""
    resources: list[dict] = []  # we will collect every object here
    folder = Path(manifest_dir)  # turn the string into a Path object
    # rglob ("recursive glob") also looks inside subfolders, e.g. manifests/cartservice/deployment.yaml.
    # sorted() makes the order the same on every computer, so results are repeatable.
    files = sorted(list(folder.rglob("*.yaml")) + list(folder.rglob("*.yml")))
    for path in files:
        text = path.read_text(encoding="utf-8")  # read the whole file as text
        # One YAML file can hold many objects separated by '---'.
        # safe_load_all reads them one by one. "safe" means it will not run code.
        for doc in yaml.safe_load_all(text):
            # Skip empty documents and anything that is not a Kubernetes object.
            if isinstance(doc, dict) and "kind" in doc:
                resources.append(doc)
    return resources


def _ns(obj: dict) -> str:
    """Return the object's namespace, or the default one if it has none."""
    # .get() returns None instead of crashing when a key is missing;
    # "or" then falls back to the default.
    return obj.get("metadata", {}).get("namespace") or DEFAULT_NAMESPACE


def _name(obj: dict) -> str:
    """Return the object's name (every Kubernetes object has metadata.name)."""
    return obj["metadata"]["name"]


def _containers(deployment: dict) -> list[dict]:
    """Return all containers (including init containers) of a Deployment's pod template."""
    pod_spec = deployment.get("spec", {}).get("template", {}).get("spec", {})
    return pod_spec.get("initContainers", []) + pod_spec.get("containers", [])


def _parse_host_port(value: str) -> str | None:
    """
    Turn an address like 'cartservice:7070' or 'http://frontend:80' into the
    host part ('cartservice' / 'frontend'). Returns None if it doesn't look like an address.
    """
    if not isinstance(value, str) or ":" not in value:
        return None  # not a host:port string
    value = value.split("://")[-1]  # drop 'http://' if present
    host = value.split(":")[0]  # keep the part before the port
    host = host.split(".")[0]  # 'cart.default.svc' -> 'cart' (short service name)
    return host or None  # empty string becomes None


def extract_facts(resources: list[dict]) -> Facts:
    """Walk through the Kubernetes objects and build the nodes and edges of the graph."""
    facts = Facts()

    # --- Pass 1: index Services by name, so Deployments can find who they call. ---
    # Key is (namespace, name); value is the Service object.
    services = {(_ns(r), _name(r)): r for r in resources if r["kind"] == "Service"}

    for r in resources:
        kind, name, ns = r["kind"], _name(r), _ns(r)

        # Secrets, ConfigMaps and ServiceAccounts are simple nodes with no outgoing edges.
        if kind in ("Secret", "ConfigMap", "ServiceAccount"):
            facts.nodes.append(Node(kind, name, ns))

        elif kind == "Service":
            # Store the Service with its selector so we can match Deployments later.
            selector = r.get("spec", {}).get("selector", {}) or {}
            facts.nodes.append(Node("Service", name, ns, {"type": r.get("spec", {}).get("type", "ClusterIP")}))
            # A Service SELECTS a Deployment when every selector label matches the
            # Deployment's pod template labels. We check that in pass 2 below.

        elif kind == "Ingress":
            facts.nodes.append(Node("Ingress", name, ns))
            # An Ingress has rules -> paths -> backend.service.name.
            for rule in r.get("spec", {}).get("rules", []) or []:
                host = rule.get("host", "")
                for p in rule.get("http", {}).get("paths", []) or []:
                    svc = p.get("backend", {}).get("service", {}).get("name")
                    if svc:
                        facts.edges.append(
                            Edge("Ingress", name, "ROUTES_TO", "Service", svc, ns, {"host": host, "path": p.get("path", "/")})
                        )

        elif kind == "Deployment":
            meta_labels = r.get("metadata", {}).get("labels", {}) or {}
            pod_spec = r.get("spec", {}).get("template", {}).get("spec", {})
            facts.nodes.append(Node("Deployment", name, ns, {"replicas": r.get("spec", {}).get("replicas", 1)}))

            # Team ownership comes from the 'team' label we added to every Deployment.
            team = meta_labels.get("team")
            if team:
                facts.nodes.append(Node("Team", team))
                facts.edges.append(Edge("Team", team, "OWNS", "Deployment", name, ns))

            # The ServiceAccount the pods run as.
            sa = pod_spec.get("serviceAccountName")
            if sa:
                facts.edges.append(Edge("Deployment", name, "RUNS_AS", "ServiceAccount", sa, ns))

            # Secrets / ConfigMaps mounted as volumes.
            for vol in pod_spec.get("volumes", []) or []:
                if "secret" in vol:
                    facts.edges.append(Edge("Deployment", name, "USES", "Secret", vol["secret"]["secretName"], ns, {"via": "volume"}))
                if "configMap" in vol:
                    facts.edges.append(Edge("Deployment", name, "USES", "ConfigMap", vol["configMap"]["name"], ns, {"via": "volume"}))

            for c in _containers(r):
                # Container image, e.g. 'redis:alpine'. Images are shared across namespaces.
                if c.get("image"):
                    facts.nodes.append(Node("Image", c["image"]))
                    facts.edges.append(Edge("Deployment", name, "RUNS", "Image", c["image"], ns, {"container": c.get("name", "")}))

                # envFrom pulls ALL keys of a Secret/ConfigMap into the container.
                for ef in c.get("envFrom", []) or []:
                    if "secretRef" in ef:
                        facts.edges.append(Edge("Deployment", name, "USES", "Secret", ef["secretRef"]["name"], ns, {"via": "envFrom"}))
                    if "configMapRef" in ef:
                        facts.edges.append(Edge("Deployment", name, "USES", "ConfigMap", ef["configMapRef"]["name"], ns, {"via": "envFrom"}))

                for env in c.get("env", []) or []:
                    vf = env.get("valueFrom", {}) or {}
                    # A single env var read from a Secret or ConfigMap key.
                    if "secretKeyRef" in vf:
                        facts.edges.append(Edge("Deployment", name, "USES", "Secret", vf["secretKeyRef"]["name"], ns, {"via": "env", "env": env["name"]}))
                    if "configMapKeyRef" in vf:
                        facts.edges.append(Edge("Deployment", name, "USES", "ConfigMap", vf["configMapKeyRef"]["name"], ns, {"via": "env", "env": env["name"]}))

                    # Service-to-service calls: env vars like CART_SERVICE_ADDR="cartservice:7070".
                    host = _parse_host_port(env.get("value", ""))
                    if host and env["name"].endswith("_ADDR"):
                        if (ns, host) not in services:
                            # The address points at a Service that is not in the manifests.
                            # We still add it, marked missing=True, because that is a real risk.
                            facts.nodes.append(Node("Service", host, ns, {"missing": True}))
                        facts.edges.append(Edge("Deployment", name, "CALLS", "Service", host, ns, {"env": env["name"]}))

    # --- Pass 2: connect Services to the Deployments they select. ---
    deployments = [r for r in resources if r["kind"] == "Deployment"]
    for (ns, svc_name), svc in services.items():
        selector = svc.get("spec", {}).get("selector", {}) or {}
        if not selector:
            continue  # a Service without a selector points at nothing we can see
        for d in deployments:
            if _ns(d) != ns:
                continue  # Services only select pods in their own namespace
            pod_labels = d.get("spec", {}).get("template", {}).get("metadata", {}).get("labels", {}) or {}
            # all(...) is True only if every selector key=value is in the pod labels.
            if all(pod_labels.get(k) == v for k, v in selector.items()):
                facts.edges.append(Edge("Service", svc_name, "SELECTS", "Deployment", _name(d), ns))

    return facts
