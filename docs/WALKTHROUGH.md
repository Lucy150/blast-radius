# Walkthrough: every file and every line, explained

Read this top to bottom once, with the code open beside it in VS Code.
The code files also have a comment on almost every line. This guide explains
the *ideas* behind them and the parts that are hard to read alone.

---

## 1. The big picture

```
sample-app/manifests/*.yaml        (Kubernetes YAML: the input)
sample-app/workflows/*.yml         (GitHub Actions pipelines: optional input)
        │  parse.load_resources()   reads manifest files -> Python dicts
        │  parse.load_workflows()   reads workflow files -> {name: dict}
        │  parse.extract_facts()    dicts -> Nodes + Edges ("facts")
        ▼
graph.load_facts()                  writes facts into Relate with Cypher
        ▼
data/blast-radius.rl                (the graph, one file)
        ▼
queries.impact()                    Cypher questions -> Python dict
        ▼
cli.py                              prints a tree, or JSON with --json
```

Each step is in its own file so you can test and change it on its own.

### Graph words you need
- **Node**: a thing. Here: a Workload (Deployment, StatefulSet, DaemonSet, CronJob or Job), Service, Secret, ConfigMap, ServiceAccount, Ingress, Image, Team, Workflow (a CI pipeline file) or Action (a GitHub Action at one version, e.g. `actions/checkout@v4`).
- **Label**: the node's type, written `:Workload`.
- **Relationship** (edge): an arrow between two nodes with a type, written `-[:USES]->`.
- **Property**: a key/value stored on a node or relationship, e.g. `name: "cartservice"`.
- **Cypher**: the query language. You draw the pattern you want with ASCII art:
  `(w:Workload)-[:USES]->(s:Secret)` means "a workload w that USES a Secret s".

### Why a graph?
"What breaks if I rotate this Secret?" really means:
Secret ← used by a workload ← selected by Service ← called by other workloads ← … ← Ingress.
That is a chain of hops. A graph database follows hops directly. A list or table would need
a join for every hop.

---

## 2. Project files (root folder)

| File | Purpose |
|---|---|
| `README.md` | What judges read first: problem, graph model, Relate mode, setup, run, credits. |
| `CLAUDE.md` | Context for Claude Code (VS Code reads it at the start of every session). |
| `requirements.txt` | Python packages, pinned to exact versions so everyone gets the same thing. `pip install -r requirements.txt` installs them. |
| `pyproject.toml` | Project settings. The `[tool.pytest.ini_options]` part tells pytest to look in `tests/` and lets tests import `blast_radius`. |
| `.gitignore` | Files Git ignores: `.venv/`, caches. In this file, comments must be on their own line. `data/blast-radius.rl` is deliberately **not** ignored. |
| `LICENSE` | MIT. You can change it (Apache-2.0 is also encouraged). |
| `data/blast-radius.rl` | Created by `ingest`. Commit it for the judges. |
| `docs/index.html` | The showcase web page, created by `python -m blast_radius site`. GitHub Pages serves it. Don't edit it by hand: edit `blast_radius/site_template.html` and re-run `site`. |
| `docs/screenshot.png` | Picture of the page, shown at the top of the README. |
| `docs/media/` | 3:2 screenshots for the Devpost image gallery (page scenarios, Cypher, risks, CLI). Taken with headless Edge from `docs/index.html`; retake them if the data changes. Also `blast-radius-demo.mp4`: the demo video (a captioned replay of real `impact` runs and a Claude + Relate MCP question, with an AI voiceover). Re-make it if the data changes. |
| `.mcp.json` | Tells MCP clients (Claude Code, Cursor, ...) to start `relate serve --mcp stdio --database data/blast-radius.rl --read-only`. MCP = Model Context Protocol, a standard way for AI tools to call outside tools. The server offers `get_schema` and `read_cypher`. `--read-only` means there is no write tool at all. |
| `AGENTS.md` | Instructions for AI agents: how to connect, the graph model, which way the arrows point, and a cookbook of Cypher queries. `tests/test_agents_doc.py` runs every query in it, so the examples can't silently go stale. |

---

## 3. `blast_radius/__init__.py` and `__main__.py`

