"""Regional Cloud Armor policies for GKE Gateway backends."""
import subprocess
from importlib import resources

from jinja2 import Template
from slugify import slugify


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


_bash__armor_rules_sync = resources\
    .files('pumpwood_deploy_ingress_gcp.aux.cloud_armor')\
    .joinpath('resources/bash__armor-rules-sync.jinja')\
    .read_text(encoding='utf-8')
_infrastructure__create_armor = resources\
    .files('pumpwood_deploy_ingress_gcp.aux.cloud_armor')\
    .joinpath('resources/bash__create_armor-policy.bash')\
    .read_text(encoding='utf-8')
_infrastructure__check_armor = resources\
    .files('pumpwood_deploy_ingress_gcp.aux.cloud_armor')\
    .joinpath('resources/bash__check_armor-policy.bash')\
    .read_text(encoding='utf-8')
_deploy__gateway__backend_armor = resources\
    .files('pumpwood_deploy_ingress_gcp')\
    .joinpath('resources/deploy__gateway__backend-armor.yml')\
    .read_text(encoding='utf-8')


class AuxCloudArmor:
    """Class-only helpers for Cloud Armor rules and manifests.

    A regional policy is always provisioned. Deny rules run before allow
    rules, then Google health-check CIDRs, then a default rule. Allow and
    deny CIDR lists are supplied by ``IngressGCPGateway``. Do not
    instantiate; call ``classmethod`` APIs only.
    """

    HEALTH_CHECK_CIDRS = (
        "35.191.0.0/16",
        "130.211.0.0/22",
    )
    """Google load balancer health check source ranges."""

    DENY_RULE_PRIORITY_START = 1000
    ALLOW_RULE_PRIORITY_START = 10000
    HEALTH_CHECK_RULE_PRIORITY_START = 20000
    DEFAULT_RULE_PRIORITY = 2147483647

    @classmethod
    def get_armor_policy_name(cls, server_name: str) -> str:
        """Get the regional Cloud Armor policy name for a hostname.

        Args:
            server_name (str):
                DNS hostname used to derive the policy name.

        Returns:
            str:
                Regional Cloud Armor security policy name.
        """
        return (
            "gateway-armor-policy--{server_name}"
            .format(server_name=slugify(server_name)))

    @classmethod
    def backend_policy_manifest(
            cls, server_name: str, target_service: str) -> str:
        """Render the ``GCPBackendPolicy`` YAML fragment.

        Args:
            server_name (str):
                DNS hostname used to derive the Armor policy name.
            target_service (str):
                Kubernetes Service name for ``targetRef``.

        Returns:
            str:
                YAML document to append to the Gateway deploy bundle.
        """
        return _deploy__gateway__backend_armor.format(
            armor_policy_name=cls.get_armor_policy_name(server_name),
            target_service=target_service)

    @classmethod
    def create_infrastructure(
            cls, region: str, project_id: str, server_name: str,
            firewall_allow_ips: list[str],
            firewall_deny_ips: list[str],
            allowlist_mode: bool) -> None:
        """Create or sync a regional Cloud Armor policy.

        Args:
            region (str):
                GCP region for the security policy.
            project_id (str):
                GCP project ID.
            server_name (str):
                Hostname used to derive the policy name.
            firewall_allow_ips (list[str]):
                CIDR allow list (from deploy defaults).
            firewall_deny_ips (list[str]):
                CIDR deny list.
            allowlist_mode (bool):
                When ``True``, default rule denies non-listed clients.

        Returns:
            None:
                Always returns None when the script succeeds.

        Raises:
            subprocess.CalledProcessError:
                If a gcloud command exits with a non-zero status.
        """
        armor_policy_name = cls.get_armor_policy_name(server_name)
        rules_sync = cls._build_armor_rules_sync(
            region=region,
            project_id=project_id,
            armor_policy_name=armor_policy_name,
            firewall_allow_ips=firewall_allow_ips,
            firewall_deny_ips=firewall_deny_ips,
            allowlist_mode=allowlist_mode)
        armor_script = _infrastructure__create_armor.format(
            region=region,
            project_id=project_id,
            armor_policy_name=armor_policy_name,
            armor_rules_sync=rules_sync)
        _run_bash_script(armor_script)

    @classmethod
    def check_infrastructure(
            cls, region: str, project_id: str, server_name: str) -> None:
        """Describe regional Cloud Armor policy and rules.

        Args:
            region (str):
                GCP region for the security policy.
            project_id (str):
                GCP project ID.
            server_name (str):
                Hostname used to derive the policy name.

        Returns:
            None:
                Always returns None when the script succeeds.

        Raises:
            subprocess.CalledProcessError:
                If a gcloud command exits with a non-zero status.
        """
        armor_policy_name = cls.get_armor_policy_name(server_name)
        check_armor_script = _infrastructure__check_armor.format(
            region=region,
            project_id=project_id,
            armor_policy_name=armor_policy_name)
        _run_bash_script(check_armor_script)

    @classmethod
    def _armor_cidr_expression(cls, cidr: str) -> str:
        """Build a Cloud Armor match expression for one CIDR.

        Args:
            cidr (str):
                IPv4 or IPv6 CIDR allowed in ``inIpRange``.

        Returns:
            str:
                Expression string for ``--expression``.
        """
        safe_cidr = cidr.replace("'", "")
        return (
            "inIpRange(origin.ip, '{cidr}')"
            .format(cidr=safe_cidr))

    @classmethod
    def _armor_rules_with_priority(
            cls, cidrs: list[str], start_priority: int,
            description: str) -> list[dict[str, int | str]]:
        """Build Armor rule dicts with sequential priorities.

        Args:
            cidrs (list[str]):
                CIDR strings for ``inIpRange`` expressions.
            start_priority (int):
                Priority of the first rule in the batch.
            description (str):
                Cloud Armor rule description passed to gcloud.

        Returns:
            list[dict[str, int | str]]:
                Entries with ``priority``, ``expression``, and
                ``description`` keys.
        """
        rules: list[dict[str, int | str]] = []
        priority = start_priority
        for cidr in cidrs:
            rules.append({
                'priority': priority,
                'expression': cls._armor_cidr_expression(cidr),
                'description': description,
            })
            priority += 1
        return rules

    @classmethod
    def _build_armor_rules_sync(
            cls, region: str, project_id: str, armor_policy_name: str,
            firewall_allow_ips: list[str],
            firewall_deny_ips: list[str],
            allowlist_mode: bool) -> str:
        """Build bash that replaces Cloud Armor rules on a policy.

        Command text is rendered from ``bash__armor-rules-sync.jinja``.

        Args:
            region (str):
                GCP region of the security policy.
            project_id (str):
                GCP project ID.
            armor_policy_name (str):
                Regional Cloud Armor policy name.
            firewall_allow_ips (list[str]):
                Client CIDRs to allow.
            firewall_deny_ips (list[str]):
                Client CIDRs to deny.
            allowlist_mode (bool):
                When ``True``, default rule is deny-403.

        Returns:
            str:
                Bash script body (no shebang).
        """
        if allowlist_mode:
            default_action = "deny-403"
            default_desc = "Default deny (allowlist mode)"
        else:
            default_action = "allow"
            default_desc = "Default allow (open + deny rules)"

        template = Template(_bash__armor_rules_sync)
        return template.render(
            policy=armor_policy_name,
            region=region,
            project_id=project_id,
            deny_rules=cls._armor_rules_with_priority(
                firewall_deny_ips,
                cls.DENY_RULE_PRIORITY_START,
                "Pumpwood firewall deny list"),
            allow_rules=cls._armor_rules_with_priority(
                firewall_allow_ips,
                cls.ALLOW_RULE_PRIORITY_START,
                "Pumpwood firewall allow list"),
            health_rules=cls._armor_rules_with_priority(
                list(cls.HEALTH_CHECK_CIDRS),
                cls.HEALTH_CHECK_RULE_PRIORITY_START,
                "Google LB health checks"),
            default_rule={
                'priority': cls.DEFAULT_RULE_PRIORITY,
                'action': default_action,
                'description': default_desc,
            },
        )