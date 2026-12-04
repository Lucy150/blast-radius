# Sample app

The example data the graph is built from.

| Path | What it is |
|---|---|
| `manifests/<service>/` | Google's **Online Boutique** demo shop: 12 microservices, one folder each (`adservice/`, `cartservice/`, `frontend/`, ...). Inside: `deployment.yaml`, `service.yaml`, `serviceaccount.yaml` (some services lack one, e.g. `loadgenerator` has no Service). Split from [GoogleCloudPlatform/microservices-demo](https://github.com/GoogleCloudPlatform/microservices-demo) `release/kubernetes-manifests.yaml`, Apache License 2.0 (see `LICENSE-online-boutique`). |
| `manifests/shared/` | Written for this project: two Secrets (`secrets.yaml`), one ConfigMap (`configmap.yaml`) and one Ingress (`ingress.yaml`), so the graph has more to reason about. Secret values are fake. |
| `manifests/<platform service>/`, `manifests/platform-shared/` | Written for this project (generated, see below): 34 more workloads that make the sample look like a real production platform. 8 are shared infrastructure on public images: Postgres, Kafka, Elasticsearch and ClickHouse as **StatefulSets**, `otel-collector` as a **DaemonSet**, `redis-session`, and the `db-backup` **CronJob**. 26 are first-party apps (`api-gateway`, `order-service`, `auth-service`, `admin-portal`, ... and the `nightly-report` CronJob) owned by 12 teams. Apps write addresses in several real-world styles: `ORDER_SERVICE_ADDR=order-service:8080`, `POSTGRES_ORDERS_URL=postgres://app@postgres-orders:5432/app`, `REDIS_SESSION_HOST=redis-session`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317`. Also 6 Secrets (fake values), 2 ConfigMaps, 2 Ingresses (`api`, `admin`) and a **SecretProviderClass** (`kafka-credentials-kv`) that fetches the Kafka password from Azure Key Vault `shop-prod-kv` (fake tenant ID) and syncs it to the `kafka-credentials` Secret. Kafka users mount it; `search-indexer` reads the mounted file only. |
| `workflows/` | Written for this project (generated): one GitHub Actions pipeline per first-party service (36) plus the shared `_build-and-push.yml` that most of them reuse. 4 pipelines use an older "legacy" style (inline `docker build`, `actions/checkout@v3`). |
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
- Every first-party app sends traces to `otel-collector`: `impact daemonset/otel-collector`
  lists 29 upstream callers.
- The `db-backup` CronJob reads `postgres-orders-credentials`: rotating the password breaks the
  02:00 backup, which nobody would notice until the next morning.
