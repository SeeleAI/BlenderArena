import json

def parse_response(raw):
    response=None
    if raw.lstrip().startswith(b'{'):
        response=json.loads(raw)
    else:
        for line in raw.decode(errors='replace').splitlines():
            if not line.startswith('data:'):continue
            value=line[5:].strip()
            if not value or value=='[DONE]':continue
            event=json.loads(value)
            if event.get('type')=='response.completed':response=event['response']
            if event.get('type') in {'error','response.failed','response.incomplete'}:
                raise RuntimeError('Provider response did not complete')
    if not isinstance(response,dict) or response.get('status')!='completed':
        raise RuntimeError('No completed provider response')
    text=''.join(p.get('text','') for item in response.get('output',[]) if item.get('type')=='message'
                 for p in item.get('content',[]) if p.get('type')=='output_text')
    if not text:text=response.get('output_text','')
    return response,json.loads(text)
