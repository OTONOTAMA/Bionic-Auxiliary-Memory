#!/usr/bin/env python3
"""Codex adapter launcher. Caller must verify current session/project in Codex first."""
import argparse,secrets,sys,json,re,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from adapter_common import CONTRACT,build_request,write_new,invoke,envelope,pairs,parse_saved_response,view_text,utf8_range,digest,canonical,operation_timeout
from memory_core import MAX_REQUEST,contained_path

def saved_job(parent,job,host,project_id,allow_missing_transport=False):
    if not re.fullmatch(r'[0-9a-f]{16}',job):raise ValueError('invalid job ID')
    root=contained_path(parent/job,parent);request=root/'request.json';response=root/'response.json';adapter=root/'adapter.json'
    checksum=root/'request.sha256'
    for path in (request,response,adapter,checksum):contained_path(path,root)
    if not request.is_file() or request.stat().st_size>MAX_REQUEST:raise ValueError('saved request missing or unsafe')
    request_raw=request.read_bytes()
    pinned=checksum.is_file()
    if pinned and checksum.read_bytes()!=(digest(request_raw)+'\n').encode('ascii'):raise ValueError('saved request hash mismatch')
    saved=json.loads(request_raw.decode('utf-8','strict'),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('invalid number')))
    context=saved.get('context') if type(saved)is dict else None
    if type(saved)is not dict or saved.get('api_version')!=1 or type(context)is not dict or context.get('host')!=host or context.get('project_id')!=project_id:raise ValueError('saved request scope mismatch')
    if allow_missing_transport and (not response.is_file() or not adapter.is_file()):
        if not pinned:raise ValueError('unconfirmed legacy job has no pinned request')
        if saved.get('op')!='save':raise ValueError('request-only recovery is limited to save')
        return root,request,response,saved,None,None,None
    result,raw=parse_saved_response(response)
    if result.get('op')!=saved.get('op'):raise ValueError('saved request/response operation mismatch')
    recorded=json.loads(adapter.read_bytes().decode('utf-8','strict'),object_pairs_hook=pairs) if adapter.is_file() else None
    if type(recorded)is not dict or recorded.get('job_id')!=job or recorded.get('op')!=result['op'] or recorded.get('status')!=result['status'] or recorded.get('code')!=result['code']:raise ValueError('saved adapter envelope mismatch')
    response_ref=recorded.get('files',{}).get('response',{})
    if response_ref.get('path')!='response.json' or response_ref.get('size_bytes')!=len(raw) or response_ref.get('sha256')!=digest(raw):raise ValueError('saved response hash mismatch')
    return root,request,response,saved,result,raw,recorded