- A folder with `__init__.py` is a **package**: Python can `import blast_radius`.
  Ours holds only a docstring and `__version__`.
- `__main__.py` runs when you type `python -m blast_radius`. It imports `main` from
  `cli.py` and calls it. That's why every command starts with `python -m blast_radius`.

---

## 4. `blast_radius/parse.py`: YAML → facts

### Data classes (top of the file)
`@dataclass` writes the boring `__init__` for you. `Node("Secret", "redis-cart-auth", "default")`
creates an object with `.label`, `.name`, `.namespace`, `.props`.
`field(default_factory=dict)` gives each object its **own** empty dict. A plain `= {}`
default would be shared by every object, which is a classic Python bug.

- `Node`: one thing in the graph.
- `Edge`: one arrow: source label/name → `rel` → target label/name, plus `props`
  (e.g. which env var created the link).
- `Facts`: a bag holding `nodes` and `edges`.

### `load_resources(manifest_dir)`
1. `Path(manifest_dir).rglob("*.yaml")` finds the YAML files. `rglob` means "recursive glob": it also
   looks inside subfolders, so `manifests/cartservice/deployment.yaml` is found. `sorted` gives the same
   order on every machine.
2. `yaml.safe_load_all(text)` splits on `---` and turns each document into a dict.
   "safe" means it will not run code hidden in the YAML.
3. It keeps only dicts that have a `kind` (real Kubernetes objects).

### Small helpers
- `_ns(obj)`: namespace, or `"default"` if missing. Note the chained `.get(...)`: it never crashes on missing keys.
- `_name(obj)`: `metadata.name`.
- `_pod_template(workload)`: where the pods are described. Deployments, StatefulSets, DaemonSets
  and Jobs keep it at `spec.template`. A CronJob creates Jobs, so its template is one level deeper,
  at `spec.jobTemplate.spec.template`.
- `_containers(workload)`: init containers + containers of that pod template.
- `_parse_host_port(value, bare_ok=False)` finds the Service name inside an address, step by step:
  1. give up on empty values and `$(VAR)` references;
  2. drop `scheme://` (remembering there was one), then `user:password@`, then `/path?query`;
  3. drop `:port`. With no port and no scheme it is not an address, unless `bare_ok` (used for `*_HOST` vars);
  4. a dotted name counts only if it has a `.svc` part (`cart.default.svc.cluster.local`).
     `api.stripe.com` and `10.0.0.5` are outside the cluster, so they return `None`;
  5. keep the first part, and reject `localhost` and anything that isn't a valid Kubernetes name
     (`K8S_NAME` regular expression).
  Examples: `postgres://app@postgres-orders:5432/app` → `postgres-orders`; `http://otel-collector:4317` → `otel-collector`.

### `extract_facts(resources)`: the heart of the parser
**Pass 1** first builds `services`, a dict keyed by `(namespace, name)`, so we can tell
whether an address points at a real Service.

Then it loops over every object and branches on `kind`:

| kind | What we add |
|---|---|
| Secret, ConfigMap, ServiceAccount | just a node |
| Service | a node with its `type` |
| Ingress | a node, plus `ROUTES_TO` edges from `spec.rules[].http.paths[].backend.service.name` |
| SecretProviderClass | a node (`provider`, `vault`), a `VaultSecret` node + `FETCHES` edge per vault object, and a `Secret` node + `SYNCS` edge per `secretObjects` entry |
| Deployment, StatefulSet, DaemonSet, CronJob, Job (`WORKLOAD_KINDS`) | a `Workload` node with `kind` (plus `replicas`, or `schedule` for CronJobs), plus: `Team -OWNS->` (from the `team` label), `RUNS_AS` (serviceAccountName), `USES` (volumes, `envFrom`, `env.valueFrom`; a CSI volume with `volumeAttributes.secretProviderClass` gives `USES {via: 'csi'}` to that SecretProviderClass), `RUNS` (image), `CALLS` (address env vars, see below) |

Why one `Workload` label instead of five? Every impact question ("who reads this Secret?",
"who calls this?") is the same for all kinds. One label keeps every query one pattern. The
real kind is still there in the `kind` property, e.g. `MATCH (w:Workload {kind: 'CronJob'})`.

