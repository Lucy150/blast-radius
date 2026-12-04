# Blast Radius 💥

**"If I change this, what breaks?"** Blast Radius reads Kubernetes manifests, builds a graph
of how everything connects, and answers impact questions by following the connections.

Built for the [Relate by Neo4j Hackathon](https://relate.devpost.com/).

### 🎬 [Watch the demo video (1:25)](https://www.youtube.com/watch?v=BBQy5e-Ul4A)

### ▶ [Try it in your browser, no install](https://lucy150.github.io/blast-radius/)
Pick a change (rotate a database password, edit the shared CI workflow, retire an old
GitHub Action) and watch the impact spread across 46 workloads, their public URLs, teams
and pipelines. Each answer shows the exact Cypher query Relate ran.

[![Blast Radius showcase: rotating a database password reaches 13 services and 3 public URLs](docs/screenshot.png)](https://lucy150.github.io/blast-radius/)

## The problem
Someone rotates a Secret on a Friday evening. The service that reads it restarts, and so do
the three services that call it. Nobody knew they were connected. The answer was in the YAML,
but spread across dozens of files.

It is harder still when the secret lives in **Azure Key Vault** and reaches pods through the
Secrets Store CSI driver (a `SecretProviderClass`). Pods only pick up the new value when they
restart, and some read the synced Kubernetes Secret while others read the mounted file. Miss one
restart and that service keeps the old password. Blast Radius follows both paths, from the vault
secret to every pod that needs a restart.

The same happens in CI: someone edits the shared build workflow, or GitHub retires an old
action version, and thirty pipelines break at once. Blast Radius puts the pipelines in the
same graph, so one question covers both: *which running services, public URLs, teams and
pipelines does this change reach?*

## Why a graph?
Impact questions are **paths**, and the paths have two awkward properties:

- **They cross many kinds of things.** "GitHub retires `actions/checkout@v3`: who can't ship, and
  which public sites are behind them?" walks through six kinds of resources:
  `Action <- (reusable) Workflow <- Workflow -> Image <- Workload <- Workload <- Service <- Ingress`,
  plus a seventh, the `Team` owners. The graph has 12 node labels and 13 relationship types.
- **They have no fixed length.** A pipeline may call a reusable workflow that calls another one,
  and a service may be called by a service that is called by the frontend. In the sample data,
  `loadgenerator` never reads the orders database password, but it is 3 service calls
  away from a service that does.

In Cypher, both are one pattern. `*0..5` and `*0..6` mean "follow this arrow any number of
times, up to 5 or 6":
```cypher
MATCH (w:Workflow)-[:REUSES*0..5]->(:Workflow)-[:USES_ACTION]->(:Action {name: 'actions/checkout@v3'})
MATCH (w)-[:BUILDS]->(:Image)<-[:RUNS]-(hit:Workload)
MATCH (front:Workload)-[:DEPENDS_ON*0..6]->(hit)
MATCH (ing:Ingress)-[:ROUTES_TO]->(:Service)-[:SELECTS]->(front)
RETURN DISTINCT ing.name, collect(DISTINCT hit.name)
```
In SQL this would be recursive joins across about a dozen tables, and a script would need new
code for every new question. With a graph, a **new question is just a new pattern**. That is why
an AI agent can answer questions nobody wrote code for: the query above is a shortened version of
one Claude wrote itself through the Relate MCP server (see the demo video).

## How it works
```
Kubernetes YAML  ->  parse.py  ->  nodes + edges  ->  graph.py  ->  data/blast-radius.rl (Relate)
GitHub Actions  ---^                                                     |
                                                                         |
                     queries.py (Cypher)  <-------------------------------+
                          |                                              |
            CLI · JSON · showcase page              relate serve --mcp (read-only) -> AI agents
```

### The graph model
| From | Relationship | To | Comes from |
|---|---|---|---|
| Team | `OWNS` | Workload | `team` label |
| Workload | `RUNS` | Image | `containers[].image` |
| Workload | `RUNS_AS` | ServiceAccount | `serviceAccountName` |
| Workload | `USES` | Secret / ConfigMap | `env.valueFrom`, `envFrom`, `volumes` |
| Workload | `CALLS` | Service | env vars ending in `_ADDR`, `_URL`, `_URI`, `_HOST`, `_ENDPOINT` whose value names an in-cluster Service (`cart:7070`, `postgres://app@postgres-orders:5432/db`, `http://otel-collector:4317`) |
| Service | `SELECTS` | Workload | Service selector matches pod labels |
| Ingress | `ROUTES_TO` | Service | Ingress rules |
| Workload | `USES` (`via: csi`) | SecretProviderClass | CSI volume `volumeAttributes.secretProviderClass` |
| SecretProviderClass | `FETCHES` | VaultSecret | `parameters.objects` (Azure Key Vault, AWS) or `parameters.secrets` (GCP) |
| SecretProviderClass | `SYNCS` | Secret | `secretObjects` (the driver creates that Secret) |
| Workload | `DEPENDS_ON` | Workload | derived: `CALLS` + `SELECTS` |
| Workflow | `BUILDS` | Image | `docker/build-push-action` tags, `docker build -t` in `run:`, or `with: image:` passed to a reusable workflow. Matched to workloads by image repository (tag ignored) |
| | | | **Workload** = Deployment, StatefulSet, DaemonSet, CronJob or Job (the real kind is in the `kind` property) |
| Workflow | `REUSES` | Workflow | a job with `uses: ./.github/workflows/<file>.yml` |
| Workflow | `USES_ACTION` | Action | a step with `uses: owner/action@version` |

## Relate mode: single file, embedded + MCP server
The graph is stored in **one file, `data/blast-radius.rl`**. Blast Radius turns the YAML in a Git repo
into a graph, so the graph behaves like a build artifact: it is committed next to the manifests it
describes, needs no database server on a laptop or in CI, and is rebuilt in seconds. Also:
- judges (and teammates) can download one file and inspect it,
- the impact commands open it **read-only**, so querying can never change it,
- `ingest` rebuilds it from the YAML, so it always matches the manifests.

The same file is used two ways:
- **Embedded** (Python package `relate-db`): `ingest` writes it, and the CLI and showcase page query it.
- **MCP server** (Relate CLI): `relate serve --mcp stdio --database data/blast-radius.rl --read-only`
  gives AI agents the graph as context. They get `get_schema` and `read_cypher`, and no write tool.

Tests use `:memory:` mode so they never touch the real file.

## Ask the graph from an AI agent
1. Install the Relate CLI ([instructions](https://relatedb.ai/docs/get-started/install.md)):
   `irm https://relatedb.ai/install.ps1 | iex` on Windows, `curl -sSfL https://relatedb.ai/install.sh | bash` on macOS/Linux.
2. Open this repo in Claude Code (or Cursor, Codex, Gemini CLI). `.mcp.json` registers the
   read-only Relate server. Approve it when asked.
3. Ask in plain English, for example:
   - *"Read AGENTS.md. Is it safe to rotate postgres-orders-credentials on a Friday? Who do I warn?"*
   - *"Which services would go down if otel-collector fails, and which of them are public?"*
   - *"Which pipelines still use old action versions, and what do they ship?"*

The agent writes its own Cypher against the graph. [AGENTS.md](AGENTS.md) gives it the graph
model and a tested query cookbook (`tests/test_agents_doc.py` runs every example).

## Setup
Requires Python 3.10+.

**Windows (PowerShell)**
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run
```bash
python -m blast_radius demo                                   # build the graph + example reports
python -m blast_radius impact secret/redis-cart-auth          # one report
python -m blast_radius impact secret/postgres-orders-credentials  # shared DB -> 3 public URLs
python -m blast_radius impact workflow/_build-and-push        # shared CI workflow -> 32 workloads
python -m blast_radius impact statefulset/kafka               # any kind works: deployment/, statefulset/, cronjob/ ...
python -m blast_radius impact action/actions/checkout@v3      # who still pins an old action?
python -m blast_radius impact vaultsecret/shop-prod-kv/kafka-client-password  # rotate an Azure Key Vault secret
python -m blast_radius --json impact configmap/platform-config  # JSON for scripts / agents
python -m blast_radius missing                                # Services called but not deployed
python -m blast_radius stats
python -m blast_radius site                                   # write the showcase page docs/index.html
pytest                                                        # run the tests
```

## Where the data lives
- Input: `sample-app/manifests/` (Kubernetes) and `sample-app/workflows/` (GitHub Actions); see `sample-app/README.md` for sources and changes.
  Point at your own repo with `ingest --manifests <k8s folder> --workflows .github/workflows`.
- Graph: `data/blast-radius.rl`
- Showcase page: `docs/index.html`, generated from the graph by `python -m blast_radius site` and
  served by GitHub Pages. It holds a pre-computed impact report for every Secret, ConfigMap,
  Workload, Workflow and Action, so it works without a server.

### Helm charts
Blast Radius reads plain Kubernetes YAML. For a Helm chart, render it first, then ingest the output:
```bash
helm template my-release ./charts/my-app -f values-prod.yaml --output-dir rendered/
python -m blast_radius ingest --manifests rendered/ --workflows .github/workflows
```
Kustomize works the same way: `kubectl kustomize overlays/prod > rendered/all.yaml`.

### Rebuilding while an agent is connected
The MCP server keeps `data/blast-radius.rl` open, and on Windows that blocks `ingest` from rewriting
it. Disable the `relate` server (Claude Code: `/mcp`), run `ingest`, then enable it again.

## Limitations
- **Namespaces**: calls are resolved inside the caller's namespace. An address like
  `orders-api.orders.svc.cluster.local` is read as `orders-api` in the caller's own namespace.
- **Calls are found in env vars only**: addresses inside ConfigMap files or app config are not parsed.
- **Workload names** must be unique per namespace across kinds (a Deployment and a StatefulSet with
  the same name would be merged into one node).
- **SecretProviderClass**: vault object names are read from `parameters.objects` (Azure Key Vault,
  AWS) or `parameters.secrets` (GCP); the sample is tested with the Azure format. The report lists
  every pod that reads the secret, but it cannot tell whether an app reloads a changed file by
  itself, so treat the list as "restart these".
- **Workflows**: the image a reusable workflow builds must be passed as `with: image:`; other inputs
  and `${{ }}` expressions are not evaluated.

## Credits and tools used
- [Relate](https://relatedb.ai) (Apache 2.0) - embedded Cypher graph database, Python package `relate-db`
- Sample data: Google's [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) (Apache 2.0), modified
- PyYAML, rich, pytest
- AI assistance: Claude and Claude Code (Anthropic). Claude Code wrote most of the code, tests and docs
  with me reviewing and directing each change; it also took the screenshots in `docs/media/`.
- Demo video: rendered from real command output and a real Claude + Relate MCP run, with
  [Pillow](https://python-pillow.org) and [FFmpeg](https://ffmpeg.org). The voiceover is AI-generated
  (Microsoft Edge neural voice via the open-source [edge-tts](https://github.com/rany2/edge-tts));
  the narration script was written by Claude Code.

## License
MIT - see `LICENSE`.
