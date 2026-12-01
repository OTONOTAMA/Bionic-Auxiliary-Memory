"""Small file-based adapter primitives shared by the Codex/Bionic launchers."""
import argparse,hashlib,json,os,secrets,subprocess,sys
from pathlib import Path

CONTRACT=json.loads(Path(__file__).with_name('code-status-exit-contract.json').read_text(encoding='utf-8'))['codes']
MAX_VIEW_BYTES=1536

def pairs(items):
    d={}
    for k,v in items:
        if k in d:raise ValueError('duplicate JSON key')
        d[k]=v
    return d
def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8','strict')
def digest(b):return hashlib.sha256(b).hexdigest()
def read_text(path):return Path(path).read_bytes().decode('utf-8','strict')
def write_new(path,data):
    p=Path(path);p.mkdir(parents=True,exist_ok=False)
    raw=canonical(data)+b'\n'
    with open(p/'request.json','xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
    with open(p/'request.sha256','xb') as f:f.write((digest(raw)+'\n').encode('ascii'));f.flush();os.fsync(f.fileno())
    return p/'request.json',digest(raw),len(raw)
def invoke(core,data_home,request_path,response_path,stderr_path,timeout=30):
    with open(response_path,'xb') as out,open(stderr_path,'xb') as err:
        proc=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(core),'--data-home',str(data_home),'--request-file',str(request_path)],stdin=subprocess.DEVNULL,stdout=out,stderr=err,timeout=timeout)
    raw=Path(response_path).read_bytes()
    if len(raw)>32768 or not raw.endswith(b'\n') or b'\n' in raw[:-1]:raise ValueError('ADAPTER_RESPONSE_INVALID')
    value=json.loads(raw.decode('utf-8','strict'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('invalid number')))
    required={'api_version','op','status','code','store_id','generation','data','warnings','next','response_bytes'}
    if type(value)is not dict or set(value)!=required or value.get('api_version')!=1 or type(value.get('response_bytes'))is not int or value['response_bytes']!=len(raw):raise ValueError('ADAPTER_RESPONSE_INVALID')
    contract=CONTRACT.get(value.get('code'))
    if contract is None or contract.get('layer')!='core' or value.get('status')!=contract.get('status') or type(proc.returncode)is not int or proc.returncode!=contract.get('exit'):raise ValueError('ADAPTER_RESPONSE_INVALID')
    if value['status'] not in ('OK','INCOMPLETE','ERROR') or (value['data'] is not None and type(value['data']) is not dict) or (value['next'] is not None and type(value['next']) is not str):raise ValueError('ADAPTER_RESPONSE_INVALID')
    if type(value['warnings']) is not list or len(value['warnings'])>5 or any(type(w)is not dict or set(w)-{'code','hint'} or type(w.get('code'))is not str or ('hint' in w and type(w['hint'])is not str) or len(w.get('hint','').encode('utf-8'))>256 for w in value['warnings']):raise ValueError('ADAPTER_RESPONSE_INVALID')
    if value['op'] is not None and type(value['op']) is not str:raise ValueError('ADAPTER_RESPONSE_INVALID')
    return proc.returncode,value,raw

def operation_timeout(request_path):
    req=json.loads(Path(request_path).read_bytes().decode('utf-8','strict'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('invalid number')))
    if type(req)is dict and req.get('op')=='maintain' and type(req.get('params'))is dict and req['params'].get('action') not in ('status','doctor'):
        seconds=req['params'].get('deadline_sec',60)
        if type(seconds)is int and 1<=seconds<=600:return seconds+5
        if 'deadline_sec' not in req['params']:return 65
    return 30

def parse_saved_response(path):
    raw=Path(path).read_bytes()
    if len(raw)>32768 or not raw.endswith(b'\n') or b'\n' in raw[:-1]:raise ValueError('ADAPTER_RESPONSE_INVALID')
    value=json.loads(raw.decode('utf-8','strict'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('invalid number')))
    required={'api_version','op','status','code','store_id','generation','data','warnings','next','response_bytes'}
    if type(value)is not dict or set(value)!=required or value.get('api_version')!=1 or type(value.get('response_bytes'))is not int or value['response_bytes']!=len(raw):raise ValueError('ADAPTER_RESPONSE_INVALID')
    contract=CONTRACT.get(value.get('code'))
    if contract is None or contract.get('layer')!='core' or value.get('status')!=contract.get('status'):raise ValueError('ADAPTER_RESPONSE_INVALID')
    return value,raw