The **CALLS** rule is the clever bit. Online Boutique wires services together with env vars
like `CART_SERVICE_ADDR: "cartservice:7070"`. Real apps also use `DATABASE_URL`, `REDIS_HOST` or
`OTEL_EXPORTER_OTLP_ENDPOINT`. So if the name ends in one of `CALL_SUFFIXES` (`_ADDR`, `_ADDRESS`,
`_URL`, `_URI`, `_HOST`, `_ENDPOINT`) and `_parse_host_port` finds a Service name in the value,
the workload calls that Service. `name.endswith(CALL_SUFFIXES)` works because `endswith`
accepts a tuple. If that Service does not exist,
we still create it with `missing: True`. That is a real risk worth reporting.

**SecretProviderClass** (the Secrets Store CSI driver, e.g. Azure Key Vault) gets its own branch.
It describes which vault secrets a pod receives when it mounts the class as a CSI volume. Three things
come out of it:
- `_vault_objects(params)` reads the list of vault secrets. Providers store that list as **YAML text
  inside YAML** (`parameters.objects`), so we `yaml.safe_load` it a second time. Azure wraps it in
  `array:` and writes each entry as yet another small YAML text (the `- |` lines), so each string entry
  is loaded once more. AWS writes a plain list. GCP calls it `secrets` and uses `resourceName`. Broken
  text returns `[]` instead of stopping the whole ingest.
- Each object becomes a `VaultSecret` node named `<vault>/<object>` (e.g. `shop-prod-kv/kafka-client-password`).
  It has no namespace, because the vault is outside the cluster.
- `secretObjects` tells the driver to copy values into a normal Kubernetes Secret. That Secret has no
  YAML anywhere (the driver creates it at runtime), so the parser creates its `Secret` node here, with
  `synced_by` set to the class name.

Why this matters: pods only receive a new vault value when they restart. Some pods read the synced
Secret as an env var, others read the mounted file. Asking "who reads the Kubernetes Secret?" misses the
second group. Starting from the `VaultSecret` finds both.

**Pass 2** connects Services to workloads. A Service selects a workload when
**every** `key: value` in the Service's `spec.selector` appears in the labels of the workload's
pod template (`_pod_template(w)["metadata"]["labels"]`). That's what `all(pod_labels.get(k) == v for k, v in selector.items())`
checks. This is exactly how Kubernetes decides which pods get a Service's traffic.

The same node can be added twice (e.g. the same Image used by two workloads). That's fine:
`graph.py` uses `MERGE`, which never creates duplicates.

### CI workflows: `load_workflows`, `image_repo`, pass 3
- `load_workflows(folder)` reads each `*.yml` directly in the folder (GitHub ignores subfolders
  of `.github/workflows`, so we do too) and keeps those with a `jobs:` key. The workflow's
  name in the graph is the file name without `.yml`. A missing folder returns `{}`, so
  workflows are optional.
- `image_repo("ghcr.io/shop/cart:1.0.0")` → `"ghcr.io/shop/cart"`. Why: a pipeline pushes a new
  tag on every commit (`:${{ github.sha }}`), while the Deployment pins `:1.0.0`. They only
  agree on the **repository**. The function cuts at the last `:` only if it comes after the
  last `/`, so the port in `localhost:5000/cart` is kept. Every Image node now stores `repo`.
- **Pass 3** (`_extract_workflow_facts`) runs after passes 1 and 2 because it needs the Image
  nodes. For each workflow:
  - a job with `uses:` calls a **reusable workflow**: add `REUSES`. If it passes `with: image:`,
    this workflow is the one that builds that image.
  - each step with `uses:` adds an `Action` node and `USES_ACTION`. The version is part of the
    name, so `actions/checkout@v3` and `@v4` are different nodes.
  - images come from `docker/build-push-action`'s `tags`, or from `docker build -t <image>` inside
    `run:` (found with the regular expression `DOCKER_BUILD_TAG`). Values that are only a
    `${{ ... }}` expression are skipped: we can't know them without running the workflow.
  - `BUILDS` goes to every Image with the same repo. If no Deployment runs that repo, an Image
    node with `deployed: false` is created: a pipeline nobody deploys from.
