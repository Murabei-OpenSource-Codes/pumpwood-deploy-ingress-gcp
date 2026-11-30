# pumpwood-deploy-ingress-gcp

Satellite deploy package for **Pumpwood GKE Gateway ingress** on
Kubernetes. It generates Gateway API manifests for a regional external
managed load balancer with TLS termination, optional **Cloud Armor**
client IP allow/deny lists, and HTTP-to-HTTPS redirect — then hands them
to
[`pumpwood-deploy`](https://github.com/Murabei-OpenSource-Codes/pumpwood-deploy)
for apply.

Developed by [Murabei Data Science](https://murabei.com). BSD-3-Clause.

## Objective and motivation

Satellite Python package that renders GKE Gateway API manifests and
optional ``gcloud`` helpers so Pumpwood stacks get a regional external
HTTPS entrypoint on Google Cloud with a RESTRICTED SSL policy and
regional Cloud Armor on the backend Service.

### Why this exists

Pumpwood needs TLS at the Google L7 load balancer without
``ManagedCertificate`` (unsupported by the GKE Gateway controller).
Certificate Manager plus Gateway API covers TLS termination and
HTTP-to-HTTPS redirect while NGINX still handles CORS and headers.
A RESTRICTED SSL policy disables weak ciphers such as 3DES on
client-to-load-balancer traffic. Cloud Armor enforces CIDR allow and
deny lists before traffic reaches NGINX (evaluation at the Google L7
load balancer, not inside the cluster).

### How it is used

Platform engineers add ``IngressGCPGateway`` to a
``DeployPumpWood`` project after ``ApiGatewayNoCertificate``. One-time
GCP setup uses ``create_infrastructure`` and ``check_infrastructure``;
manifests apply with the rest of the deploy bundle.

### Scope

Owns Gateway, HTTPRoute, ``GCPGatewayPolicy``, ``GCPBackendPolicy``
(Cloud Armor), and ``HealthCheckPolicy`` templates plus Certificate
Manager, SSL policy, and regional Cloud Armor bootstrap scripts. Kong,
RabbitMQ, and NGINX gateway images live in sibling ``pumpwood-deploy*``
packages.

<p align="center" width="60%">
  <img src="static_doc/sitelogo-horizontal.png" /> <br>

  <a href="https://en.wikipedia.org/wiki/Cecropia">
    Pumpwood is a native Brazilian tree
  </a> with a symbiotic relation to ants (Murabei)
</p>

---

## What it deploys

| Class | Role |
|-------|------|
| `IngressGCPGateway` | GKE regional Gateway ingress with Certificate Manager TLS, RESTRICTED SSL policy, and Cloud Armor IP filtering |

### Manifests produced

**`IngressGCPGateway`** — 1 deploy object:

| Manifest | Kubernetes resources |
|----------|----------------------|
| `ingress_gcp_gateway__gateway` | Gateway `ingress-gcp-gateway`, `GCPGatewayPolicy`, HTTPRoutes for redirect and app traffic, `HealthCheckPolicy`, `GCPBackendPolicy` (Cloud Armor on `target_service`) |

TLS terminates at the GKE L7 regional external managed load balancer
using a regional Certificate Manager certificate referenced via
``networking.gke.io/cert-manager-certs``. A ``GCPGatewayPolicy``
attaches the project SSL policy ``gateway-ssl-policy-restricted``.
HTTP requests are redirected to HTTPS by an HTTPRoute filter.
``GCPBackendPolicy`` attaches a per-host regional security policy to the
Kubernetes Service behind the Gateway (default ``apigateway-nginx``).

```mermaid
flowchart LR
    Client[Client] --> GW[GKE Gateway / TLS]
    GW --> Armor[Cloud Armor]
    Armor --> NGINX[apigateway-nginx]
    NGINX --> Kong[load-balancer :8000]
    Kong --> MS[Microservices]
```

The Gateway routes HTTPS traffic to the NGINX service deployed by
``ApiGatewayNoCertificate``. NGINX adds CORS and security headers;
Kong routes traffic to auth, datalake, and other Pumpwood services.

---

## Prerequisites

This package does **not** stand alone. Deploy it **after**
``StandardMicroservices`` (Kong, RabbitMQ, storage) and
``ApiGatewayNoCertificate`` so the ``apigateway-nginx`` Service
exists:

| Upstream | Default target | Port |
|----------|----------------|------|
| NGINX gateway | `apigateway-nginx` | `80` |
| Kong proxy | `load-balancer` | `8000` |
| Kong health | `load-balancer` | `8001` |

On GCP you also need:

- A **reserved regional external IP** whose name matches
  ``public_ip_name`` (``NamedAddress`` on the Gateway)
- DNS ``A`` record pointing ``server_name`` to that IP
- A **regional Certificate Manager certificate** in the same project
  and region (create with ``IngressGCPGateway.create_infrastructure``)
- A **regional RESTRICTED SSL policy**
  ``gateway-ssl-policy-restricted`` (created by
  ``create_infrastructure``; attached via ``GCPGatewayPolicy``)
- A **regional managed proxy subnet** on the VPC (created by
  ``create_infrastructure``)
- **Gateway API** enabled on the GKE cluster (``--gateway-api=standard``,
  also handled by ``create_infrastructure``)
- **Regional Cloud Armor** policy for ``server_name`` (created by
  ``create_infrastructure``; referenced from ``GCPBackendPolicy``)

The GKE Gateway controller does **not** support ``ManagedCertificate``.
Use Certificate Manager instead.

Pair with
[`pumpwood-deploy-ingress-api-gateway`](https://github.com/Murabei-OpenSource-Codes/pumpwood-deploy-ingress-api-gateway)
(``ApiGatewayNoCertificate``) targeting service ``apigateway-nginx``
on port 80.

---

## Installation

```bash
pip install pumpwood-deploy-ingress-gcp
```

Requires ``pumpwood-deploy`` (declared as a dependency).

---

## Quick start

### Step 1 — GCP infrastructure (one-time)

Run before the first Gateway deploy. The certificate script prints a
DNS authorization CNAME — add it at your DNS provider and wait for
propagation before applying the Gateway.

```python
from pumpwood_deploy_ingress_gcp import IngressGCPGateway

# Omit dns_authorization_name and certificate_name to get per-host
# defaults: gateway-dns-auth--{slug} and
# gateway-certificate--{slug} (slug = slugified server_name).
# Also creates SSL policy gateway-ssl-policy-restricted and a regional
# Cloud Armor policy gateway-armor-policy--{slugified server_name}.
IngressGCPGateway.create_infrastructure(
    region="southamerica-east1",
    project_id="my-gcp-project",
    server_name="app.example.com",
    cluster_name="my-gke-cluster",
    # Optional IP firewall (see "Client IP firewall" below):
    firewall_allow_ips=["0.0.0.0/0"],
    firewall_deny_ips=[],
)

IngressGCPGateway.check_infrastructure(
    region="southamerica-east1",
    project_id="my-gcp-project",
    server_name="app.example.com",
)
```

Repeat ``check_infrastructure`` until the certificate state is
``ACTIVE``. Output order: SSL policy, certificate, Cloud Armor policy
and rule table.

### Step 2 — Deploy NGINX gateway and Gateway ingress

```python
import os
from dotenv import load_dotenv
from pumpwood_deploy.deploy import DeployPumpWood
from pumpwood_deploy_api_gateway import ApiGatewayNoCertificate
from pumpwood_deploy_ingress_gcp import IngressGCPGateway

load_dotenv()

deploy = DeployPumpWood(...)

deploy.add_microservice(
    ApiGatewayNoCertificate(
        version=os.getenv("API_GATEWAY"),
        repository="my-registry.example.com/",
        health_check_url="health-check/pumpwood-auth-app/",
    ))

deploy.add_microservice(
    IngressGCPGateway(
        server_name="app.example.com",
        public_ip_name="pumpwood-gateway-ip",
        target_service="apigateway-nginx",
        # Omit to use gateway-certificate--{slugified server_name}.
        # Or set explicitly to match create_infrastructure:
        certificate_name="gateway-certificate--app-example-com",
        health_check_path="/health-check/pumpwood-auth-app/",
    ))

deploy.create_deploy_files()
deploy.deploy_microservices()
```

### Environment variables

```bash
API_GATEWAY=1.2.0    # pumpwood-nginx-without-ssl (no TLS on NGINX)
```

If the rendered manifest matches the cluster, ``kubectl apply`` produces
no changes — safe for rolling image updates.

---

## Client IP firewall (Cloud Armor)

Cloud Armor runs on the **regional external managed load balancer**. It
filters client IPs before requests reach the NGINX Service. Kubernetes
manifests only **link** the policy; CIDR rules are created and updated
with ``gcloud`` during ``create_infrastructure``.

### Deploy flow

| Step | What happens |
|------|----------------|
| 1. ``create_infrastructure`` | Creates policy ``gateway-armor-policy--{slugified server_name}`` in the same region as the Gateway, then reconciles IP rules. |
| 2. ``create_deployment_file`` / ``deploy`` | Applies ``GCPBackendPolicy`` so the Gateway backend Service uses that policy name. |
| 3. IP list change | Re-run ``create_infrastructure`` with new ``firewall_*`` lists (rules are replaced; immutable platform rule at priority ``2147483647`` is left untouched). |

Slugification uses ``python-slugify`` on ``server_name`` (same convention
as certificate names).

### Rule evaluation order

Lower priority numbers run first. The package provisions:

| Priority band | Action | Purpose |
|---------------|--------|---------|
| 100 (+) | allow | Google load balancer health checks (``35.191.0.0/16``, ``130.211.0.0/22``) |
| 1000 (+) | deny-403 | ``firewall_deny_ips`` (each CIDR list may span multiple rules) |
| 2000 (+) | allow | ``firewall_allow_ips`` |
| 10000 | deny-403 | Default deny ``*`` (everything not matched above) |

Deny is evaluated **before** allow, so a CIDR on both lists is denied.
More than **10 CIDRs** in one list are split into multiple rules (GCP
limit); priorities increment within each band.

### Common patterns

**Open internet, block a few abusive IPs** (default posture):

```python
IngressGCPGateway.create_infrastructure(
    region="southamerica-east1",
    project_id="my-gcp-project",
    server_name="app.example.com",
    cluster_name="my-gke-cluster",
    firewall_allow_ips=["0.0.0.0/0"],
    firewall_deny_ips=["198.51.100.0/24"],
)
```

**Corporate allowlist only** — omit ``0.0.0.0/0``; unmatched clients hit
the default deny at priority 10000:

```python
firewall_allow_ips=[
    "203.0.113.0/24",
    "198.51.100.10/32",
],
firewall_deny_ips=[],
```

Large allowlists (dozens of office/VPN CIDRs) are supported; the
package splits them into chunks of 10 per Cloud Armor rule automatically.

### Infrastructure API (firewall)

Firewall lists are **only** arguments to
``IngressGCPGateway.create_infrastructure``. They are not constructor
fields. Omitting both uses ``DEFAULT_FIREWALL_ALLOW_IPS`` (``0.0.0.0/0``)
and an empty deny list.

``check_infrastructure`` describes the regional policy and prints a rule
table (priorities, actions, descriptions) after certificate checks.

Implementation detail: helpers live in ``AuxCloudArmor`` (same package,
``aux/cloud_armor``); callers typically use ``IngressGCPGateway`` only.

---

## Configuration reference

### `IngressGCPGateway` (instance)

| Parameter | Required | Default | Description |
|-----------|----------|---------|-------------|
| `server_name` | Yes | — | DNS hostname for Gateway HTTPRoutes |
| `public_ip_name` | Yes | — | GCP reserved external IP name (`NamedAddress`) |
| `target_service` | No | `apigateway-nginx` | Kubernetes Service for HTTPS routing |
| `certificate_name` | No | `gateway-certificate--{slugified server_name}` | Regional Certificate Manager cert name |
| `health_check_path` | No | `/health-check/pumpwood-auth-app/` | Gateway health check request path |

Class constant ``SSL_POLICY_NAME`` =
``gateway-ssl-policy-restricted`` (used by manifests and
infrastructure scripts; not a constructor argument).

Class constant ``DEFAULT_FIREWALL_ALLOW_IPS`` = ``("0.0.0.0/0",)`` (used
when ``firewall_allow_ips`` is omitted on ``create_infrastructure``).

### `IngressGCPGateway.create_infrastructure` (classmethod)

Creates proxy subnet, enables Gateway API, creates the RESTRICTED
SSL policy, provisions the Certificate Manager certificate, then
creates or reconciles the regional Cloud Armor policy and IP rules.

| Parameter | Required | Default | Description |
|-----------|----------|---------|-------------|
| `region` | Yes | — | GCP region for Gateway and certificate |
| `project_id` | Yes | — | GCP project ID |
| `server_name` | Yes | — | DNS hostname for certificate authorization |
| `cluster_name` | Yes | — | GKE cluster to enable Gateway API on |
| `network_name` | No | `default` | VPC network for the proxy subnet |
| `dns_authorization_name` | No | `gateway-dns-auth--{slugified server_name}` | Certificate Manager DNS auth name |
| `certificate_name` | No | `gateway-certificate--{slugified server_name}` | Regional certificate name to create |
| `firewall_allow_ips` | No | `0.0.0.0/0` (via ``DEFAULT_FIREWALL_ALLOW_IPS``) | CIDRs allowed after deny rules |
| `firewall_deny_ips` | No | `[]` | CIDRs denied before allow rules |

### `IngressGCPGateway.check_infrastructure` (classmethod)

Describes the SSL policy, the Certificate Manager certificate, then the
Cloud Armor policy and rules.

| Parameter | Required | Default | Description |
|-----------|----------|---------|-------------|
| `region` | Yes | — | GCP region of the certificate |
| `project_id` | Yes | — | GCP project ID |
| `server_name` | Yes | — | Hostname used to derive the default certificate name |
| `certificate_name` | No | `gateway-certificate--{slugified server_name}` | Certificate to describe |

---

## Health check

The Gateway ``HealthCheckPolicy`` probes the target Service on port 80.
The default path is:

```
GET /health-check/pumpwood-auth-app/
```

Use the same path on ``ApiGatewayNoCertificate`` so NGINX and the
load balancer agree on readiness. Auth is the usual canary because it
is deployed early in most Pumpwood stacks.

---

## Choosing ingress on GCP

| Scenario | Recommended stack |
|----------|-------------------|
| GKE with regional external LB and Google-managed TLS | `ApiGatewayNoCertificate` + `IngressGCPGateway` |
| On-cluster TLS with Let's Encrypt | `ApiGatewayCertbot` (api-gateway package) |
| Operator-managed TLS certificate (Gandi, etc.) | `ApiGatewayServerCertificate` (api-gateway package) |
| AWS with ACM on ALB | `ApiGatewayNoCertificate` + `IngressALB` (aws package) |

---

## Related packages

| Package | Role |
|---------|------|
| [`pumpwood-deploy`](https://github.com/Murabei-OpenSource-Codes/pumpwood-deploy) | Orchestrator, Kong, RabbitMQ, storage |
| [`pumpwood-deploy-ingress-api-gateway`](https://github.com/Murabei-OpenSource-Codes/pumpwood-deploy-ingress-api-gateway) | NGINX API gateway (pair with `ApiGatewayNoCertificate`) |
| [`pumpwood-deploy-auth`](https://github.com/Murabei-OpenSource-Codes/pumpwood-deploy-auth) | Auth microservice (health-check default) |

Full platform documentation:
[Murabei Open Source — pumpwood-deploy](https://murabei-opensource-codes.github.io/pumpwood-deploy/).

---

## Development

```bash
pip install -e ../pumpwood-deploy
pip install -e .

ruff check src/
```

---

## License

BSD-3-Clause — see [LICENSE](LICENSE).
