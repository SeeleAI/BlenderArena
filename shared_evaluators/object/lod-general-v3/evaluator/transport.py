"""Strict completed-Responses/SSE parser retained from the audited V2 transport."""
import json

def parse_transport(raw):
    """Require a completed response; a truncated SSE with deltas is an error."""
    if raw.lstrip().startswith('{'):
        response=json.loads(raw)
    else:
        response=None
        for block in raw.replace('\r\n','\n').split('\n\n'):
            data='\n'.join(line[5:].strip() for line in block.splitlines() if line.startswith('data:'))
            if not data or data=='[DONE]':continue
            event=json.loads(data)
            if event.get('type') in {'error','response.failed','response.incomplete'}:raise ValueError('provider_response_failed')
            if event.get('type')=='response.completed':response=event.get('response')
    if isinstance(response, dict) and response.get('error'):
        raise ValueError('provider_error: ' + str(response['error'].get('message', response['error'])))
    if not isinstance(response,dict) or response.get('status')!='completed':raise ValueError('provider_response_not_completed')
    chunks=[]
    for item in response.get('output',[]):
        if item.get('type')!='message':continue
        for part in item.get('content',[]):
            if part.get('type')=='refusal':raise ValueError('provider_refusal')
            if part.get('type')=='output_text':chunks.append(part['text'])
    if not chunks:raise ValueError('provider_text_missing')
    return json.loads(''.join(chunks))