- YAML gotcha: PyYAML reads an unquoted `on:` key as the boolean `True` (YAML 1.1 rule). We never
  read `on`, so it doesn't matter here, but it's why the generated files say `'on':`.

---

## 5. `blast_radius/graph.py`: facts → Relate

### Opening the database
`relate.connect("data/blast-radius.rl")` opens or creates the **single-file** store.
`read_only=True` refuses writes (used by the query commands). `":memory:"` keeps it in
RAM only (used by tests). `close()` saves (checkpoints) the file.

### Why `ALLOWED_LABELS` / `_check`?
Cypher lets you pass **values** as parameters (`$name`), but **not** labels or relationship
types. So those go into the query text with an f-string. To keep that safe, `_check`
only allows names from a fixed list.

### `load_facts(conn, facts)`, step by step
1. `MATCH (n) DETACH DELETE n`: find every node and delete it with its relationships,
   so each ingest starts clean.
2. **Nodes**: grouped by label, then one query per label:
   ```cypher
   UNWIND $rows AS row                                    -- loop over the list we pass in
   MERGE (n:Secret {name: row.name, namespace: row.namespace})  -- find it or create it
   SET n += row.props                                     -- copy extra properties onto it
   ```
   `MERGE` = "match this pattern, or create it if it isn't there".
   `+=` adds or updates properties without removing other ones.
   Images, Teams, Workflows and Actions match on `name` only (`GLOBAL_LABELS`), because they
   aren't in a Kubernetes namespace.
3. **Edges**: grouped by (source label, type, target label):
   ```cypher
   UNWIND $rows AS row
   MATCH (a:Workload {name: row.src, namespace: row.namespace})
   MATCH (b:Secret {name: row.dst, namespace: row.namespace})
   MERGE (a)-[r:USES]->(b)
   SET r += row.props
   ```
4. **Derived `DEPENDS_ON`**:
   ```cypher
   MATCH (a:Workload)-[:CALLS]->(:Service)-[:SELECTS]->(b:Workload)
   WHERE a <> b
   MERGE (a)-[:DEPENDS_ON]->(b)
   ```
   "If a calls a Service that selects b, then a depends on b." This shortcut lets queries
   follow long chains with `-[:DEPENDS_ON*1..10]->`. `(:Service)` has no variable because
   we don't need to refer to it again.

### `stats(conn)`
`labels(n)[0]` gives a node's first label. `count(*)` counts rows per group.
`type(r)` gives a relationship's type.

---

## 6. `blast_radius/queries.py`: the questions

### `parse_target("secret/redis-cart-auth")`
Splits on the **first** `/` only (`split("/", 1)`), because image names contain `/`.
`KIND_ALIASES` lets you type `svc`, `cm`, `deploy`, `sa`, `spc` (SecretProviderClass) and `kv` (VaultSecret).
A vault secret name contains a `/` itself (`kv/shop-prod-kv/kafka-client-password`); splitting on the first `/` keeps it whole.

### `directly_affected`
Builds a pattern from `DIRECT_PATTERNS`. For a Secret:
```cypher
MATCH (t:Secret {name: $name, namespace: $ns})<-[:USES]-(w:Workload)
RETURN DISTINCT d.name AS name ORDER BY name
```
The arrow `<-[:USES]-` points left, because the workload uses the Secret.
`DISTINCT` removes duplicates (a workload may use the Secret twice).

For a **Workflow** the pattern is longer:
```cypher
MATCH (t:Workflow {name: $name})<-[:REUSES*0..5]-(:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-(w:Workload)
```
Read it right to left: workloads that run an Image that some Workflow builds, where that
Workflow reuses the target through **0 to 5** `REUSES` hops. `*0..5` allows **zero** hops, and
then the middle `(:Workflow)` is the target itself. So one pattern covers both "this pipeline
builds it" and "a pipeline that reuses this shared workflow builds it". For an **Action**, the
pattern starts with `<-[:USES_ACTION]-(:Workflow)` and continues the same way.

