# Sample app

The example data the graph is built from.

| Path | What it is |
|---|---|
| `manifests/<service>/` | Google's **Online Boutique** demo shop: 12 microservices, one folder each (`adservice/`, `cartservice/`, `frontend/`, ...). Inside: `deployment.yaml`, `service.yaml`, `serviceaccount.yaml` (some services lack one, e.g. `loadgenerator` has no Service). Split from [GoogleCloudPlatform/microservices-demo](https://github.com/GoogleCloudPlatform/microservices-demo) `release/kubernetes-manifests.yaml`, Apache License 2.0 (see `LICENSE-online-boutique`). |
| `manifests/shared/` | Written for this project: two Secrets (`secrets.yaml`), one ConfigMap (`configmap.yaml`) and one Ingress (`ingress.yaml`), so the graph has more to reason about. Secret values are fake. |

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

## Something interesting already in the data
`frontend` has `SHOPPING_ASSISTANT_SERVICE_ADDR=shoppingassistantservice:80`, but no such
Service is deployed. `python -m blast_radius missing` finds this.
