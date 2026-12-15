"""Frozen production-mesh-v1.2 packet, vote consensus and score aggregation. Transport lives separately."""
import base64,hashlib,json,os,os
from pathlib import Path

def build_packet(task,output,contract,observations):
    images=[]
    # Source views are explicitly labelled input references, not desired results.
    for view in contract['views'][:3]:
        p=task/'public/references'/(view['id']+'_material.png')
        if p.is_file():images.append(('source_'+view['id'],p))
    for name in ['transmission_plan.png','impact_brief.png']:
        p=task/'public/references'/name
        if p.is_file():images.append(('public_brief_'+p.stem,p))
    for row in observations['evidence']:
        # Material and clay at every frozen view are part of the inspection packet.
        p=output/'evidence'/row['path']
        if hashlib.sha256(p.read_bytes()).hexdigest()!=row['sha256']:raise ValueError('Evidence changed')
        images.append(('candidate_'+row['id'],p))
    if not images:raise ValueError('Missing evidence')
    criteria=contract['visual_requirements']
    prompt=(
        'You are an independent reviewer of a Blender mesh submission. Evaluate only the public brief, production notes and attached images. '
        'Images marked source_ show the input before editing, not the expected result. Images marked candidate_ replay the submission with evaluator-controlled cameras and materials. '
        'Do not require a unique target shape or grade object names, modeling methods or face counts. Do not infer precise dimensions or internal structures that cannot be seen. '
        'Rate each item from 0 to 5. Use 0 for no corresponding result, 1 for a clearly missing key objective, 2 for a rough model with major defects, '
        '3 for a usable result with visible issues, 4 for high quality with minor issues and 5 for finely crafted work suitable for the specified close-up. '
        'Cite image IDs and specific locations for observations and defects. Set critical_missing=true only when a key objective for that item is clearly absent. '
        'Minor craftsmanship issues do not qualify. Reserve insufficient_evidence=true for evaluation failures such as corrupted evidence, missing required renders or incorrect camera views. '
        'If the submission fails to show a required open state, visible inner wall or inspectable result, score that objective as undelivered and explain why. '
        'Missing or obscured content caused by the candidate is not an evaluation failure. For unseen interiors, avoid assumptions about what exists. '
        'State that the required delivery state fails to demonstrate the objective. '
        '\nPublic brief:\n'+(task/'instruction.md').read_text()+
        '\nProduction notes and numeric contract:\n'+json.dumps(contract,ensure_ascii=False)+
        '\nThree criteria:\n'+json.dumps([{'id':f'V{i+1}','requirement':r} for i,r in enumerate(criteria)],ensure_ascii=False))
    content=[{'type':'input_text','text':prompt}]
    for label,path in images:
        content.append({'type':'input_text','text':'Image ID: '+label})
        content.append({'type':'input_image','image_url':'data:image/png;base64,'+base64.b64encode(path.read_bytes()).decode()})
    schema={'type':'object','additionalProperties':False,
        'properties':{'insufficient_evidence':{'type':'boolean'},'criteria':{'type':'array','minItems':3,'maxItems':3,
        'items':{'type':'object','additionalProperties':False,'properties':{
        'id':{'type':'string','enum':['V1','V2','V3']},'rating':{'type':'integer','minimum':0,'maximum':5},
        'evidence_ids':{'type':'array','items':{'type':'string'}},'observation':{'type':'string'},
        'defects':{'type':'array','items':{'type':'string'}},'critical_missing':{'type':'boolean'}},
        'required':['id','rating','evidence_ids','observation','defects','critical_missing']}}},
        'required':['insufficient_evidence','criteria']}
    packet={'model':os.environ.get('HARBOR_VLM_MODEL','gpt-6.1-sol'),'reasoning':{'effort':'high'},'stream':True,'store':False,
            'input':[{'role':'user','content':content}],
            'text':{'format':{'type':'json_schema','name':'production_mesh_visual','strict':True,'schema':schema}}}
    return packet, {'images':[{'id':label,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for label,p in images], 'rubric':criteria,'model':packet['model'],'geometry_scores_sent':False}

def combine_votes(votes):
    if any(v['status']!='judged' or v['answer'].get('insufficient_evidence') for v in votes):
        return {'status':'evaluation_unresolved','reason':'three_complete_visual_reviews_required','votes':votes}
    ratings={cid:[next(r['rating'] for r in v['answer']['criteria'] if r['id']==cid) for v in votes] for cid in ['V1','V2','V3']}
    disputed=[cid for cid,vs in ratings.items() if max(vs)-min(vs)>=2]
    critical=[any(r['critical_missing'] for r in v['answer']['criteria']) for v in votes]
    if disputed or sum(critical)==1:
        return {'status':'evaluation_unresolved','reason':'visual_disagreement_requires_review','disputed':disputed,'ratings':ratings,'votes':votes}
    return {'status':'scored','value':sum(sum(vs) for vs in ratings.values())/45,
            'ratings':ratings,'critical_missing':sum(critical)>=2,'votes':votes}

def aggregate(contract,observations,visual):
    result={'task_id':contract['id'],'status':visual['status'],'score':None,'ranking_eligible':False,
            'measurement_revision':contract.get('measurement_revision','prototype-v1'),
            'geometry_contribution':observations.get('geometry_contribution'),'visual':visual,
            'metrics':observations.get('metrics',{}),'caps':[]}
    if visual['status']!='scored':return result
    raw=observations['geometry_contribution']+contract['weights']['visual']*visual['value']
    values={k:r['value'] for k,r in observations['metrics'].items()}
    for rule in contract['score_caps']:
        metric,operator,threshold=rule['condition'].split()
        if operator!='<':raise ValueError('Unsupported cap condition')
        if values[metric]<float(threshold):result['caps'].append(rule)
    if visual.get('critical_missing'):
        result['caps'].append({'condition':'majority_visual_critical_missing','maximum':contract['visual_critical_missing_cap']})
    result.update(raw_score=raw,score=min([raw]+[r['maximum'] for r in result['caps']]))
    return result
