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
    assert {"Deployment", "StatefulSet", "DaemonSet", "CronJob", "Service", "Secret", "ConfigMap", "Ingress"} <= kinds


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


# ---- Workload kinds and address styles ----


def test_every_workload_kind_becomes_a_workload_node():
    kinds = {n.name: n.props["kind"] for n in _facts().nodes if n.label == "Workload"}
    assert kinds["cartservice"] == "Deployment"
    assert kinds["postgres-orders"] == "StatefulSet"
    assert kinds["otel-collector"] == "DaemonSet"
    assert kinds["db-backup"] == "CronJob"


def test_cronjob_pod_template_is_read():
    # A CronJob's containers sit under spec.jobTemplate.spec.template: the backup job must still be seen.
    facts = _facts()
    assert ("db-backup", "postgres-orders-credentials") in _edges(facts, "USES")
    assert ("db-backup", "postgres-orders") in _edges(facts, "CALLS")


def test_service_selects_a_statefulset():
    assert ("kafka", "kafka") in _edges(_facts(), "SELECTS")


def test_url_host_and_endpoint_vars_are_calls():
    calls = _edges(_facts(), "CALLS")
    assert ("order-service", "postgres-orders") in calls  # POSTGRES_ORDERS_URL=postgres://app@postgres-orders:5432/app
    assert ("auth-service", "redis-session") in calls  # REDIS_SESSION_HOST=redis-session
    assert ("order-service", "otel-collector") in calls  # OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317


def test_parse_host_port_real_world_values():
    p = parse._parse_host_port
    assert p("postgres://app:secret@postgres-orders:5432/app?sslmode=require") == "postgres-orders"
    assert p("http://order-service/api/v1") == "order-service"  # scheme, no port
    assert p("cart.default.svc.cluster.local:7070") == "cart"
    assert p("redis-session") is None  # bare name without a port: not an address...
    assert p("redis-session", bare_ok=True) == "redis-session"  # ...unless the var is a *_HOST
    assert p("https://api.stripe.com/v1") is None  # outside the cluster
    assert p("10.0.0.5:5432") is None  # an IP address, not a Service
    assert p("localhost:6379") is None  # the same pod
    assert p("$(DB_HOST):5432") is None  # a reference to another env var


# ---- Secrets Store CSI driver (SecretProviderClass, e.g. Azure Key Vault) ----


def test_secret_provider_class_fetches_and_syncs():
    facts = _facts()
    # The class reads one Key Vault secret and copies it into the Kubernetes Secret kafka-credentials.
    assert ("kafka-credentials-kv", "shop-prod-kv/kafka-client-password") in _edges(facts, "FETCHES")
    assert ("kafka-credentials-kv", "kafka-credentials") in _edges(facts, "SYNCS")
    # The synced Secret has no YAML of its own, but it must still be a node.
    assert any(n.label == "Secret" and n.name == "kafka-credentials" for n in facts.nodes)


def test_csi_volume_is_a_use_of_the_class():
    uses = [e for e in _facts().edges if e.rel == "USES" and e.dst_label == "SecretProviderClass"]
    # search-indexer only mounts the vault files; it never reads the synced Secret.
    assert any(e.src_name == "search-indexer" and e.props["via"] == "csi" for e in uses)


def test_vault_objects_in_each_provider_format():
    v = parse._vault_objects
    azure = {"objects": "array:\n  - |\n    objectName: db-password\n    objectType: secret\n"}
    aws = {"objects": "- objectName: db-password\n  objectType: secretsmanager\n"}
    gcp = {"secrets": "- resourceName: projects/p/secrets/db-password/versions/latest\n  path: db.txt\n"}
    assert v(azure) == ["db-password"]
    assert v(aws) == ["db-password"]
    assert v(gcp) == ["projects/p/secrets/db-password/versions/latest"]
    assert v({"objects": "not: [valid"}) == []  # broken YAML is skipped, not a crash
