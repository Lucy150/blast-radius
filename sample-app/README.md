# Sample app

The example data the graph is built from.

| Path | What it is |
|---|---|
| `manifests/<service>/` | Google's **Online Boutique** demo shop: 12 microservices, one folder each (`adservice/`, `cartservice/`, `frontend/`, ...). Inside: `deployment.yaml`, `service.yaml`, `serviceaccount.yaml` (some services lack one, e.g. `loadgenerator` has no Service). Split from [GoogleCloudPlatform/microservices-demo](https://github.com/GoogleCloudPlatform/microservices-demo) `release/kubernetes-manifests.yaml`, Apache License 2.0 (see `LICENSE-online-boutique`). |
| `manifests/shared/` | Written for this project: two Secrets (`secrets.yaml`), one ConfigMap (`configmap.yaml`) and one Ingress (`ingress.yaml`), so the graph has more to reason about. Secret values are fake. |
| `manifests/<platform service>/`, `manifests/platform-shared/` | Written for this project (generated, see below): 32 more services that make the sample look like a real production platform. 7 are shared infrastructure on public images (`postgres-orders`, `postgres-users`, `kafka`, `redis-session`, `elasticsearch`, `clickhouse`, `otel-collector`). 25 are first-party apps (`api-gateway`, `order-service`, `auth-service`, `admin-portal`, ...) owned by 12 teams. Also 7 Secrets (fake values), 2 ConfigMaps and 2 Ingresses (`api`, `admin`). |
| `workflows/` | Written for this project (generated): one GitHub Actions pipeline per first-party service (35) plus the shared `_build-and-push.yml` that most of them reuse. 4 pipelines use an older "legacy" style (inline `docker build`, `actions/checkout@v3`). |
| `generate_platform.py` | Writes the two rows above from small tables. Edit a table, then run `python sample-app/generate_platform.py`. It never touches the Online Boutique folders. |

The workflows are in `sample-app/workflows/` instead of `.github/workflows/` on purpose:
GitHub runs every file in `.github/workflows/`, and these are examples, not real pipelines
for this repository. In a real repo, point `ingest --workflows` at `.github/workflows`.

The loader reads every `.yaml`/`.yml` file under `manifests/`, including subfolders, so the
folder layout is only for humans: the graph is the same however the files are arranged.

## Changes made to the Online Boutique file
The Apache 2.0 license asks us to say what we changed:
- `cartservice` and `redis-cart` read `REDIS_PASSWORD` from Secret `redis-cart-auth`
- `paymentservice` reads `PAYMENT_API_KEY` from Secret `payment-gateway-key`
- `frontend`, `checkoutservice` and `currencyservice` load ConfigMap `shop-settings` with `envFrom`
- every Deployment got a `team` label (team-storefront, team-checkout, team-catalog, team-qa)
- the file was re-formatted by a YAML library, so spacing and comments differ from the original
- the single file was split into one folder per service, one file per kind
- `checkoutservice` calls `order-service` (`ORDER_SERVICE_ADDR`) and `frontend` calls `auth-service`
  (`AUTH_SERVICE_ADDR`), which connects the shop to the generated platform services

## Something interesting already in the data
`frontend` has `SHOPPING_ASSISTANT_SERVICE_ADDR=shoppingassistantservice:80`, but no such
Service is deployed. `python -m blast_radius missing` finds this. The platform adds more
planted findings:
- `notification-service` calls `sms-gateway`, which is not deployed (found by `missing`).
- `warehouse-service` shares the orders database with `order-service`, so rotating
  `postgres-orders-credentials` reaches logistics too.
- `search-indexer` has no pipeline: `impact deployment/search-indexer` shows nobody builds it.
- Every first-party app sends traces to `otel-collector`: `impact deployment/otel-collector`
  lists 28 upstream callers (25 that call it directly, 3 more through them).
