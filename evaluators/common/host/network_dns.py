"""Scoped Docker DNS repair; preserves Harbor's existing allowlist firewall."""
from __future__ import annotations
import asyncio, ipaddress, json, os, shlex, socket
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

def resolve(host):
    return sorted({str(ipaddress.IPv4Address(r[4][0])) for r in socket.getaddrinfo(host,443,socket.AF_INET,socket.SOCK_STREAM)})

def hosts_command(host,ips):
    lines=[f'{ip} {host}' for ip in ips]
    # Only append exact mappings for the already-allowlisted model endpoint.
    return 'set -eu; '+ '; '.join('grep -Fqx '+shlex.quote(line)+' /etc/hosts || printf \'%s\\n\' '+shlex.quote(line)+' >> /etc/hosts' for line in lines)

def audit(session,host,ips):
    root=Path(os.environ.get('HARBOR_DNS_AUDIT_DIR',str(Path.home()/'.local/state/blenderarena-harbor/network-audit')))
    root.mkdir(parents=True,exist_ok=True)
    with (root/'dns_events.jsonl').open('a') as f:
        f.write(json.dumps({'time':datetime.now(timezone.utc).isoformat(),'session':session,'host':host,
            'ipv4':ips,'policy':'existing exact-host allowlist; no-network verifier untouched'})+'\n')

def install(*, verifier_only=False):
    from harbor.environments.docker.docker import DockerEnvironment
    if getattr(DockerEnvironment,'_blenderarena_dns',False):return
    start=DockerEnvironment.start;apply=DockerEnvironment._apply_network_policy
    def host_for(environment, policy):
        if verifier_only and environment.session_id == environment.trial_paths.trial_dir.name + '__env':
            return None
        key = 'HARBOR_EVALUATOR_BASE_URL' if verifier_only else 'HARBOR_MODEL_BASE_URL'
        host=urlparse(os.environ.get(key,'')).hostname
        mode=getattr(policy.network_mode,'value',policy.network_mode)
        return host if host and mode=='allowlist' and host in policy.allowed_hosts else None
    async def repair(self,policy):
        host=host_for(self,policy)
        if not host:return
        ips=await asyncio.to_thread(resolve,host)
        if not ips:raise RuntimeError('DNS returned no valid IPv4 address for the model endpoint')
        command=hosts_command(host,ips)
        for service in ['main',self._EGRESS_CONTROL_SERVICE_NAME]:
            await self._run_docker_compose_command(['exec','--no-TTY','--user','root',service,'sh','-c',command])
        audit(self.session_id,host,ips)
    async def patched_apply(self,policy):
        await repair(self,policy)
        return await apply(self,policy)
    async def patched_start(self,force_build):
        await start(self,force_build)
        if host_for(self,self.network_policy):
            await repair(self,self.network_policy)
            await apply(self,self.network_policy)
    DockerEnvironment.start=patched_start
    DockerEnvironment._apply_network_policy=patched_apply
    DockerEnvironment._blenderarena_dns=True
