"""
parse.py - turn Kubernetes YAML files into graph "facts" (nodes and edges).

This file does NOT talk to the database. It only reads YAML and returns plain
Python data. Keeping it separate makes it easy to test (see tests/test_parse.py).

The flow is:
    YAML files  ->  load_resources()  ->  list of dicts (one per Kubernetes object)
    workflow files  ->  load_workflows()  ->  {workflow name: dict} (GitHub Actions, optional)
    both  ->  extract_facts()  ->  Facts (nodes + edges)
"""

# "from __future__ import annotations" lets us write type hints like list[str]
# and refer to classes before they are defined. It only affects type hints.
from __future__ import annotations

# dataclass: a shortcut for writing small classes that just hold data.
# field: lets a dataclass attribute start as an empty list.
from dataclasses import dataclass, field

# re: Python's built-in regular expressions, used to find 'docker build -t ...' in shell commands.
import re

# Path: a nicer way to work with file paths than plain strings (works on Windows too).
from pathlib import Path

# yaml: the PyYAML library, which turns YAML text into Python dicts and lists.
import yaml

# The Kubernetes namespace to use when a resource does not say which one it is in.
DEFAULT_NAMESPACE = "default"

# Finds the image name in shell commands like 'docker build -t ghcr.io/shop/api:${{ github.sha }} .'
# (\S+) captures everything up to the next space: that is the image (and tag).
DOCKER_BUILD_TAG = re.compile(r"docker\s+(?:buildx\s+)?build\b.*?\s(?:-t|--tag)[\s=]+(\S+)")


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


def load_workflows(workflow_dir: str | Path) -> dict[str, dict]:
    """
    Read GitHub Actions workflow files (*.yml / *.yaml) from one folder.
    Returns {workflow name: parsed YAML}. The name is the file name without
    extension, e.g. 'cartservice' for cartservice.yml. A missing folder gives {}.
    """
    folder = Path(workflow_dir)
    if not folder.is_dir():
        return {}  # workflows are optional: Kubernetes-only graphs still work
    workflows: dict[str, dict] = {}
    # glob (not rglob): GitHub only reads workflows directly inside .github/workflows/.
    for path in sorted(list(folder.glob("*.yml")) + list(folder.glob("*.yaml"))):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        # Every workflow has a 'jobs' section; skip anything else (e.g. a config file).
        if isinstance(doc, dict) and "jobs" in doc:
            workflows[path.stem] = doc  # .stem = file name without '.yml'
    return workflows


def image_repo(image: str) -> str:
    """
    Strip the tag or digest from an image reference, leaving the repository:
      'ghcr.io/shop/cart:1.0.0'            -> 'ghcr.io/shop/cart'
      'localhost:5000/cart'                -> 'localhost:5000/cart'  (that colon is a port, not a tag)
      'redis@sha256:abc...'                -> 'redis'
    Pipelines push a new tag on every commit, so we match pipelines to
    Deployments by repository, not by the exact tag.
    """
    image = image.split("@")[0]  # drop a digest like @sha256:...
    last_colon = image.rfind(":")  # rfind = position of the LAST ':' (-1 if none)
    if last_colon > image.rfind("/"):  # a ':' after the last '/' starts the tag
        image = image[:last_colon]  # keep everything before the tag
    return image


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


def extract_facts(resources: list[dict], workflows: dict[str, dict] | None = None) -> Facts:
    """
    Walk through the Kubernetes objects (and, if given, the CI workflows) and
    build the nodes and edges of the graph.
    """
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
                    # 'repo' (image without tag) lets pipelines find this image later.
                    facts.nodes.append(Node("Image", c["image"], props={"repo": image_repo(c["image"])}))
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

    # --- Pass 3: CI pipelines. Runs last because it needs the Image nodes from pass 1. ---
    if workflows:
        _extract_workflow_facts(workflows, facts)

    return facts


def _built_repos_from_step(step: dict) -> list[str]:
    """Image repositories that one workflow step builds (empty list if it builds none)."""
    tags: list[str] = []
    uses = step.get("uses") or ""
    if uses.startswith("docker/build-push-action"):
        # 'tags' can hold several images, separated by newlines or commas.
        tags += re.split(r"[\s,]+", str((step.get("with") or {}).get("tags", "")))
    # A plain shell step, e.g. 'docker build -t my/image:tag .' (findall = every match).
    tags += DOCKER_BUILD_TAG.findall(str(step.get("run") or ""))
    # Drop empty strings and names that are only a ${{ ... }} expression: we cannot know
    # their value without running the workflow (a reusable workflow gets it as an input).
    return [image_repo(t) for t in tags if t and "${{" not in image_repo(t)]


def _extract_workflow_facts(workflows: dict[str, dict], facts: Facts) -> None:
    """Add Workflow and Action nodes plus BUILDS / REUSES / USES_ACTION edges to `facts`."""
    # Index the Images that Deployments run by repository: {repo: {full image refs}}.
    # A set, because several Deployments can run the same image.
    images_by_repo: dict[str, set[str]] = {}
    for n in facts.nodes:
        if n.label == "Image":
            images_by_repo.setdefault(n.props["repo"], set()).add(n.name)

    for wf, doc in workflows.items():
        # 'name:' at the top of a workflow is its display name in the GitHub UI.
        facts.nodes.append(Node("Workflow", wf, props={"title": doc.get("name", wf)}))
        repos: set[str] = set()  # image repositories this workflow builds

        for job in (doc.get("jobs") or {}).values():
            if not isinstance(job, dict):
                continue  # malformed job; ignore it rather than crash

            # A job with 'uses:' calls a REUSABLE workflow instead of running steps, e.g.
            #   uses: ./.github/workflows/_build-and-push.yml   (same repo)
            #   uses: my-org/ci/.github/workflows/build.yml@v2  (another repo)
            if job.get("uses"):
                # Drop '@v2', then keep the file name without '.yml': '_build-and-push'.
                target = Path(job["uses"].split("@")[0]).stem
                facts.nodes.append(Node("Workflow", target))  # MERGE later makes this a no-op if it exists
                facts.edges.append(Edge("Workflow", wf, "REUSES", "Workflow", target))
                # Convention in our pipelines: the image to build is passed as 'with: image:'.
                # The CALLER is the one that builds it, because it chose which image.
                image = (job.get("with") or {}).get("image")
                if image and "${{" not in image:
                    repos.add(image_repo(image))

            for step in job.get("steps") or []:
                if step.get("uses"):
                    # Actions are identified by name AND version, e.g. 'actions/checkout@v3',
                    # so "who still uses v3?" is a simple lookup.
                    facts.nodes.append(Node("Action", step["uses"]))
                    facts.edges.append(Edge("Workflow", wf, "USES_ACTION", "Action", step["uses"]))
                repos.update(_built_repos_from_step(step))

        for repo in sorted(repos):
            if repo not in images_by_repo:
                # The pipeline builds an image no Deployment runs: probably a dead pipeline.
                facts.nodes.append(Node("Image", repo, props={"repo": repo, "deployed": False}))
                images_by_repo[repo] = {repo}
            for image in sorted(images_by_repo[repo]):
                facts.edges.append(Edge("Workflow", wf, "BUILDS", "Image", image))
