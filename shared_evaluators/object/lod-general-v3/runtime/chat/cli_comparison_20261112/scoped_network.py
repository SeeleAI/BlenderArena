"""Allocate per-environment small Docker subnets without changing the daemon."""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

POOL = ipaddress.ip_network('10.239.0.0/16')


def install():
    from harbor.environments.docker.docker import DockerEnvironment
    if getattr(DockerEnvironment, '_deepseek_scoped_subnets', False):
        return
    previous = DockerEnvironment.__init__

    def initialize(self, *args, **kwargs):
        previous(self, *args, **kwargs)
        root = Path(os.environ['HARBOR_DNS_AUDIT_DIR']) / 'networks'
        root.mkdir(parents=True, exist_ok=True)
        with (root / 'allocation.lock').open('a+') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = root / 'ALLOCATIONS.json'
            allocated = json.loads(state.read_text()) if state.exists() else {}
            ids = subprocess.check_output(['docker', 'network', 'ls', '-q'], text=True).split()
            networks = json.loads(subprocess.check_output(['docker', 'network', 'inspect', *ids], text=True))
            used = []
            for network in networks:
                for config in network.get('IPAM', {}).get('Config') or []:
                    if config.get('Subnet'):
                        subnet = ipaddress.ip_network(config['Subnet'])
                        if subnet.version == 4:
                            used.append(subnet)
            reserved = [ipaddress.ip_network(v['subnet']) for v in allocated.values()]
            for candidate in POOL.subnets(new_prefix=28):
                if any(candidate.overlaps(other) for other in used + reserved):
                    continue
                subnet = str(candidate)
                break
            else:
                raise RuntimeError('No independent small subnet is available in the scoped pool')
            key = self.session_id + '-' + str(len(allocated))
            allocated[key] = {'session_id': self.session_id, 'subnet': subnet,
                'allocated_at': datetime.now(timezone.utc).isoformat(),
                'existing_networks_changed': False, 'egress_allowlist_preserved': True}
            state.write_text(json.dumps(allocated, indent=2) + '\n')
            compose = root / (key + '.json')
            compose.write_text(json.dumps({'networks': {'default': {'ipam': {'config': [{'subnet': subnet}]}}}}, indent=2) + '\n')
            self.extra_docker_compose_paths.append(compose)

    DockerEnvironment.__init__ = initialize
    DockerEnvironment._deepseek_scoped_subnets = True
