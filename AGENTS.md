# AGENTS.md: answering "what breaks if I change X?" with the Blast Radius graph

This file is for AI coding agents (Claude Code, Codex, Cursor, Gemini CLI, ...).
It explains how to reach the graph, what is in it, and which Cypher answers which question.

## Connect

The graph is a **Relate** database in one file: `data/blast-radius.rl`.
It describes 46 Kubernetes workloads (Deployments, StatefulSets, a DaemonSet, CronJobs), their
Secrets, ConfigMaps, Ingresses and owning teams, the Azure Key Vault secrets they mount through
the Secrets Store CSI driver (SecretProviderClass),
and the GitHub Actions pipelines that build them.

**Option 1: MCP (preferred).** `.mcp.json` in the repo root starts Relate's MCP server:
```
relate serve --mcp stdio --database data/blast-radius.rl --read-only
```
Tools: `get_schema` (labels, properties, relationship types) and `read_cypher`
(argument `statement`, optional `parameters`). The server is **read-only**: writes are refused.
Install the CLI first: https://relatedb.ai/docs/get-started/install.md

**Option 2: the project CLI**, which returns a ready-made report as JSON:
```
python -m blast_radius --json impact secret/postgres-orders-credentials
python -m blast_radius --json impact workflow/_build-and-push
python -m blast_radius --json impact vaultsecret/shop-prod-kv/kafka-client-password
python -m blast_radius --json missing
```
Target kinds: `secret`, `configmap`, `workload` (or `deployment`, `statefulset`, `daemonset`, `cronjob`, `job`),
`service`, `serviceaccount`, `image`, `workflow`, `action`, `secretproviderclass` (or `spc`),
`vaultsecret` (or `kv`; name = `<vault>/<object>`).