def view_text(value):
    data=value.get('data')
    if value.get('op')=='get' and isinstance(data,dict) and isinstance(data.get('record'),dict) and type(data['record'].get('body'))is str:return data['record']['body']
    if value.get('op')=='bootstrap' and isinstance(data,dict) and type(data.get('items'))is list:
        chunks=[]
        for item in data['items']:
            if type(item)is dict:chunks.append(f"[{item.get('id','?')} rev {item.get('revision','?')}] {item.get('title','')}\n{item.get('body','')}")
        return '\n\n'.join(chunks)
    return json.dumps(data,ensure_ascii=False,sort_keys=True,indent=2)+'\n'

def utf8_range(text,offset,max_bytes):
    if type(offset)is not int or offset<0 or type(max_bytes)is not int or not 1<=max_bytes<=MAX_VIEW_BYTES:raise ValueError('invalid view range')
    raw=text.encode('utf-8','strict')
    if offset>len(raw) or (offset<len(raw) and (raw[offset]&0xC0)==0x80):raise ValueError('view offset must be a UTF-8 boundary')
    end=min(len(raw),offset+max_bytes)
    while end>offset and end<len(raw) and (raw[end]&0xC0)==0x80:end-=1
    return raw[offset:end],len(raw),end if end<len(raw) else None,digest(raw)
def envelope(code,status,op,exit_code,job,response_path,raw,data_home):
    d=data_home/str(job);response_path=Path(response_path);view_path=response_path.with_name('view.txt')
    viewdata={'op':op,'status':status,'code':code,'data':None}
    warnings=[]
    if isinstance(raw,bytes):
        v=json.loads(raw.decode('utf-8'));warnings=v.get('warnings',[]);viewdata={'op':op,'status':status,'code':code,'data':v.get('data'),'next':v.get('next')}
    full=view_text(viewdata);vb,total,nxt,full_hash=utf8_range(full,0,MAX_VIEW_BYTES)
    if not view_path.exists():
        view_path.parent.mkdir(parents=True,exist_ok=True)
        with open(view_path,'xb') as f:f.write(vb);f.flush();os.fsync(f.fileno())
    data=viewdata.get('data')
    complete=op=='bootstrap' and status=='OK' and isinstance(data,dict) and data.get('required_remaining')==0 and not data.get('legacy_review_pending')
    rel_response=response_path.relative_to(d).as_posix();rel_view=view_path.relative_to(d).as_posix()
    return {'adapter_version':1,'op':op,'status':status,'code':code,'outcome':'CONFIRMED','core_exit':exit_code,'core_succeeded':status=='OK','replayed':data.get('replayed') if isinstance(data,dict) else None,'bootstrap_complete':complete,'required_remaining':data.get('required_remaining') if isinstance(data,dict) else None,'legacy_review_pending':data.get('legacy_review_pending') if isinstance(data,dict) else None,'has_more':viewdata.get('next') is not None,'warning_count':len(warnings),'job_id':str(job),'job_path':str(d),'view_range':{'offset_bytes':0,'returned_bytes':len(vb),'full_bytes':total,'next_offset_bytes':nxt,'full_sha256':full_hash},'files':{'response':{'path':rel_response,'sha256':digest(raw),'size_bytes':len(raw)},'view':{'path':rel_view,'sha256':digest(vb),'size_bytes':len(vb)}}}