For a **SecretProviderClass** the same trick makes one step optional:
```cypher
MATCH (t:SecretProviderClass {name: $name, namespace: $ns})-[:SYNCS*0..1]->()<-[:USES]-(w:Workload)
```
With **0** `SYNCS` hops, the empty `()` is the class itself, so this finds pods that mount it.
With **1** hop, `()` is the synced Secret, so this finds pods that read that Secret. A **VaultSecret**
target puts `<-[:FETCHES]-(:SecretProviderClass)` in front, so it finds every class that fetches the
vault secret, then the same two kinds of pods.

### `upstream_callers`: variable-length paths
```cypher
MATCH p = (up:Workload)-[:DEPENDS_ON*1..10]->(w:Workload)
WHERE d.name IN $names AND d.namespace = $ns AND NOT up.name IN $names
RETURN up.name AS name, min(length(p)) AS hops
```
- `*1..10` = follow 1 to 10 `DEPENDS_ON` hops.
- `p = ...` names the whole path. `length(p)` counts its hops.
- `min(...)` keeps the shortest distance when there are several routes.
- `NOT up.name IN $names` skips workloads already counted as directly affected.

### `public_entry_points`
`(i:Ingress)-[r:ROUTES_TO]->(s:Service)-[:SELECTS]->(w:Workload)`: is anything affected
reachable from the internet? `r.host` reads a property stored on the relationship.

### `owning_teams`
`collect(d.name)` gathers names into a list per team, a bit like SQL `GROUP BY`.

### `build_pipelines`
`(wf:Workflow)-[:BUILDS]->(:Image)<-[:RUNS]-(w:Workload)`: the pipelines that build the
directly affected workloads, i.e. the ones you run to ship a fix. `collect(DISTINCT w.name)`
gathers the names per workflow without repeats. A workload on a public image (postgres)
has none.

### `impact(conn, target)`
Calls the functions above and returns one dict. The CLI prints this dict,
and later the AI agent can use it too.

### `missing_dependencies`
`{missing: true}` inside the pattern matches only Services flagged by the parser.

---

## 7. `blast_radius/cli.py`: the commands

- **argparse** turns `python -m blast_radius impact secret/x -n prod` into an object with
  `args.command`, `args.target`, `args.namespace`.
  `set_defaults(func=cmd_impact)` stores which function to run, and `main()` calls `args.func(args)`.
- `--json` (before the command) switches every command to machine-readable output.
- `rich.tree.Tree` draws the report. Text like `[red]...[/red]` is rich's colour markup.
- `try / except / finally` in `cmd_impact`: on a bad target, print the error and exit with code 2.
  `finally` closes the database either way.
- `sys.exit(2)`: a non-zero exit code tells scripts and CI that something failed.
- `ingest` and `demo` take `--workflows <folder>` (default `sample-app/workflows`). For a real
  repo use `--workflows .github/workflows`.
- `cmd_demo` runs ingest, then four example reports (a small Secret, a shared database Secret,
  the shared build workflow, an old action version), then the missing check.

---

## 7b. `blast_radius/site.py` + `site_template.html`: the showcase page

Judges won't all clone and run the project, so we give them a web page. GitHub Pages only
serves static files: it can't run Python or open the `.rl` file. So `site.py` asks the
graph every question **in advance** and saves the answers inside the page.

- `build_data(conn)`:
  1. finds every Secret, ConfigMap, VaultSecret, SecretProviderClass, Workload, Workflow and Action
     (`WHERE labels(n)[0] IN $labels`);
  2. runs `queries.impact()` for each one, the **same function** the CLI uses, and stores the
     Cypher text from `queries.direct_query()` so the page can show what ran;
  3. exports all `DEPENDS_ON` arrows (to draw the diagram) and team owners (for hover text);
  4. computes two findings: `unbuilt_images` and `outdated_actions`.
