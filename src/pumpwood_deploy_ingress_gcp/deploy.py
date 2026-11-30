"""Kubernetes deployment manifests for GKE Gateway ingress.

This module builds GKE Gateway API manifests for Pumpwood stacks on a
regional external managed load balancer. TLS termination uses a regional
Certificate Manager certificate referenced via
``networking.gke.io/cert-manager-certs``. A regional RESTRICTED SSL
policy is attached via ``GCPGatewayPolicy`` to disable weak ciphers
such as 3DES (Sweet32 / CVE-2016-2183). Optional client IP allow and
deny lists use regional Cloud Armor referenced from ``GCPBackendPolicy``.
HTTP-to-HTTPS redirect is handled by the HTTPRoute.

Create a regional Google-managed Certificate Manager certificate in
GCP before deploy (DNS authorization + CNAME; see UAT
``create_certificates.bash``). Gateway controller does not support
ManagedCertificate.

Manifests are registered with ``DeployPumpWood.add_microservice`` from
``pumpwood-deploy``.
"""
import subprocess
from importlib import resources
from slugify import slugify

# Local imports
from pumpwood_deploy.abc import BasePumpwoodDeployMicroservice
from pumpwood_deploy.type import PumpwoodDeploy, PumpwoodDeployDeployment
from pumpwood_deploy_ingress_gcp.aux.cloud_armor import AuxCloudArmor


def _run_bash_script(script: str) -> None:
    """Run a bash script string and raise on failure.

    Args:
        script (str):
            Bash script body to execute.

    Returns:
        None:
            Always returns None when the script succeeds.

    Raises:
        subprocess.CalledProcessError:
            If bash exits with a non-zero status.
    """
    subprocess.run(
        ['/bin/bash', '-'],
        input=script,
        text=True,
        check=True)


deploy__gateway = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/deploy__gateway.yml')\
    .read_text(encoding='utf-8')
infrastructure__create_certificate = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/bash__create_certificate-manager.bash')\
    .read_text(encoding='utf-8')
infrastructure__check_certificate = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/bash__check_certificate-manager.bash')\
    .read_text(encoding='utf-8')
infrastructure__create_proxy_subnet = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/bash__create_proxy-subnet.bash')\
    .read_text(encoding='utf-8')
infrastructure__allow_gateway_k8s_api = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/bash__allow_gateway_k8s_api.bash')\
    .read_text(encoding='utf-8')
infrastructure__create_ssl_policy = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/bash__create_ssl-policy.bash')\
    .read_text(encoding='utf-8')
infrastructure__check_ssl_policy = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/bash__check_ssl-policy.bash')\
    .read_text(encoding='utf-8')


