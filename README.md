# Blast Radius 💥

**"If I change this, what breaks?"** Blast Radius reads Kubernetes manifests, builds a graph
of how everything connects, and answers impact questions by following the connections.

Built for the [Relate by Neo4j Hackathon](https://relate.devpost.com/). *(Draft README - to be finished before submission.)*

### ▶ [Try it in your browser, no install](https://lucy150.github.io/blast-radius/)
Pick a change (rotate a database password, edit the shared CI workflow, retire an old
GitHub Action) and watch the impact spread across 44 services, their public URLs, teams
and pipelines. Each answer shows the exact Cypher query Relate ran.

[![Blast Radius showcase: rotating a database password reaches 13 services and 3 public URLs](docs/screenshot.png)](https://lucy150.github.io/blast-radius/)

## The problem
Someone rotates a Secret on a Friday evening. The service that reads it restarts, and so do
the three services that call it. Nobody knew they were connected. The answer was in the YAML,
but spread across dozens of files.

The same happens in CI: someone edits the shared build workflow, or GitHub retires an old
action version, and thirty pipelines break at once. Blast Radius puts the pipelines in the
same graph, so one question covers both: *which running services, public URLs, teams and
pipelines does this change reach?*

## How it works
```
Kubernetes YAML  ->  parse.py  ->  nodes + edges  ->  graph.py  ->  data/blast-radius.rl (Relate)
GitHub Actions  ---^                                                     |
                                                                         |
                                       queries.py (Cypher)  <------------+
                                            |
                                  CLI today, AI agent over MCP next
```

### The graph model
| From | Relationship | To | Comes from |
|---|---|---|---|
| Team | `OWNS` | Deployment | `team` label |
| Deployment | `RUNS` | Image | `containers[].image` |
| Deployment | `RUNS_AS` | ServiceAccount | `serviceAccountName` |
| Deployment | `USES` | Secret / ConfigMap | `env.valueFrom`, `envFrom`, `volumes` |
| Deployment | `CALLS` | Service | env vars ending in `_ADDR` (`host:port`) |
| Service | `SELECTS` | Deployment | Service selector matches pod labels |
| Ingress | `ROUTES_TO` | Service | Ingress rules |
| Deployment | `DEPENDS_ON` | Deployment | derived: `CALLS` + `SELECTS` |
| Workflow | `BUILDS` | Image | `docker/build-push-action` tags, `docker build -t` in `run:`, or `with: image:` passed to a reusable workflow. Matched to Deployments by image repository (tag ignored) |
| Workflow | `REUSES` | Workflow | a job with `uses: ./.github/workflows/<file>.yml` |
| Workflow | `USES_ACTION` | Action | a step with `uses: owner/action@version` |

## Relate mode: single file
The graph is stored in **one file, `data/blast-radius.rl`**, because:
- judges (and teammates) can download one file and inspect it,
- the impact commands open it **read-only**, so querying can never change it,
- `ingest` rebuilds it from the YAML, so it always matches the manifests.

Tests use `:memory:` mode so they never touch the real file.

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
python -m blast_radius impact workflow/_build-and-push        # shared CI workflow -> 31 services
python -m blast_radius impact action/actions/checkout@v3      # who still pins an old action?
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
  Deployment, Workflow and Action, so it works without a server.

## Credits and tools used
- [Relate](https://relatedb.ai) (Apache 2.0) - embedded Cypher graph database, Python package `relate-db`
- Sample data: Google's [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) (Apache 2.0), modified
- PyYAML, rich, pytest
- AI assistance: the starter code was generated by Claude (Anthropic); later work is mine unless marked. Full breakdown in [AI_USAGE.md](AI_USAGE.md)

## License
MIT - see `LICENSE`.
