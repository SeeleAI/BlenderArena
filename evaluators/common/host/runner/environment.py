"""Use the shared allocator, including for nested post-submission judges."""
from pathlib import Path

from runtime_control import PooledDockerEnvironment


def without_legacy_networks(paths):
    import yaml
    result = []
    for path in paths:
        data = yaml.safe_load(Path(path).read_text()) or {}
        default = (data.get("networks") or {}).get("default") or {}
        if set(data) == {"networks"} and default.get("external") is True:
            # An old network-only overlay must not reconnect independent
            # trials to a shared legacy network. Keep all service/firewall
            # overlays and the allocator's private /28 overlay intact.
            continue
        result.append(path)
    return result


class UnifiedDockerEnvironment(PooledDockerEnvironment):
    @property
    def _docker_compose_paths(self):
        return without_legacy_networks(super()._docker_compose_paths)

    def _user_compose_paths(self):
        return without_legacy_networks(super()._user_compose_paths())


def install():
    import harbor.environments.factory as factory
    from harbor.models.environment_type import EnvironmentType
    factory._ENVIRONMENT_REGISTRY[EnvironmentType.DOCKER] = factory._EnvEntry(
        "runner.environment", "UnifiedDockerEnvironment", None)