Never edit `data/blast-radius.rl` directly. To rebuild it from the YAML, run
`python -m blast_radius ingest` (this needs the person's go-ahead, because it overwrites the file).

## The graph model

Nodes (label: key properties):
| Label | Identified by | Notes |
|---|---|---|
| `Workload` | `name`, `namespace` | anything that runs pods. `kind` = `Deployment`, `StatefulSet`, `DaemonSet`, `CronJob` or `Job`. Also `replicas`, `schedule` (CronJobs) |
| `Service` | `name`, `namespace` | `missing: true` if called but not deployed |
| `Secret`, `ConfigMap`, `ServiceAccount`, `Ingress` | `name`, `namespace` | |
| `Image` | `name` (full ref with tag) | `repo` = name without tag. `deployed: false` if only a pipeline builds it |
| `Team` | `name` | from the `team` label |
| `Workflow` | `name` = file name without `.yml` | `title` = the workflow's display name. `_build-and-push` is the shared one |
| `Action` | `name` = `owner/action@version` | e.g. `actions/checkout@v3` (each version is its own node) |
| `SecretProviderClass` | `name`, `namespace` | Secrets Store CSI driver config. `provider` (e.g. `azure`), `vault` |
| `VaultSecret` | `name` = `<vault>/<object>` | a secret in an external vault, e.g. `shop-prod-kv/kafka-client-password`. `vault`, `object` |

All sample resources are in namespace `default`.

Relationships (arrows point this way):
```
(Team)-[:OWNS]->(Workload)
(Workload)-[:USES {via, env}]->(Secret | ConfigMap)
(Workload)-[:USES {via: 'csi'}]->(SecretProviderClass)   pod mounts the vault secrets as files
(SecretProviderClass)-[:FETCHES]->(VaultSecret)
(SecretProviderClass)-[:SYNCS]->(Secret)      the driver copies the value into this K8s Secret
(Workload)-[:RUNS {container}]->(Image)
(Workload)-[:RUNS_AS]->(ServiceAccount)
(Workload)-[:CALLS {env}]->(Service)
(Service)-[:SELECTS]->(Workload)
(Ingress)-[:ROUTES_TO {host, path}]->(Service)
(Workload)-[:DEPENDS_ON]->(Workload)          derived: A CALLS a Service that SELECTS B
(Workflow)-[:BUILDS]->(Image)
(Workflow)-[:REUSES]->(Workflow)              a job calls a reusable workflow
(Workflow)-[:USES_ACTION]->(Action)
```

**Direction matters.** `(a)-[:DEPENDS_ON]->(b)` means *a calls b*. If **b** breaks, **a** feels it.
So the services hit by a change to `b` are found by walking DEPENDS_ON arrows **backwards**:
`(up)-[:DEPENDS_ON*1..10]->(b)`.

## How to answer an impact question

Report these five things, in this order:
1. **Directly affected** services (they read the thing, or run the image).
2. **Upstream callers** with their distance in hops.
3. **Public entry points**: Ingress hosts that reach any affected service.
4. **Teams to notify**: owners of all affected services.
5. **Pipelines** that build the directly affected services (to ship a fix).

Show the Cypher you ran. Say clearly if the target was not found (check the name with a
`STARTS WITH` or `CONTAINS` query before concluding it does not exist).

## Query cookbook

Each block below is tested by `tests/test_agents_doc.py`. Replace the quoted names to reuse them.

Who reads a Secret (same shape for a ConfigMap). Includes CronJobs, e.g. the nightly backup:
```cypher
MATCH (:Secret {name: 'postgres-orders-credentials', namespace: 'default'})<-[u:USES]-(d:Workload)
RETURN d.name AS workload, d.kind AS kind, u.via AS via, u.env AS env_var ORDER BY workload
```

Everyone who feels a Secret change, with distance (0 = reads it directly):
```cypher
MATCH (:Secret {name: 'postgres-orders-credentials', namespace: 'default'})<-[:USES]-(d:Workload)
MATCH p = (up:Workload)-[:DEPENDS_ON*0..10]->(d)
RETURN up.name AS service, min(length(p)) AS hops ORDER BY hops, service
```

Public URLs and teams reached by that change:
```cypher
MATCH (:Secret {name: 'postgres-orders-credentials', namespace: 'default'})<-[:USES]-(d:Workload)
MATCH (up:Workload)-[:DEPENDS_ON*0..10]->(d)
MATCH (i:Ingress)-[r:ROUTES_TO]->(:Service)-[:SELECTS]->(up)
RETURN DISTINCT r.host AS host, up.name AS entry_service ORDER BY host
```
```cypher
MATCH (:Secret {name: 'postgres-orders-credentials', namespace: 'default'})<-[:USES]-(d:Workload)
MATCH (up:Workload)-[:DEPENDS_ON*0..10]->(d)
MATCH (t:Team)-[:OWNS]->(up)
RETURN t.name AS team, collect(DISTINCT up.name) AS services ORDER BY team
```

What a service depends on (the other direction: what can break **it**):
```cypher
MATCH p = (:Workload {name: 'checkoutservice', namespace: 'default'})-[:DEPENDS_ON*1..10]->(dep:Workload)
RETURN dep.name AS dependency, min(length(p)) AS hops ORDER BY hops, dependency
```

Services hit by a change to a shared CI workflow (also covers pipelines that reuse it):
```cypher
MATCH (:Workflow {name: '_build-and-push'})<-[:REUSES*0..5]-(w:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-(d:Workload)
RETURN w.name AS pipeline, collect(DISTINCT d.name) AS services ORDER BY pipeline
```

Which pipelines use which version of an action:
```cypher
MATCH (w:Workflow)-[:USES_ACTION]->(a:Action)
WHERE a.name STARTS WITH 'actions/checkout@'
RETURN a.name AS version, collect(w.name) AS pipelines ORDER BY version
```

Which pipeline builds a service, and services nobody builds:
```cypher
MATCH (d:Workload {name: 'order-service'})-[:RUNS]->(i:Image)<-[:BUILDS]-(w:Workflow)
RETURN w.name AS pipeline, i.name AS image
```
```cypher
MATCH (d:Workload)-[:RUNS]->(i:Image)
OPTIONAL MATCH (w:Workflow)-[:BUILDS]->(i)
WITH d, i, count(w) AS builders
WHERE builders = 0
RETURN d.name AS service, i.name AS image ORDER BY service
```

Scheduled jobs and what they touch (easy to forget when changing a database):
```cypher
MATCH (j:Workload {kind: 'CronJob'})-[:USES|CALLS]->(x)
RETURN j.name AS job, j.schedule AS schedule, collect(DISTINCT x.name) AS uses ORDER BY job
```

Services that are called but not deployed:
```cypher
MATCH (d:Workload)-[c:CALLS]->(s:Service {missing: true})
RETURN s.name AS missing_service, d.name AS caller, c.env AS env_var ORDER BY missing_service
```

Riskiest single points of failure (most workloads depend on them):
```cypher
MATCH (up:Workload)-[:DEPENDS_ON*1..10]->(d:Workload)
RETURN d.name AS service, count(DISTINCT up) AS dependents ORDER BY dependents DESC, service LIMIT 10
```

Rotating a secret in Azure Key Vault: every pod that must restart, whether it mounts the files
(`csi`) or reads the synced Kubernetes Secret (`env`). Asking only about the Kubernetes Secret
misses pods that read the mounted files, such as `search-indexer` here.
```cypher
MATCH (:VaultSecret {name: 'shop-prod-kv/kafka-client-password'})<-[:FETCHES]-(spc:SecretProviderClass)
MATCH (spc)-[:SYNCS*0..1]->(x)<-[u:USES]-(w:Workload)
RETURN w.name AS workload, w.kind AS kind, collect(DISTINCT u.via) AS reads_it_via ORDER BY workload
```

Secrets shared by the most services:
```cypher
MATCH (s:Secret)<-[:USES]-(d:Workload)
RETURN s.name AS secret, count(DISTINCT d) AS services ORDER BY services DESC, secret
```

## How calls are detected
A `CALLS` edge comes from an env var whose name ends in `_ADDR`, `_ADDRESS`, `_URL`, `_URI`,
`_HOST` or `_ENDPOINT` and whose value names an in-cluster Service: `cartservice:7070`,
`postgres://app@postgres-orders:5432/app`, `http://otel-collector:4317`, or a bare name for `*_HOST`.
External hosts (`api.stripe.com`), IPs and `localhost` are ignored. Cross-namespace addresses
(`svc.other-ns.svc.cluster.local`) are read as the short name in the caller's namespace.

## Cypher notes for this engine
- Use `$parameters` for values (`read_cypher` takes them in `parameters`). Labels and relationship
  types cannot be parameters.
- Variable-length paths: `*1..10` (1 to 10 hops). `*0..10` also includes the start node itself.
- Keep path bounds (`..10`, `..5`): unbounded `*` can be slow on dense graphs.