class IngressGCPGateway(BasePumpwoodDeployMicroservice):
    """Deploy GKE regional Gateway ingress with Certificate Manager TLS.

    Renders a Gateway, HTTPRoutes, GCPGatewayPolicy,
    ``GCPBackendPolicy`` (Cloud Armor), and HealthCheckPolicy.
    HTTPS termination uses a regional Certificate
    Manager certificate that must already exist in the same GCP project
    and region as the Gateway. The project-wide SSL policy
    ``SSL_POLICY_NAME`` disables weak ciphers such as 3DES on
    client-to-load-balancer traffic.

    Pair with ``ApiGatewayNoCertificate`` so the Gateway routes traffic
    to the NGINX service that adds CORS and security headers.

    Example:
        ```python
        import os
        from pumpwood_deploy_api_gateway import ApiGatewayNoCertificate
        from pumpwood_deploy_ingress_gcp import IngressGCPGateway

        deploy.add_microservice(
            ApiGatewayNoCertificate(
                version=os.getenv("API_GATEWAY"),
            ))

        deploy.add_microservice(
            IngressGCPGateway(
                server_name="app.example.com",
                public_ip_name="pumpwood-gateway-ip",
                target_service="apigateway-nginx",
                certificate_name="gateway-certificate",
            ))
        ```
    """
    SSL_POLICY_NAME = "gateway-ssl-policy-restricted"
    """Regional SSL policy name shared across the GCP project."""

    DEFAULT_FIREWALL_ALLOW_IPS = ("0.0.0.0/0",)
    """Default Cloud Armor allow CIDRs (open internet)."""

    def __init__(self, server_name: str, public_ip_name: str,
                 target_service: str = "apigateway-nginx",
                 certificate_name: str | None = None,
                 health_check_path: str = (
                     "/health-check/pumpwood-auth-app/"),
                 firewall_allow_ips: list[str] | None = None,
                 firewall_deny_ips: list[str] | None = None):
        """Initialize GKE Gateway ingress deployment configuration.

        Args:
            server_name (str):
                DNS hostname for the Gateway HTTPRoute.
            public_ip_name (str):
                Name of the GCP reserved external IP address
                (``NamedAddress``) bound to the Gateway.
            target_service (str):
                Kubernetes Service name for HTTPS traffic routing.
                Defaults to ``apigateway-nginx``.
            certificate_name (str):
                Regional Certificate Manager certificate name already
                created in GCP. Defaults to
                ``gateway-certificate``.
            health_check_path (str):
                HTTP path for the Gateway health check policy.
                Defaults to ``/health-check/pumpwood-auth-app/``.
            firewall_allow_ips (list[str] | None):
                CIDRs allowed to reach the Gateway backend. Defaults
                to ``0.0.0.0/0``. Any other explicit list enables
                allowlist mode (default deny). Use ``/32`` for single
                hosts.
            firewall_deny_ips (list[str] | None):
                CIDRs always denied (evaluated before allow rules).
                Defaults to an empty list.
        """
        self.server_name = server_name
        self.public_ip_name = public_ip_name
        self.target_service = target_service
        self.health_check_path = health_check_path

        if firewall_allow_ips is None:
            self.firewall_allow_ips = list(self.DEFAULT_FIREWALL_ALLOW_IPS)
        else:
            self.firewall_allow_ips = list(firewall_allow_ips)
        self.firewall_deny_ips = (
            [] if firewall_deny_ips is None else list(firewall_deny_ips))
        if certificate_name is None:
            self.certificate_name = \
                self.get_certificate_name(self.server_name)
        else:
            self.certificate_name = certificate_name

    def create_deployment_file(self) -> list[PumpwoodDeploy]:
        """Build Kubernetes manifests for the GKE Gateway ingress.

        Returns:
            list[PumpwoodDeploy]:
                Deployment ``ingress_gcp_gateway__gateway`` with Gateway,
                GCPGatewayPolicy, HTTPRoute, and HealthCheckPolicy
                resources, and ``GCPBackendPolicy`` for Cloud Armor.
        """
        gateway__formatted = deploy__gateway.format(
            server_name=self.server_name,
            public_ip_name=self.public_ip_name,
            target_service=self.target_service,
            certificate_name=self.certificate_name,
            ssl_policy_name=self.SSL_POLICY_NAME,
            health_check_path=self.health_check_path)
        gateway__formatted = (
            gateway__formatted
            + AuxCloudArmor.backend_policy_manifest(
                self.server_name, self.target_service))

        return [
            PumpwoodDeployDeployment(
                name='ingress_gcp_gateway__gateway',
                content=gateway__formatted),
        ]

    @classmethod
    def _firewall_allowlist_mode(cls, firewall_allow_ips: list[str]) -> bool:
        """Return whether Armor should default-deny non-listed clients.

        Args:
            firewall_allow_ips (list[str]):
                Effective allow CIDR list from the deploy layer.

        Returns:
            bool:
                True when the list is not the default open allow.
        """
        return tuple(firewall_allow_ips) != cls.DEFAULT_FIREWALL_ALLOW_IPS

    @classmethod
    def _normalize_firewall_allow_ips(
            cls, firewall_allow_ips: list[str] | None) -> list[str]:
        """Return the effective allow list with deploy defaults.

        Args:
            firewall_allow_ips (list[str] | None):
                Caller allow list or ``None`` for the default.

        Returns:
            list[str]:
                Allow CIDRs passed through to Cloud Armor.
        """
        if firewall_allow_ips is None:
            return list(cls.DEFAULT_FIREWALL_ALLOW_IPS)
        return list(firewall_allow_ips)

    @classmethod
    def create_infrastructure(
            cls, region: str, project_id: str, server_name: str,
            cluster_name: str, network_name: str = "default",
            dns_authorization_name: str | None = None,
            certificate_name: str | None = None,
            firewall_allow_ips: list[str] | None = None,
            firewall_deny_ips: list[str] | None = None) -> None:
        """Create GKE regional Gateway ingress infrastructure.

        Args:
            region (str):
                GCP region for the Gateway ingress.
            project_id (str):
                GCP project ID for the Gateway ingress.
            server_name (str):
                DNS hostname for Certificate Manager authorization
                and the managed certificate.
            cluster_name (str):
                GKE cluster name to enable the Gateway API on.
            network_name (str):
                GCP network name for the Gateway ingress.
                Defaults to ``default``.
            dns_authorization_name (str | None):
                GCP DNS authorization name for Certificate Manager.
                When omitted, defaults to
                ``gateway-dns-auth--{slugified server_name}``.
            certificate_name (str | None):
                Regional Certificate Manager certificate name.
                When omitted, defaults to
                ``gateway-certificate--{slugified server_name}``.
            firewall_allow_ips (list[str] | None):
                CIDR allow list for Cloud Armor. Defaults to
                ``0.0.0.0/0``.
            firewall_deny_ips (list[str] | None):
                CIDR deny list. Defaults to ``[]``.

        Returns:
            None:
                Always returns None when all scripts succeed.

        Raises:
            subprocess.CalledProcessError:
                If a gcloud command exits with a non-zero status.
        """
        if dns_authorization_name is None:
            dns_authorization_name = \
                cls.get_dns_authorization_name(server_name)
        if certificate_name is None:
            certificate_name = \
                cls.get_certificate_name(server_name)

        proxy_subnet_script = infrastructure__create_proxy_subnet.format(
            region=region,
            network_name=network_name,
            project_id=project_id)
        _run_bash_script(proxy_subnet_script)

        allow_gateway_script = infrastructure__allow_gateway_k8s_api.format(
            cluster_name=cluster_name,
            region=region,
            project_id=project_id)
        _run_bash_script(allow_gateway_script)

        ssl_policy_script = infrastructure__create_ssl_policy.format(
            region=region,
            project_id=project_id,
            ssl_policy_name=cls.SSL_POLICY_NAME)
        _run_bash_script(ssl_policy_script)

        certificate_script = infrastructure__create_certificate.format(
            region=region,
            project_id=project_id,
            domain=server_name,
            dns_authorization_name=dns_authorization_name,
            certificate_name=certificate_name)
        _run_bash_script(certificate_script)

        allow_ips = cls._normalize_firewall_allow_ips(firewall_allow_ips)
        deny_ips = [] if firewall_deny_ips is None else list(
            firewall_deny_ips)
        AuxCloudArmor.create_infrastructure(
            region=region,
            project_id=project_id,
            server_name=server_name,
            firewall_allow_ips=allow_ips,
            firewall_deny_ips=deny_ips,
            allowlist_mode=cls._firewall_allowlist_mode(allow_ips))

    @classmethod
    def check_infrastructure(
            cls, region: str, project_id: str, server_name: str,
            certificate_name: str | None = None,
            firewall_allow_ips: list[str] | None = None,
            firewall_deny_ips: list[str] | None = None) -> None:
        """Check GKE regional Gateway ingress infrastructure.

        Args:
            region (str):
                GCP region for the Gateway ingress.
            project_id (str):
                GCP project ID for the Gateway ingress.
            server_name (str):
                DNS hostname used to derive the default certificate
                name when ``certificate_name`` is omitted.
            certificate_name (str | None):
                Regional Certificate Manager certificate name to
                verify. When omitted, defaults to
                ``gateway-certificate--{slugified server_name}``.
            firewall_allow_ips (list[str] | None):
                Defaults to ``0.0.0.0/0``. Cloud Armor is always checked.
            firewall_deny_ips (list[str] | None):
                Defaults to ``[]``.

        Returns:
            None:
                Always returns None when the script succeeds.

        Raises:
            subprocess.CalledProcessError:
                If a gcloud command exits with a non-zero status.
        """
        if certificate_name is None:
            certificate_name = cls.get_certificate_name(server_name)

        check_ssl_policy_script = infrastructure__check_ssl_policy.format(
            region=region,
            project_id=project_id,
            ssl_policy_name=cls.SSL_POLICY_NAME)
        _run_bash_script(check_ssl_policy_script)

        check_certificate_script = (
            infrastructure__check_certificate.format(
                region=region,
                project_id=project_id,
                certificate_name=certificate_name))
        _run_bash_script(check_certificate_script)

        AuxCloudArmor.check_infrastructure(
            region=region,
            project_id=project_id,
            server_name=server_name)

    @classmethod
    def get_certificate_name(cls, server_name: str) -> str:
        """Get the regional Certificate Manager certificate name.

        Args:
            server_name (str):
                DNS hostname used to derive the certificate name.

        Returns:
            str:
                Regional Certificate Manager certificate name.
        """
        return (
            "gateway-certificate--{server_name}")\
            .format(server_name=slugify(server_name))

    @classmethod
    def get_dns_authorization_name(cls, server_name: str) -> str:
        """Get the regional Certificate Manager DNS authorization name.

        Args:
            server_name (str):
                DNS hostname used to derive the DNS authorization name.

        Returns:
            str:
                Regional Certificate Manager DNS authorization name.
        """
        return (
            "gateway-dns-auth--{server_name}")\
            .format(server_name=slugify(server_name))