def save_adapter_record(response_path,env):
    path=Path(response_path).with_name('adapter.json');raw=canonical(env)+b'\n'
    with open(path,'xb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())

def main(host='codex'):
    ap=argparse.ArgumentParser();ap.add_argument('--data-home',required=True);ap.add_argument('--project-id',required=True);ap.add_argument('--job-parent',required=True);ap.add_argument('--op',choices=['bootstrap','search','get','save','maintain']);ap.add_argument('--retry-job');ap.add_argument('--view-job');ap.add_argument('--next-from-job')
    for x in ('action','id','request-id','kind','provenance','state','part','match','combine','view','cursor','source-id','output-parent','input-path','format','mode','phase','source-root','source-format','review-report-file','target-store-id','binding-store-id','binding-workspace-reference','expected-old-store-id','initial-policies-file'):ap.add_argument('--'+x)
    for x in ('expected-revision','revision','limit','budget-bytes','priority','offset','deadline-sec','max-errors','max-bytes'):ap.add_argument('--'+x,type=int)
    ap.add_argument('--required',action='store_true');ap.add_argument('--title-file');ap.add_argument('--body-file');ap.add_argument('--summary-file');ap.add_argument('--set-file');ap.add_argument('--patch-old-file');ap.add_argument('--patch-new-file');ap.add_argument('--body-replace-file');ap.add_argument('--expected-body-sha256');ap.add_argument('--term-file',action='append');ap.add_argument('--field',action='append');ap.add_argument('--filter-kind',action='append');ap.add_argument('--filter-state',action='append');ap.add_argument('--filter-tag',action='append');ap.add_argument('--updated-from');ap.add_argument('--updated-before');ap.add_argument('--alias-file',action='append');ap.add_argument('--tag-file',action='append');ap.add_argument('--source-type',action='append');ap.add_argument('--source-locator-file',action='append');ap.add_argument('--source-note-file',action='append')
    a=ap.parse_args();parent=Path(a.job_parent).resolve();parent.mkdir(parents=True,exist_ok=True)
    modes=[('call',a.op is not None),('retry',a.retry_job is not None),('view',a.view_job is not None),('next',a.next_from_job is not None)]
    selected=[name for name,active in modes if active]
    job=(a.retry_job if a.retry_job is not None else a.view_job if a.view_job is not None else a.next_from_job if a.next_from_job is not None else secrets.token_hex(8));root=parent/job
    started_core=False;op=a.op;retry=a.retry_job is not None;view_mode=a.view_job is not None;next_mode=a.next_from_job is not None
    try:
        if len(selected)!=1:raise ValueError('specify exactly one call, retry, view, or next mode')
        if retry or view_mode or next_mode:
            source_job=a.retry_job if retry else a.view_job if view_mode else a.next_from_job
            root,request,original_response,saved,old,old_raw,recorded=saved_job(parent,source_job,host,a.project_id,allow_missing_transport=retry);job=source_job
            if retry:
                op=saved['op'];attempt=contained_path(root/'attempts'/secrets.token_hex(8),root);attempt.mkdir(parents=True,exist_ok=False);response=attempt/'response.json';stderr=attempt/'stderr.log'
            elif view_mode:
                full=view_text(old);offset=0 if a.offset is None else a.offset;maximum=1024 if a.max_bytes is None else a.max_bytes;piece,total,nxt,sha=utf8_range(full,offset,maximum)
                if not 512<=maximum<=1536:raise ValueError('view max-bytes must be 512..1536')
                views=contained_path(root/'views',root);views.mkdir(exist_ok=True);out=views/f'view-{offset}-{secrets.token_hex(4)}.txt'
                with open(out,'xb') as stream:stream.write(piece);stream.flush();os.fsync(stream.fileno())
                env={'adapter_version':1,'op':old['op'],'status':old['status'],'code':old['code'],'outcome':'CONFIRMED','core_exit':CONTRACT[old['code']]['exit'],'core_succeeded':old['status']=='OK','replayed':old['data'].get('replayed') if isinstance(old.get('data'),dict) else None,'bootstrap_complete':False,'required_remaining':old['data'].get('required_remaining') if isinstance(old.get('data'),dict) else None,'legacy_review_pending':old['data'].get('legacy_review_pending') if isinstance(old.get('data'),dict) else None,'has_more':old.get('next') is not None,'warning_count':len(old['warnings']),'job_id':job,'job_path':str(root),'view_range':{'offset_bytes':offset,'returned_bytes':len(piece),'full_bytes':total,'next_offset_bytes':nxt,'full_sha256':sha},'files':{'response':{'path':'response.json','sha256':digest(old_raw),'size_bytes':len(old_raw)},'view':{'path':out.relative_to(root).as_posix(),'sha256':digest(piece),'size_bytes':len(piece)}}}
                print(json.dumps(env,ensure_ascii=False,separators=(',',':')));return 0
            elif next_mode:
                if saved['op'] not in ('bootstrap','get','search') or type(old.get('next'))is not str or not old['next']:raise ValueError('job has no usable next cursor')
                op=saved['op'];new_request=dict(saved);new_params=dict(saved['params']);new_params['cursor']=old['next'];new_request['params']=new_params
                new_job=secrets.token_hex(8);root=parent/new_job;job=new_job
                request,_,_=write_new(root,new_request);response=root/'response.json';stderr=root/'stderr.log'
        else:
            op=a.op;request,_,_=write_new(root,build_request(a,host,op));response=root/'response.json';stderr=root/'stderr.log'
        core=Path(__file__).with_name('memory_core.py');started_core=True
        code,value,raw=invoke(core,a.data_home,request,response,stderr,timeout=operation_timeout(request));env=envelope(value['code'],value['status'],op,code,job,response,raw,parent);save_adapter_record(response,env)
    except Exception as exc:
        name='ADAPTER_RESPONSE_INVALID' if str(exc)=='ADAPTER_RESPONSE_INVALID' else 'ADAPTER_IO_ERROR'
        env={'adapter_version':1,'op':op,'status':'ERROR','code':name,'outcome':'UNKNOWN' if started_core else 'NOT_RUN','core_exit':None,'core_succeeded':False,'bootstrap_complete':False,'required_remaining':None,'legacy_review_pending':None,'has_more':False,'warning_count':1,'job_id':job if root.exists() else None,'job_path':str(root) if root.exists() else None,'files':{}}
        code=CONTRACT[name]['exit'] if name in CONTRACT else 4
    print(__import__('json').dumps(env,ensure_ascii=False,separators=(',',':')));return code
if __name__=='__main__':raise SystemExit(main())