def build_request(args,host,op):
    ctx={'host':host,'project_id':args.project_id,'selection':'agent_asserted_host_verified'}
    p={}
    if op=='save' and args.action=='create':
        if not all((args.title_file,args.body_file,args.kind,args.provenance)):raise ValueError('save create requires title, body, kind, and provenance')
        if len(args.source_type or [])!=len(args.source_locator_file or []) or len(args.source_type or [])!=len(args.source_note_file or []):raise ValueError('source type/locator/note counts must match')
        record={'title':read_text(args.title_file),'kind':args.kind,'body':read_text(args.body_file),'provenance':args.provenance}
        if args.state is not None:record['state']=args.state
        if args.required:record['required']=True
        if args.priority is not None:record['priority']=args.priority
        if args.summary_file:record['summary']=read_text(args.summary_file)
        if args.alias_file:record['aliases']=[read_text(x) for x in args.alias_file]
        if args.tag_file:record['tags']=[read_text(x) for x in args.tag_file]
        if args.source_type:record['sources']=[{'type':t,'locator':read_text(locator),'note':read_text(note)} for t,locator,note in zip(args.source_type,args.source_locator_file,args.source_note_file)]
        p={'request_id':args.request_id or secrets.token_hex(16),'action':'create','record':record}
    elif op=='save' and args.action=='update':
        if not args.id or args.expected_revision is None:raise ValueError('save update requires id and expected revision')
        if args.patch_old_file and not args.patch_new_file:raise ValueError('body patch requires old and new files')
        if args.patch_new_file and not args.patch_old_file:raise ValueError('body patch requires old and new files')
        if args.patch_old_file and args.body_replace_file:raise ValueError('choose one body update method')
        p={'request_id':args.request_id or secrets.token_hex(16),'action':'update','id':args.id,'expected_revision':args.expected_revision}
        if args.patch_old_file is not None:p['body_patch']={'old':read_text(args.patch_old_file),'new':read_text(args.patch_new_file)}
        if args.body_replace_file is not None:p.update({'body_replace':read_text(args.body_replace_file),'expected_body_sha256':args.expected_body_sha256})
        fields={}
        if args.set_file is not None:
            fields=json.loads(Path(args.set_file).read_bytes().decode('utf-8','strict'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('invalid number')))
            if type(fields)is not dict:raise ValueError('set file must contain a JSON object')
        if args.summary_file is not None:
            if 'summary' in fields:raise ValueError('summary specified in both set file and summary file')
            fields['summary']=read_text(args.summary_file)
        if fields:p['set']=fields
    elif op=='search':
        if args.term_file:p['terms']=[read_text(x) for x in args.term_file]
        if args.field:p['fields']=args.field
        filters={}
        for source,target in (('filter_kind','kind'),('filter_state','state'),('filter_tag','tags')):
            value=getattr(args,source,None)
            if value:filters[target]=value
        for source,target in (('updated_from','updated_from'),('updated_before','updated_before')):
            value=getattr(args,source,None)
            if value is not None:filters[target]=value
        if filters:p['filters']=filters
        for k in ('match','combine','limit','budget_bytes','view'):
            v=getattr(args,k,None)
            if v is not None:p[k]=v
    elif op=='get':
        p={}
        for k in ('id','part','cursor','limit','offset','source_id','budget_bytes'):
            v=getattr(args,k,None)
            if v is not None:p[k]=v
        if args.revision is not None:p['revision']=args.revision
        if p.get('part')=='legacy':
            if not any(k in p for k in ('source_id','cursor')):raise ValueError('legacy get requires source id or cursor')
        elif not any(k in p for k in ('id','cursor')) and p.get('part')!='required':raise ValueError('get requires id or a required-page cursor')
    elif op=='bootstrap':p={'budget_bytes':args.budget_bytes} if args.budget_bytes is not None else {}
    elif op=='maintain':
        if not args.action:raise ValueError('maintain requires --action')
        p={'action':args.action}
        if args.action=='init':
            if args.initial_policies_file:
                p['initial_policies']=json.loads(Path(args.initial_policies_file).read_bytes().decode('utf-8','strict'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('invalid number')))
        elif args.action in ('status','doctor'):
            if args.budget_bytes is not None:p['budget_bytes']=args.budget_bytes
        elif args.action=='validate':
            if args.max_errors is not None:p['max_errors']=args.max_errors
            if args.deadline_sec is not None:p['deadline_sec']=args.deadline_sec
        elif args.action=='bind':
            if not args.binding_store_id or args.binding_workspace_reference is None:raise ValueError('bind requires binding store ID and workspace reference')
            p['binding']={'host':host,'project_id':args.project_id,'store_id':args.binding_store_id,'workspace_reference':args.binding_workspace_reference}
            if args.expected_old_store_id is not None:p['expected_old_store_id']=args.expected_old_store_id
        elif args.action in ('backup','export'):
            if args.output_parent:p['output_parent']=args.output_parent
            if args.deadline_sec is not None:p['deadline_sec']=args.deadline_sec
        elif args.action=='import':
            if not args.input_path or args.format not in ('sqlite','export'):raise ValueError('import requires input path and format=sqlite|export')
            p.update({'input_path':args.input_path,'format':args.format})
            if args.deadline_sec is not None:p['deadline_sec']=args.deadline_sec
        elif args.action=='recover':
            if not args.mode:raise ValueError('recover requires --mode sqlite_journal')
            p['mode']=args.mode
            if args.deadline_sec is not None:p['deadline_sec']=args.deadline_sec
        elif args.action=='reindex':
            if args.deadline_sec is not None:p['deadline_sec']=args.deadline_sec
        elif args.action=='migrate':
            if args.phase=='stage':
                if not args.source_root or not args.source_format:raise ValueError('migrate stage requires source root and format')
                p.update({'phase':'stage','source_root':args.source_root,'source_format':args.source_format})
            elif args.phase=='review-complete':
                if not args.review_report_file or not args.target_store_id:raise ValueError('migrate review-complete requires report file and target store ID')
                raw=Path(args.review_report_file).read_bytes();p.update({'phase':'review-complete','target_store_id':args.target_store_id,'review_report_path':args.review_report_file,'review_report_sha256':digest(raw)})
            else:raise ValueError('migrate requires phase=stage|review-complete')
            if args.deadline_sec is not None:p['deadline_sec']=args.deadline_sec
    else:raise ValueError('unsupported operation')
    return {'api_version':1,'op':op,'context':ctx,'params':p}