- `unbuilt_images` introduces **`OPTIONAL MATCH`**: like `MATCH`, but if nothing matches the row
  is kept with `w = null` (SQL's LEFT JOIN). `count(w)` is then 0 for images no workflow builds.
  "Ours" means the image's registry is one our pipelines push to, so `postgres:16.4` is not flagged.
- `outdated_actions` groups `owner/action@vN` by name and reports versions below the highest one in use.
- `render(data)` turns the dict into JSON and puts it where the template says
  `/*__BLAST_DATA__*/null`. `.replace("</", "<\/")` stops a name containing `</script>` from
  ending the script early.
- `queries.direct_query()` and `queries.UPSTREAM_QUERY` were pulled out of their functions so the
  page displays exactly the text that runs. The functions behave the same as before.

The template is one HTML file with CSS and plain JavaScript (no libraries):
- `renderStatic()` fills in the numbers, scenario buttons, dropdown, findings and run commands.
- `select(key)` shows one report: headline, number cards, team/pipeline/URL lists and the Cypher.
  It also sets the URL to `#secret/...`, so you can share a link to one scenario.
- `drawRipple(r)` draws the diagram in SVG: one column for the change, one for directly affected
  services, one per hop of callers, one for public URLs. Lines are drawn between neighbouring
  columns using the `DEPENDS_ON` data. Clicking a service selects `deployment/<name>`.
- Colours are CSS variables, with a dark set under `prefers-color-scheme: dark`.

## 8. Tests (`tests/`)

Run `pytest` (or use the beaker icon in VS Code).
- `test_parse.py` tests the parser alone. No database needed.
- `test_impact.py` uses a **fixture** (`@pytest.fixture def conn`). It builds the graph
  (manifests + workflows) in `":memory:"`, `yield`s it to the tests, then closes it.
  `scope="module"` means it is built **once per file**, not once per test. That is safe because
  the tests only read the graph.
- `assert` fails the test if the condition is false.
- `pytest.raises(ValueError)` passes only if the code inside raises that error.
- `test_site.py` checks the page builder: every scenario exists in the graph, the findings are
  right, and the JSON baked into the page is valid.

---

## 9. Sample data (`sample-app/`)

See `sample-app/README.md`. In short: Google's Online Boutique (12 services), lightly
modified to use two Secrets and a ConfigMap and to carry `team` labels, split into one folder
per service (`manifests/cartservice/deployment.yaml`, ...), plus `manifests/shared/`
with the Secrets, ConfigMap and an Ingress. The data already hides a surprise:
`frontend` calls a `shoppingassistantservice` that isn't deployed.

On top of that, `generate_platform.py` adds 34 platform workloads (Postgres/Kafka/Elasticsearch/
ClickHouse StatefulSets, an OpenTelemetry DaemonSet, backup and report CronJobs, auth, orders,
logistics, data, an admin portal), their Secrets/ConfigMaps/Ingresses, and a GitHub
Actions pipeline per first-party service in `sample-app/workflows/`. The script is a list of
tables (`INFRA`, `APPS`, `BOUTIQUE_PIPELINES`) plus small functions that turn one row into a
workload (`workload()` builds a Deployment, StatefulSet, DaemonSet or CronJob)/Service/ServiceAccount
dict or a workflow dict. `call_env()` writes addresses in four real-world styles (`_ADDR`, `_URL`
with `user@`, bare `_HOST`, `_ENDPOINT`). `write_workload()` deletes the old file when a kind
changes (e.g. `deployment.yaml` → `statefulset.yaml`). `yaml.safe_dump` writes the dicts as YAML.
The Kafka password lives in Azure Key Vault: `SECRET_PROVIDER_CLASSES` writes
`manifests/platform-shared/secretproviderclasses.yaml`, and `csi_classes()` adds the CSI volume to every
workload that reads the synced `kafka-credentials` Secret (the driver only creates it while a pod
mounts the class). `search-indexer` mounts the files without reading the Secret: it replays the
"missed one service during a password rotation" incident.
`checkoutservice → order-service` and `frontend → auth-service` were added by hand to join
the two halves, so a database change can reach the public shop.

---

## 10. What to try first

1. Create the virtual env and install (see README).
2. `python -m blast_radius demo`
3. `python -m blast_radius impact secret/redis-cart-auth`. Can you trace the answer by hand
   in the YAML? That's the best way to check you understand the graph.
4. `pytest`
5. Change something in the YAML (e.g. make `emailservice` read the `shop-settings` ConfigMap),
   re-run `ingest`, and watch the impact report change.
