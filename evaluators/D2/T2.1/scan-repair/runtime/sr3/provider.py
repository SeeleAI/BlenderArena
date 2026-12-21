"""Bounded, auditable judge inference. Never save credential headers."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import base64
import fcntl
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
import uuid
import httpx
import jsonschema
from .core import HERE,ROOT,VIEWS,load,sha,digest,write,now,prompt,implementation_hashes,validate_assessment

sys.path.insert(0,str(ROOT/'harbor'))
from provider_lab.common import load_credentials,DEFAULT_SECRET,endpoint_candidates,redact


@asynccontextmanager
async def provider_slot():
    """Enforce at most five judge calls across replay and native verifier processes."""
    directory = ROOT/'harbor/controls/scan-repair-v3-provider'
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory/'.write-probe'
        probe.touch(exist_ok=True)
        probe.unlink()
    except OSError:
        directory = Path(os.environ.get(
            'BLENDERARENA_SCAN_REPAIR_LOCK_DIR',
            '/tmp/blenderarena-scan-repair-v3-provider',
        ))
        directory.mkdir(parents=True, exist_ok=True)
    owned=None
    try:
        while owned is None:
            for i in range(5):
                stream=(directory/(str(i)+'.lock')).open('a+')
                try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB);owned=stream;break
                except BlockingIOError:stream.close()
            if owned is None:await asyncio.sleep(.5)
        yield
    finally:
        if owned is not None:fcntl.flock(owned,fcntl.LOCK_UN);owned.close()


def output_text(response):
    text=[]
    for item in response.get('output',[]):
        if item.get('type')=='message':
            for part in item.get('content',[]):
                if part.get('type')=='refusal':raise RuntimeError('model_refusal')
                if part.get('type')=='output_text':text.append(part['text'])
    return '\n'.join(text)


class Runtime:
    def __init__(self,batch):
        self.batch=Path(batch).resolve();self.config=load(HERE/'config.json');self.profile=load(self.batch/'task_profile.json')
        self.request_model=os.environ.get('HARBOR_VLM_MODEL',self.config['judge']['request_model'])
        if not self.request_model.strip() or self.request_model!=self.request_model.strip():
            raise ValueError('invalid_configured_judge_model')
        self.secret=load_credentials(Path(os.environ.get('HARBOR_FORMAL_CREDENTIAL_FILE',DEFAULT_SECRET)))
        self.provider=urlsplit(self.secret['base_url']).hostname
        self.sem=asyncio.Semaphore(self.config['judge']['global_provider_concurrency'])
        self.snapshot=implementation_hashes();self.profile_hash=sha(self.batch/'task_profile.json')
        self.canonical=prompt(self.config,self.profile)
        assert '{trusted_brief}' not in self.canonical and 'surface_cleanliness' in self.canonical and 'major_issues' in self.canonical

    def event(self,**value):
        with (self.batch/'events.jsonl').open('a') as f:f.write(json.dumps({'at':now(),**value},ensure_ascii=False)+'\n')
        print(json.dumps(value,ensure_ascii=False),flush=True)

    def check_frozen(self):
        if implementation_hashes()!=self.snapshot or sha(self.batch/'task_profile.json')!=self.profile_hash:
            raise RuntimeError('implementation_or_profile_changed_during_run')
        run=self.batch/'RUN.json'
        if run.exists() and load(run)['implementation_hashes']!=self.snapshot:
            raise RuntimeError('run_implementation_binding_mismatch')

    def images(self,item):
        manifest=load(self.batch/'evidence'/item/'manifest.json')
        run=self.batch/'RUN.json'
        if run.exists() and load(run)['evidence_manifests'][item]!=sha(self.batch/'evidence'/item/'manifest.json'):
            raise ValueError('frozen_evidence_manifest_changed')
        if manifest['renderer_sha256']!=sha(HERE/'render_evidence.py') or manifest['profile_sha256']!=self.profile_hash:
            raise ValueError('untrusted_evidence_version')
        expected=[role+'/'+v+'.png' for v in VIEWS for role in ('reference','candidate')]
        if set(expected)!=set(manifest['images']):raise ValueError('unexpected_image_roles_or_count')
        pairs=[]
        for key in expected:
            p=self.batch/'evidence'/('reference' if key.startswith('reference/') else item+'/candidate')/Path(key).name
            raw=p.read_bytes()
            if sha(p)!=manifest['images'][key]:raise ValueError('image_hash_changed')
            pairs.append((key,raw))
        return manifest,pairs

    async def call(self,item,slot,attempt,format_retry=False,control=False):
        async with self.sem,provider_slot():
            self.check_frozen()
            folder=self.batch/('controls' if control else 'items')/item/('run'+str(slot))/('attempt'+str(attempt))
            folder.mkdir(parents=True,exist_ok=True)
            if (folder/'METADATA.json').exists() or (folder/'request.json').exists():
                raise RuntimeError('refuse_to_overwrite_attempt')
            manifest,images=self.images(item)
            content=[{'type':'input_text','text':self.canonical}]
            if format_retry:
                content.append({'type':'input_text','text':'The previous independent request did not satisfy the JSON output format. Re-examine the same images and strictly follow the schema, keeping notes concise. Do not reference prior scores or alter your true quality judgment to satisfy formatting.'})
            for key,raw in images:
                content.extend([{'type':'input_text','text':'Image: '+key},{'type':'input_image','image_url':'data:image/png;base64,'+base64.b64encode(raw).decode(),'detail':'high'}])
            body={'model':self.request_model,'reasoning':{'effort':self.config['judge']['reasoning_effort']},
                  'max_output_tokens':self.config['judge']['max_output_tokens'],'input':[{'role':'user','content':content}],
                  'text':{'format':{'type':'json_object'}},'stream':True,'store':False}
            write(folder/'request.json',body)
            meta={'call_id':uuid.uuid4().hex,'provider':self.provider,'model':body['model'],'reasoning_effort':body['reasoning']['effort'],
                  'base_url':self.secret['base_url'],
                  'max_output_tokens':body['max_output_tokens'],'item':item,'slot':slot,'attempt':attempt,'control':control,
                  'started_at':now(),'status':'running','usage':None,'image_count':len(images),'images':manifest['images'],
                  'request_sha256':sha(folder/'request.json'),'prompt_sha256':digest(self.canonical),'profile_sha256':self.profile_hash,
                  'evidence_manifest_sha256':sha(self.batch/'evidence'/item/'manifest.json'),'no_tools':True,'no_history':True}
            started=time.monotonic();final=None
            self.event(event='request_started',item=item,slot=slot,attempt=attempt,control=control)
            try:
                async with asyncio.timeout(self.config['judge']['absolute_attempt_timeout_seconds']):
                    async with httpx.AsyncClient(http2=self.config['judge']['http2'],timeout=httpx.Timeout(120,connect=30),trust_env=False,follow_redirects=False) as client:
                        routes=endpoint_candidates(self.secret['base_url'],'responses')
                        for route,url in enumerate(routes):
                            async with client.stream('POST',url,content=(folder/'request.json').read_bytes(),headers={'Authorization':'Bearer '+self.secret['api_key'],'Content-Type':'application/json'}) as response:
                                meta.update(http_status=response.status_code,endpoint_route=route)
                                if response.status_code in (404,405) and route+1<len(routes):
                                    await response.aread();continue
                                if response.status_code!=200:
                                    error=redact((await response.aread()).decode(errors='replace'),[self.secret['api_key']])
                                    (folder/'http_error.txt').write_text(error)
                                    raise RuntimeError('provider_http_'+str(response.status_code))
                                if 'event-stream' not in response.headers.get('content-type',''):
                                    final=json.loads(await response.aread());break
                                with (folder/'response.sse').open('w') as stream:
                                    async for line in response.aiter_lines():
                                        stream.write(redact(line,[self.secret['api_key']])+'\n');stream.flush()
                                        if not line.startswith('data: ') or line[6:]=='[DONE]':continue
                                        event=json.loads(line[6:])
                                        if event.get('type') in ('response.completed','response.incomplete','response.failed'):
                                            final=event['response'];break
                                break
                if final is None:raise RuntimeError('missing_terminal_response_event')
                final=json.loads(redact(json.dumps(final,ensure_ascii=False),[self.secret['api_key']]))
                write(folder/'response.json',final)
                meta.update(response_id=final.get('id'),returned_model=final.get('model'),response_status=final.get('status'),usage=final.get('usage'))
                if final.get('status')!='completed' or final.get('error'):
                    raise RuntimeError('provider_response_'+str(final.get('status'))+': '+str(final.get('incomplete_details') or final.get('error')))
                if final.get('model')!=self.request_model:
                    raise RuntimeError(f"unexpected_returned_model: requested {self.request_model!r}, returned {final.get('model')!r}")
                text=output_text(final);(folder/'answer.txt').write_text(text)
                answer=json.loads(text)
                jsonschema.Draft202012Validator(load(HERE/'judge.schema.json')).validate(answer)
                write(folder/'assessment.json',answer);meta['status']='completed'
            except Exception as exc:
                meta.update(status='error',error=redact(type(exc).__name__+': '+str(exc),[self.secret['api_key']])[:1500])
            finally:
                meta.update(finished_at=now(),wall_seconds=time.monotonic()-started)
                write(folder/'METADATA.json',meta)
                self.event(event=meta['status'],item=item,slot=slot,attempt=attempt,control=control,seconds=round(meta['wall_seconds'],2),error=meta.get('error'))
            return folder,meta

    async def judge(self,item,slot,control=False):
        root=self.batch/('controls' if control else 'items')/item/('run'+str(slot));result_path=root/'RESULT.json'
        if result_path.exists():return load(result_path)
        result={'item':item,'slot':slot,'status':'evaluation_error','score':None,'model':self.request_model}
        formatting=False
        for attempt in range(1,self.config['judge']['maximum_attempts_per_slot']+1):
            folder,meta=await self.call(item,slot,attempt,format_retry=attempt>1 and formatting,control=control)
            if meta['status']=='completed':
                answer=load(folder/'assessment.json')
                try:
                    validation=validate_assessment(answer,self.config,self.profile)
                    result.update(**validation,assessment=answer,assessment_sha256=sha(folder/'assessment.json'),attempt=attempt,
                                  metadata=meta,assessment_path=str((folder/'assessment.json').relative_to(self.batch)))
                except (ValueError,KeyError) as exc:
                    result.update(status='needs_review',reason='semantic_contract_error',error=str(exc),assessment=answer,metadata=meta,attempt=attempt)
                break
            error=meta.get('error','');formatting=any(x in error for x in ('JSONDecodeError','ValidationError'))
            transport=any(x in error for x in ('ReadError','ReadTimeout','ConnectError','ConnectTimeout','RemoteProtocolError','TimeoutError','missing_terminal_response_event','provider_http_5'))
            result.update(error=error,metadata=meta,attempt=attempt)
            if not (formatting or transport):break
        write(result_path,result)
        self.event(event='slot_finished',item=item,slot=slot,control=control,status=result['status'],score=result.get('score'))
        return result
