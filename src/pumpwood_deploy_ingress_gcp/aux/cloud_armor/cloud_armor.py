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

    A regional policy is always provisioned. Rule order: deny rules
    (basic mode, up to 10 CIDRs per rule), allow rules (same), health-
    check allow rule(s), then default deny-all for ``*``. Lists are
    supplied by ``IngressGCPGateway``. Do not instantiate; call
    ``classmethod`` APIs only.
    """

    HEALTH_CHECK_CIDRS = (
        "35.191.0.0/16",
        "130.211.0.0/22",
    )
    """Google load balancer health check source ranges."""

    HEALTH_CHECK_RULE_PRIORITY_START = 100
    DENY_RULE_PRIORITY_START = 1000
    ALLOW_RULE_PRIORITY_START = 2000
    DEFAULT_RULE_PRIORITY = 10000
    MAX_SRC_IP_RANGES_PER_RULE = 10
    """Max CIDR count per basic rule (GCP API limit)."""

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
            firewall_deny_ips: list[str]) -> None:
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
            firewall_deny_ips=firewall_deny_ips)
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
    def _armor_src_ip_ranges_arg(cls, cidrs: list[str]) -> str:
        """Format CIDRs for gcloud ``--src-ip-ranges``.

        Args:
            cidrs (list[str]):
                IPv4 or IPv6 CIDR strings.

        Returns:
            str:
                Comma-separated values for ``--src-ip-ranges``.
        """
        return ",".join(cidr.strip() for cidr in cidrs)

    @classmethod
    def _armor_rules_for_cidrs(
            cls, cidrs: list[str], start_priority: int,
            description: str) -> list[dict[str, int | str]]:
        """Build basic Cloud Armor rules (``--src-ip-ranges``).

        One rule holds the full list when length is at most
        ``MAX_SRC_IP_RANGES_PER_RULE``. GCP allows at most 10 CIDRs per
        basic rule; additional rules use successive priorities.

        Args:
            cidrs (list[str]):
                CIDR strings for ``--src-ip-ranges``.
            start_priority (int):
                Priority of the first rule in the batch.
            description (str):
                Cloud Armor rule description passed to gcloud.

        Returns:
            list[dict[str, int | str]]:
                Empty when ``cidrs`` is empty; otherwise one or more
                entries with ``priority``, ``src_ip_ranges``, and
                ``description``.
        """
        if not cidrs:
            return []
        max_per_rule = cls.MAX_SRC_IP_RANGES_PER_RULE
        if len(cidrs) <= max_per_rule:
            return [{
                'priority': start_priority,
                'src_ip_ranges': cls._armor_src_ip_ranges_arg(cidrs),
                'description': description,
            }]
        rules: list[dict[str, int | str]] = []
        rule_priority = start_priority
        for offset in range(0, len(cidrs), max_per_rule):
            chunk = cidrs[offset:offset + max_per_rule]
            rules.append({
                'priority': rule_priority,
                'src_ip_ranges': cls._armor_src_ip_ranges_arg(chunk),
                'description': description,
            })
            rule_priority += 1
        return rules

    @classmethod
    def _build_armor_rules_sync(cls, region: str, project_id: str,
                                armor_policy_name: str,
                                firewall_allow_ips: list[str],
                                firewall_deny_ips: list[str]) -> str:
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

        Returns:
            str:
                Bash script body (no shebang).
        """
        template = Template(_bash__armor_rules_sync)
        return template.render(
            policy=armor_policy_name,
            region=region,
            project_id=project_id,

            # Deny rules are used to deny specific CIDRs from
            # accessing the backend.
            deny_rules=cls._armor_rules_for_cidrs(
                cidrs=firewall_deny_ips,
                start_priority=cls.DENY_RULE_PRIORITY_START,
                description="Pumpwood firewall deny list"),

            # Allow rules are used to allow specific CIDRs to
            # access the backend.
            allow_rules=cls._armor_rules_for_cidrs(
                cidrs=firewall_allow_ips,
                start_priority=cls.ALLOW_RULE_PRIORITY_START,
                description="Pumpwood firewall allow list"),

            # Health check rules are used internally by Google Load Balancer.
            health_rules=cls._armor_rules_for_cidrs(
                cidrs=list(cls.HEALTH_CHECK_CIDRS),
                start_priority=cls.HEALTH_CHECK_RULE_PRIORITY_START,
                description="Google LB health checks"),

            # Last rule is the default deny-all rule.
            default_rule={
                'priority': cls.DEFAULT_RULE_PRIORITY,
                'src_ip_ranges': '*',
                'action': 'deny-403',
                'description': 'Default deny all',
            },
        )