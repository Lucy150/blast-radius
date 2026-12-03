"""
Tests for parse.py. They only read YAML - no database needed.
Run all tests with:  pytest
"""

from blast_radius import parse

MANIFESTS = "sample-app/manifests"  # pytest runs from the project root folder


def _facts():
    """Helper: parse the sample app once per test."""
    print(f"Loading manifests from {MANIFESTS}")
    print(parse.extract_facts(parse.load_resources(MANIFESTS)))
    return parse.extract_facts(parse.load_resources(MANIFESTS))


def _edges(facts, rel):
    """Helper: all (source, target) name pairs for one relationship type."""
    print(f"Looking for edges with rel={rel}")
    print(f"Edges: {[(e.src_name, e.dst_name) for e in facts.edges if e.rel == rel]}")
    return {(e.src_name, e.dst_name) for e in facts.edges if e.rel == rel}


def test_loads_all_objects():
    resources = parse.load_resources(MANIFESTS)
    print(f"Resources: {resources}")
    kinds = {r["kind"] for r in resources}
    print(f"Kinds: {kinds}")
    # The sample has these kinds; if one disappears, something broke.
    assert {"Deployment", "Service", "Secret", "ConfigMap", "Ingress"} <= kinds


def test_cartservice_uses_redis_secret():
    facts = _facts()
    print(f"Checking if cartservice uses redis-cart-auth")
    print(f"Edges: {[(e.src_name, e.dst_name) for e in facts.edges if e.rel == 'USES']}")
    assert ("cartservice", "redis-cart-auth") in _edges(facts, "USES")


def test_checkout_calls_payment():
    facts = _facts()
    print(f"Checking if checkoutservice calls paymentservice")
    print(f"Edges: {[(e.src_name, e.dst_name) for e in facts.edges if e.rel == 'CALLS']}")
    assert ("checkoutservice", "paymentservice") in _edges(facts, "CALLS")


def test_service_selects_its_deployment():
    facts = _facts()
    print(f"Checking if service selects its deployment")
    print(f"Edges: {[(e.src_name, e.dst_name) for e in facts.edges if e.rel == 'SELECTS']}")
    assert ("cartservice", "cartservice") in _edges(facts, "SELECTS")


def test_missing_service_is_flagged():
    # frontend points at shoppingassistantservice, which is not deployed.
    facts = _facts()
    print(f"Checking for missing services")
    missing = [n for n in facts.nodes if n.props.get("missing")]
    print(f"Missing services: {missing}")
    assert any(n.name == "shoppingassistantservice" for n in missing)


def test_parse_host_port():
    print("Testing _parse_host_port")
    print(parse._parse_host_port("http://frontend:80"))
    print(parse._parse_host_port("cartservice:7070"))
    print(parse._parse_host_port("no-port-here"))
    assert parse._parse_host_port("cartservice:7070") == "cartservice"
    assert parse._parse_host_port("http://frontend:80") == "frontend"
    assert parse._parse_host_port("no-port-here") is None


# ---- CI workflows (GitHub Actions) ----
WORKFLOWS = "sample-app/workflows"


def _facts_with_workflows():
    """Helper: parse manifests AND pipelines, like 'ingest' does."""
    return parse.extract_facts(parse.load_resources(MANIFESTS), parse.load_workflows(WORKFLOWS))


def test_image_repo_strips_tag_not_port():
    assert parse.image_repo("ghcr.io/example-shop/order-service:1.0.0") == "ghcr.io/example-shop/order-service"
    assert parse.image_repo("localhost:5000/cart") == "localhost:5000/cart"  # ':5000' is a port, keep it
    assert parse.image_repo("redis@sha256:abc") == "redis"  # digest removed


def test_reusable_pipeline_builds_the_deployed_image():
    # cartservice.yml passes 'image:' to the shared workflow; the Deployment runs tag v0.10.7.
    builds = _edges(_facts_with_workflows(), "BUILDS")
    assert ("cartservice", "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/cartservice:v0.10.7") in builds


def test_legacy_pipeline_found_via_docker_build_command():
    # adservice.yml has no build action, only 'docker build -t ...' in a run step.
    builds = _edges(_facts_with_workflows(), "BUILDS")
    assert any(src == "adservice" for src, _ in builds)


def test_reuses_and_uses_action_edges():
    facts = _facts_with_workflows()
    assert ("order-service", "_build-and-push") in _edges(facts, "REUSES")
    assert ("pdf-renderer", "actions/checkout@v3") in _edges(facts, "USES_ACTION")


def test_missing_workflow_folder_is_fine():
    assert parse.load_workflows("no/such/folder") == {}
