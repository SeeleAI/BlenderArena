"""Frozen production-mesh-v1.2 packet, vote consensus and score aggregation. Transport lives separately."""
import base64,hashlib,json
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
        '你是独立的 Blender mesh 制作结果评审。仅依据公开题面、制作批注和附图验收结果。'
        'source_ 图是编辑前输入，不能当作期望成品。candidate_ 图是评测器固定相机和材质重放的结果。'
        '不要求复制唯一目标形状，不按对象名、建模方法或面数评分。不得猜测看不到的精确尺寸或内部结构。'
        '对以下每项给 0..5 分：0=没有对应结果；1=关键目标明显缺失；2=粗模且有重大缺陷；'
        '3=基本可用且仍有可见问题；4=高质量且仅轻微问题；5=符合指定近景的精细交付。'
        '引用具体图像 id 和局部位置，说明观察与缺陷。只有对应关键制作目标明确缺失时 critical_missing=true；'
        '轻微工艺不足不能标为关键缺失。insufficient_evidence=true 仅用于评测证据损坏、缺少规定渲染或错误镜头等评测故障。'
        '若候选自身没有提供题目要求的打开状态、可见内壁或可检查的制作结果，应按未交付该目标评分并说明；'
        '不能把候选自身的缺失或遮挡当成评测故障。对于看不到的内部不要猜测其存在或不存在，'
        '应明确说规定交付状态未展示该目标。'
        '\n公开题面:\n'+(task/'instruction.md').read_text()+
        '\n制作批注和数值契约:\n'+json.dumps(contract,ensure_ascii=False)+
        '\n需评审的三项:\n'+json.dumps([{'id':f'V{i+1}','requirement':r} for i,r in enumerate(criteria)],ensure_ascii=False))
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
