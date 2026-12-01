import importlib.util, json, tempfile, unittest, subprocess, sys, os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
CORE=Path(__file__).with_name('memory_core.py')
spec=importlib.util.spec_from_file_location('memory_core',CORE);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class CoreSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.home=Path(self.tmp.name)/'data';self.host='codex';self.pid='test-project'
    def tearDown(self):self.tmp.cleanup()
    def req(self,op,params):return {'api_version':1,'op':op,'context':{'host':self.host,'project_id':self.pid,'selection':'agent_asserted_host_verified'},'params':params}
    def runop(self,op,params):
        b,code=m.execute(m.canonical(self.req(op,params)),str(self.home));return json.loads(b),code
    def init(self):return self.runop('maintain',{'action':'init'})
    def make_bam_v07_root(self,root,scope='project',wrong_hash_path=None,missing_hash_path=None,extra_path=None):
        root=Path(root);declared={}
        for rel in m.BAM_V07_TRACKED:
            path=root/rel;path.parent.mkdir(parents=True,exist_ok=True)
            if rel=='canonical/facts.md':raw=b'\xef\xbb\xbf- 2026-10-31: verified fixture [USER_STATED]\r\n'
            elif rel=='decisions/decisions.md':raw=b'\xff\x00'  # Invalid UTF-8 remains raw-only.
            else:raw=(f'# Fixture {rel}\n\narchived source text for {rel}\n').encode('utf-8')
            path.write_bytes(raw);declared[rel]=m.digest(raw)
        if wrong_hash_path:declared[wrong_hash_path]='0'*64
        if missing_hash_path:declared.pop(missing_hash_path,None)
        if extra_path:declared[extra_path]='1'*64
        manifest=['[bundle]','format_version = 1',f'scope = \"{scope}\"','created_at = \"2026-10-31T00:00:00Z\"','updated_at = \"2026-10-31T00:00:00Z\"','','[integrity]']
        manifest.extend(f'\"{rel}\" = \"{sha}\"' for rel,sha in sorted(declared.items()))
        raw=('\n'.join(manifest)+'\n').encode('utf-8');(root/'manifest.toml').write_bytes(raw)
        (root/'runtime'/'adapter.log').write_text('untracked operational log\n',encoding='utf-8')
        return {rel:(root/rel).read_bytes() for rel in m.BAM_V07_TRACKED}|{'manifest.toml':raw}
    def tree_hashes(self,root):
        root=Path(root)
        return {path.relative_to(root).as_posix():m.digest(path.read_bytes()) for path in root.rglob('*') if path.is_file()}
    def test_init_create_search_update_replay_scope(self):
        result,code=self.init();self.assertEqual(code,0);self.assertEqual(result['status'],'OK')
        rec={'title':'猫','kind':'fact','body':'日本語の記録 %_','provenance':'user_stated','aliases':['ねこ'],'tags':['pet']}
        saved,code=self.runop('save',{'request_id':'create-1','action':'create','record':rec});self.assertEqual(code,0);eid=saved['data']['id']
        got,code=self.runop('get',{'id':eid});self.assertEqual(code,0);self.assertEqual(got['data']['record']['body'],rec['body'])
        found,code=self.runop('search',{'terms':['%_'],'match':'contains'});self.assertEqual(code,0);self.assertEqual(found['data']['returned_count'],1)
        patch={'request_id':'update-1','action':'update','id':eid,'expected_revision':1,'body_patch':{'old':'記録','new':'メモ'}}
        updated,code=self.runop('save',patch);self.assertEqual(code,0);self.assertEqual(updated['data']['revision'],2)
        replay,code=self.runop('save',patch);self.assertEqual(code,0);self.assertTrue(replay['data']['replayed'])
        bad,code=m.execute(m.canonical({'api_version':1,'op':'search','context':{'host':'codex','project_id':'other','selection':'agent_asserted_host_verified'},'params':{'terms':['猫']}}),str(self.home))
        self.assertEqual(json.loads(bad)['code'],'BINDING_MISSING')
        status,code=self.runop('maintain',{'action':'validate'});self.assertEqual(code,0);self.assertTrue(status['data']['valid'])
    def test_scope_gates_wrong_host_project_missing_and_duplicate_init(self):
        self.init()
        base={'api_version':1,'op':'search','params':{'terms':['anything']}}
        for context,expected in (({'host':'codex','project_id':'other-project','selection':'agent_asserted_host_verified'},'BINDING_MISSING'),
                                 ({'host':'bionic','project_id':self.pid,'selection':'agent_asserted_host_verified'},'BINDING_MISSING'),
                                 ({'host':'codex','project_id':self.pid,'selection':'unverified'},'SCOPE_MISMATCH')):
            result,code=m.execute(m.canonical({**base,'context':context}),str(self.home));self.assertEqual(json.loads(result)['code'],expected);self.assertEqual(code,m.EXIT[expected])
        result,code=m.execute(m.canonical(base),str(self.home));self.assertEqual(json.loads(result)['code'],'SCOPE_MISMATCH');self.assertEqual(code,m.EXIT['SCOPE_MISMATCH'])
        result,code=m.execute(m.canonical({**base,'context':{'host':'codex','project_id':self.pid,'selection':'agent_asserted_host_verified'}}),str(Path(self.tmp.name)/'empty-home'))
        self.assertEqual(json.loads(result)['code'],'NOT_INITIALIZED');self.assertEqual(code,m.EXIT['NOT_INITIALIZED'])
        duplicate,code=self.runop('maintain',{'action':'init'});self.assertEqual(duplicate['code'],'ALREADY_BOUND');self.assertEqual(code,m.EXIT['ALREADY_BOUND'])
    def test_save_no_change_and_failed_edits_preserve_generation(self):
        self.init();created,code=self.runop('save',{'request_id':'save-boundary-create','action':'create','record':{'title':'boundary','kind':'fact','body':'repeat repeat','provenance':'user_stated'}});self.assertEqual(code,0);entry_id=created['data']['id']
        status,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0);generation=status['data']['generation']
        unchanged,code=self.runop('save',{'request_id':'save-no-change','action':'update','id':entry_id,'expected_revision':1,'set':{'title':'boundary'}});self.assertEqual(code,0);self.assertEqual(unchanged['code'],'NO_CHANGE');self.assertEqual(unchanged['data']['revision'],1);self.assertEqual(unchanged['data']['generation'],generation)
        wrong_hash,code=self.runop('save',{'request_id':'save-wrong-body-hash','action':'update','id':entry_id,'expected_revision':1,'body_replace':'new','expected_body_sha256':'0'*64});self.assertEqual(wrong_hash['code'],'REVISION_CONFLICT');self.assertEqual(code,m.EXIT['REVISION_CONFLICT'])
        ambiguous,code=self.runop('save',{'request_id':'save-ambiguous-patch','action':'update','id':entry_id,'expected_revision':1,'body_patch':{'old':'repeat','new':'once'}});self.assertEqual(ambiguous['code'],'PATCH_NOT_UNIQUE');self.assertEqual(code,m.EXIT['PATCH_NOT_UNIQUE'])
        status,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0);self.assertEqual(status['data']['generation'],generation)
        final,code=self.runop('get',{'id':entry_id});self.assertEqual(code,0);self.assertEqual(final['data']['record']['body'],'repeat repeat')
        patched,code=self.runop('save',{'request_id':'save-unique-patch','action':'update','id':entry_id,'expected_revision':1,'body_patch':{'old':'repeat repeat','new':'fixed'}});self.assertEqual(code,0);self.assertEqual(patched['data']['revision'],2)
    def test_unicode_punctuation_data_home_path(self):
        home=Path(self.tmp.name)/'memory #100% 日本語'/'data root'
        context={'host':'codex','project_id':'unicode-path-project','selection':'agent_asserted_host_verified'}
        init={'api_version':1,'op':'maintain','context':context,'params':{'action':'init'}}
        raw,code=m.execute(m.canonical(init),str(home));self.assertEqual(code,0);self.assertEqual(json.loads(raw)['code'],'OK')
        save={'api_version':1,'op':'save','context':context,'params':{'request_id':'unicode-path-save','action':'create','record':{'title':'path test','kind':'fact','body':'日本語 path','provenance':'user_stated'}}}
        raw,code=m.execute(m.canonical(save),str(home));self.assertEqual(code,0);entry_id=json.loads(raw)['data']['id']
        search={'api_version':1,'op':'search','context':context,'params':{'terms':['path'],'fields':['body']}}
        raw,code=m.execute(m.canonical(search),str(home));self.assertEqual(code,0);self.assertEqual(json.loads(raw)['data']['items'][0]['id'],entry_id)
    def test_data_home_relocation_and_isolated_adapter_from_unrelated_cwd(self):
        self.init();saved,code=self.runop('save',{'request_id':'relocation-save','action':'create','record':{'title':'relocation marker','kind':'fact','body':'survives root move','provenance':'user_stated'}});self.assertEqual(code,0,saved)
        old=self.home;moved=Path(self.tmp.name)/'moved memory # percent%';old.rename(moved);self.home=moved
        status,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0,status);self.assertEqual(status['data']['entries'],1)
        term=self._text('survives root move');jobs=Path(self.tmp.name)/'relocated-jobs';jobs.mkdir()
        run=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(moved),'--project-id',self.pid,'--job-parent',str(jobs),'--op','search','--term-file',str(term)],cwd=str(self.tmp.name),capture_output=True,timeout=15)
        self.assertEqual(run.returncode,0,run.stderr.decode(errors='replace'));envelope=json.loads(run.stdout.decode('utf-8'));self.assertEqual(envelope['status'],'OK')
        response=json.loads((Path(envelope['job_path'])/'response.json').read_text(encoding='utf-8'));self.assertEqual(response['data']['returned_count'],1);self.assertFalse(old.exists())
    def test_read_only_core_calls_preserve_database_bytes(self):
        self.init();saved,code=self.runop('save',{'request_id':'readonly-seed','action':'create','record':{'title':'read only','kind':'fact','body':'private marker','provenance':'user_stated'}});self.assertEqual(code,0)
        database=m.root_path(self.home,m.binding_for(m.config_read(self.home),self.host,self.pid)['store_id'])/'memory.sqlite'
        before=m.digest(database.read_bytes())
        requests=[('search',{'terms':['private']}),('get',{'id':saved['data']['id']}),('bootstrap',{}),('maintain',{'action':'status'}),('maintain',{'action':'validate'})]
        for op,params in requests:
            result,code=self.runop(op,params);self.assertEqual(code,0,result);self.assertEqual(result['status'],'OK',result)
        self.assertEqual(m.digest(database.read_bytes()),before)
    def test_backup_output_unavailable_does_not_mutate_source(self):
        self.init();self.runop('save',{'request_id':'backup-failure-seed','action':'create','record':{'title':'backup source','kind':'fact','body':'stable','provenance':'user_stated'}})
        store_id=m.binding_for(m.config_read(self.home),self.host,self.pid)['store_id'];database=m.root_path(self.home,store_id)/'memory.sqlite';before=m.digest(database.read_bytes())
        blocked_parent=Path(self.tmp.name)/'not-a-directory';blocked_parent.write_text('preserve this file',encoding='utf-8')
        result,code=self.runop('maintain',{'action':'backup','output_parent':str(blocked_parent)})
        self.assertEqual(result['code'],'IO_ERROR');self.assertEqual(code,m.EXIT['IO_ERROR']);self.assertEqual(blocked_parent.read_text(encoding='utf-8'),'preserve this file');self.assertEqual(m.digest(database.read_bytes()),before)
    def test_search_views_filters_unicode_and_term_combine(self):
        self.init()
        original='red apple café %_'
        record={'title':'Café東京','kind':'fact','body':original,'provenance':'user_stated','aliases':['ねこ'],'tags':['alpha','beta']}
        created,code=self.runop('save',{'request_id':'search-view-create','action':'create','record':record});self.assertEqual(code,0)
        eid=created['data']['id']
        updated,code=self.runop('save',{'request_id':'search-view-update','action':'update','id':eid,'expected_revision':1,'body_replace':'green pear café %_','expected_body_sha256':m.digest(original.encode())});self.assertEqual(code,0)
        archived={'title':'archived cat','kind':'decision','state':'archived','body':'red apple','provenance':'user_stated','tags':['alpha']}
        other,code=self.runop('save',{'request_id':'search-archived-create','action':'create','record':archived});self.assertEqual(code,0)

        query={'terms':['Café東京'],'match':'exact','fields':['title']}
        current,code=self.runop('search',{**query,'view':'current'});self.assertEqual(code,0);self.assertEqual([(x['id'],x['revision']) for x in current['data']['items']],[(eid,2)])
        history,code=self.runop('search',{**query,'view':'history'});self.assertEqual(code,0);self.assertEqual([(x['id'],x['revision']) for x in history['data']['items']],[(eid,1)])
        all_versions,code=self.runop('search',{**query,'view':'all'});self.assertEqual(code,0);self.assertEqual([(x['id'],x['revision']) for x in all_versions['data']['items']],[(eid,1),(eid,2)])

        nfd,code=self.runop('search',{'terms':['Cafe\u0301東京'],'match':'exact','fields':['title']});self.assertEqual(code,0);self.assertEqual(nfd['data']['returned_count'],0)
        injection,code=self.runop('search',{'terms':["' OR 1=1 --"],'match':'contains'});self.assertEqual(code,0);self.assertEqual(injection['data']['returned_count'],0)
        case_variant,code=self.runop('search',{'terms':['café東京'],'match':'exact','fields':['title']});self.assertEqual(code,0);self.assertEqual(case_variant['data']['returned_count'],0)
        tags,code=self.runop('search',{'filters':{'tags':['alpha','beta']}});self.assertEqual(code,0);self.assertEqual([x['id'] for x in tags['data']['items']],[eid])
        missing_tag,code=self.runop('search',{'filters':{'tags':['alpha','missing']}});self.assertEqual(code,0);self.assertEqual(missing_tag['data']['returned_count'],0)
        default_state,code=self.runop('search',{'terms':['apple'],'fields':['body'],'view':'all'});self.assertEqual(code,0);self.assertIn(eid,[x['id'] for x in default_state['data']['items']]);self.assertNotIn(other['data']['id'],[x['id'] for x in default_state['data']['items']])
        archived_result,code=self.runop('search',{'terms':['apple'],'fields':['body'],'filters':{'state':['archived'],'kind':['decision']}});self.assertEqual(code,0);self.assertEqual([x['id'] for x in archived_result['data']['items']],[other['data']['id']])

        all_terms,code=self.runop('search',{'terms':['Café','pear'],'fields':['title','body'],'combine':'all'});self.assertEqual(code,0);self.assertIn(eid,[x['id'] for x in all_terms['data']['items']])
        any_terms,code=self.runop('search',{'terms':['Café','apple'],'fields':['title','body'],'combine':'any','filters':{'state':['active','archived']}});self.assertEqual(code,0);self.assertEqual({x['id'] for x in any_terms['data']['items']},{eid,other['data']['id']})
        future,code=self.runop('search',{'filters':{'updated_from':'2099-01-01T00:00:00Z'}});self.assertEqual(code,0);self.assertEqual(future['data']['returned_count'],0)
        before,code=self.runop('search',{'filters':{'updated_before':'2000-01-01T00:00:00Z'}});self.assertEqual(code,0);self.assertEqual(before['data']['returned_count'],0)
        old_from,code=self.runop('search',{'filters':{'updated_from':'1999-12-31T19:00:00-05:00'}});self.assertEqual(code,0);self.assertEqual({x['id'] for x in old_from['data']['items']},{eid})
        no_timezone,code=self.runop('search',{'filters':{'updated_from':'2026-10-31T00:00:00'}});self.assertEqual(no_timezone['code'],'INVALID_QUERY');self.assertEqual(code,m.EXIT['INVALID_QUERY'])
        unknown,code=self.runop('search',{'filters':{'owner':['x']}});self.assertEqual(unknown['code'],'UNSUPPORTED_FILTER');self.assertEqual(code,m.EXIT['UNSUPPORTED_FILTER'])
    def test_search_cursor_pages_and_rejects_changed_scope(self):
        self.init();ids=set()
        for index in range(3):
            result,code=self.runop('save',{'request_id':f'cursor-create-{index}','action':'create','record':{'title':f'item-{index}','kind':'fact','body':'cursor token','provenance':'user_stated'}})
            self.assertEqual(code,0);ids.add(result['data']['id'])
        query={'terms':['cursor'],'fields':['body'],'limit':1}
        page,code=self.runop('search',query);self.assertEqual(code,0);self.assertEqual(page['data']['returned_count'],1);self.assertIsNotNone(page['next'])
        query_changed,code=self.runop('search',{**query,'terms':['different'],'cursor':page['next']});self.assertEqual(query_changed['code'],'STALE_CURSOR');self.assertEqual(code,m.EXIT['STALE_CURSOR'])
        seen=set();cursor=None
        while True:
            params=dict(query)
            if cursor:params['cursor']=cursor
            result,code=self.runop('search',params);self.assertEqual(code,0);seen.update(item['id'] for item in result['data']['items']);cursor=result['next']
            if cursor is None:break
        self.assertEqual(seen,ids)
        stale_cursor=page['next'];extra,code=self.runop('save',{'request_id':'cursor-generation-change','action':'create','record':{'title':'item-new','kind':'fact','body':'cursor token','provenance':'user_stated'}});self.assertEqual(code,0)
        stale,code=self.runop('search',{**query,'cursor':stale_cursor});self.assertEqual(stale['code'],'STALE_CURSOR');self.assertEqual(code,m.EXIT['STALE_CURSOR'])
    def test_required_bootstrap_and_reindex_cursor_generation(self):
        _,code=self.runop('maintain',{'action':'init','initial_policies':[{'title':'policy-a','kind':'policy','state':'active','required':True,'body':'必須A','provenance':'user_stated'},{'title':'policy-b','kind':'policy','state':'active','required':True,'body':'必須B','provenance':'user_stated'}]});self.assertEqual(code,0)
        b,code=self.runop('bootstrap',{});self.assertEqual(code,0);self.assertTrue(b['data']['items'])
        first,code=self.runop('get',{'part':'required','limit':1});self.assertEqual(code,0);self.assertIsNotNone(first['next'])
        _,code=self.runop('maintain',{'action':'reindex'});self.assertEqual(code,0)
        stale,code=self.runop('get',{'part':'required','limit':1,'cursor':first['next']});self.assertEqual(stale['code'],'STALE_CURSOR');self.assertEqual(code,3)
        status,code=self.runop('maintain',{'action':'validate'});self.assertEqual(code,0);self.assertTrue(status['data']['valid'])
    def test_required_bootstrap_empty_set_is_complete(self):
        self.init();boot,code=self.runop('bootstrap',{});self.assertEqual(code,0);self.assertEqual(boot['status'],'OK');self.assertEqual(boot['data']['items'],[]);self.assertEqual(boot['data']['required_remaining'],0);self.assertIsNone(boot['next'])
    def test_oversized_required_policy_routes_to_partial_get(self):
        body='大'*200000;self.runop('maintain',{'action':'init','initial_policies':[{'title':'large required','kind':'policy','state':'active','provenance':'user_stated','required':True,'body':body}]})
        boot,code=self.runop('bootstrap',{});self.assertEqual(code,0);self.assertEqual(boot['status'],'INCOMPLETE');self.assertEqual(boot['code'],'REQUIRED_CONTEXT_PENDING');self.assertEqual(boot['data']['required_remaining'],1)
        item=boot['data']['items'][0];self.assertTrue(item['body_omitted']);self.assertEqual(item['body_bytes'],len(body.encode()));self.assertEqual(item['body_sha256'],m.digest(body.encode()))
        listed,code=self.runop('get',{'part':'required','limit':1,'budget_bytes':2048});self.assertEqual(code,0);self.assertTrue(listed['data']['items'][0]['body_omitted']);self.assertEqual(listed['data']['total_remaining'],1)
        first,code=self.runop('get',{'id':item['id'],'part':'body','budget_bytes':8192});self.assertEqual(code,0);self.assertEqual(first['data']['record']['full_body_bytes'],len(body.encode()));self.assertIsNotNone(first['next']);self.assertEqual(first['data']['record']['body_sha256'],m.digest(body.encode()))
    def test_required_page_count_tracks_cursor_remaining(self):
        policies=[{'title':f'required-{i}','kind':'policy','state':'active','provenance':'user_stated','required':True,'body':f'policy body {i}'} for i in range(3)]
        self.runop('maintain',{'action':'init','initial_policies':policies});first,code=self.runop('get',{'part':'required','limit':1});self.assertEqual(code,0);self.assertEqual(first['data']['total_remaining'],3);self.assertIsNotNone(first['next'])
        second,code=self.runop('get',{'part':'required','limit':1,'cursor':first['next']});self.assertEqual(code,0);self.assertEqual(second['data']['total_remaining'],2);self.assertIsNotNone(second['next'])
    def test_bootstrap_pages_10000_required_policy_set(self):
        self.init();sid=m.config_read(self.home)['bindings'][0]['store_id'];db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite');db.execute('BEGIN IMMEDIATE')
        for index in range(10000):
            record=m.validate_record({'title':f'required policy {index:04d}','kind':'policy','state':'active','provenance':'user_stated','required':True,'priority':index%100,'summary':'fixture','body':f'mandatory instruction {index:04d}','aliases':[],'tags':[],'sources':[]})
            m._create(db,record)
        db.execute('UPDATE store_meta SET generation=1 WHERE singleton=1');db.commit();db.close()
        cursor=None;seen=set();remaining=10000;page_count=0
        while True:
            params={} if cursor is None else {'cursor':cursor}
            page,code=self.runop('bootstrap',params);self.assertEqual(code,0,page);items=page['data']['items']
            ids={item['id'] for item in items};self.assertEqual(len(ids),len(items));self.assertFalse(seen & ids)
            seen.update(ids);remaining-=len(items);self.assertEqual(page['data']['required_remaining'],remaining);page_count+=1
            cursor=page['next']
            if cursor is None:break
        self.assertEqual(len(seen),10000);self.assertEqual(remaining,0);self.assertGreater(page_count,2);self.assertEqual(page['status'],'OK')
    def test_bootstrap_pagination_preserves_prior_omissions(self):
        policies=[{'title':'large-first','kind':'policy','state':'active','provenance':'user_stated','required':True,'priority':0,'body':'大'*3000},{'title':'small-second','kind':'policy','state':'active','provenance':'user_stated','required':True,'priority':1,'body':'small body'}]
        self.runop('maintain',{'action':'init','initial_policies':policies})
        first,code=self.runop('bootstrap',{'budget_bytes':2048});self.assertEqual(code,0);self.assertEqual(first['status'],'INCOMPLETE');self.assertEqual(first['data']['required_remaining'],2);self.assertTrue(first['data']['items'][0]['body_omitted']);self.assertIsNotNone(first['next'])
        second,code=self.runop('bootstrap',{'budget_bytes':2048,'cursor':first['next']});self.assertEqual(code,0);self.assertEqual(second['status'],'INCOMPLETE');self.assertEqual(second['code'],'REQUIRED_CONTEXT_PENDING');self.assertEqual(second['data']['required_remaining'],1);self.assertEqual(second['data']['items'][0]['body'],'small body');self.assertIsNone(second['next'])
    def test_bootstrap_small_budget_and_multi_page_completion(self):
        self.init();empty,code=self.runop('bootstrap',{'budget_bytes':2048});self.assertEqual(code,0);self.assertEqual(empty['status'],'OK');self.assertIsNone(empty['next'])
        for i in range(20):
            rec={'title':f'p{i:02}','kind':'policy','state':'active','provenance':'user_stated','required':True,'priority':i,'body':'b'*120}
            created,code=self.runop('save',{'request_id':f'page-policy-{i}','action':'create','record':rec});self.assertEqual(code,0)
        cursor=None;seen=[];remaining=[]
        while True:
            params={'budget_bytes':2048}
            if cursor:params['cursor']=cursor
            page,code=self.runop('bootstrap',params);self.assertEqual(code,0);self.assertLessEqual(len(m.response_bytes(page)),2048);seen.extend(item['id'] for item in page['data']['items']);remaining.append(page['data']['required_remaining']);cursor=page['next']
            if cursor is None:break
        self.assertEqual(len(seen),20);self.assertEqual(len(set(seen)),20);self.assertEqual(remaining[-1],0);self.assertEqual(page['status'],'OK')
    def test_strict_json_and_bad_record(self):
        raw=b'{"x":1,"x":2}'
        out,code=m.execute(raw,str(self.home));self.assertEqual(json.loads(out)['code'],'INVALID_REQUEST')
        self.init()
        out,code=self.runop('save',{'request_id':'bad','action':'create','record':{'title':'x','kind':'fact','body':'y','provenance':'user_stated','required':1}})
        self.assertEqual(out['code'],'INVALID_RECORD');self.assertEqual(code,1)
        out,code=self.runop('save',{'request_id':'unverified-without-source','action':'create','record':{'title':'x','kind':'fact','body':'y','provenance':'machine_verified'}})
        self.assertEqual(out['code'],'INVALID_RECORD');self.assertEqual(code,1)
    def test_record_utf8_byte_limits_at_boundaries(self):
        record={'title':'漢'*85+'a','kind':'reference','body':'x'*m.MAX_BODY,'provenance':'user_stated','summary':'s'*512}
        validated=m.validate_record(record);self.assertEqual(len(validated['title'].encode('utf-8')),256);self.assertEqual(len(validated['body'].encode('utf-8')),m.MAX_BODY);self.assertEqual(len(validated['summary'].encode('utf-8')),512)
        for changed in ({**record,'title':'漢'*85+'ab'},{**record,'summary':'s'*513},{**record,'body':'x'*(m.MAX_BODY+1)}):
            with self.assertRaises(m.Fault):m.validate_record(changed)
    def test_record_collection_counts_and_metadata_cap(self):
        base={'title':'limits','kind':'reference','body':'b','provenance':'user_stated','aliases':[f'a{i}' for i in range(16)],'tags':[f't{i}' for i in range(16)],'sources':[{'type':'observation','locator':f'l{i}','note':'n'} for i in range(8)]}
        self.assertEqual(len(m.validate_record(base)['sources']),8)
        for changed in ({**base,'aliases':base['aliases']+['overflow']},{**base,'tags':base['tags']+['overflow']},{**base,'sources':base['sources']+[{'type':'observation','locator':'overflow'}]}):
            with self.assertRaises(m.Fault):m.validate_record(changed)
        huge_sources=[{'type':'observation','locator':'l'*1024,'note':'n'*256} for _ in range(8)]
        with self.assertRaises(m.Fault) as raised:m.validate_record({**base,'aliases':[],'tags':[],'sources':huge_sources})
        self.assertEqual(raised.exception.code,'METADATA_TOO_LARGE')
    def test_fixed_revision_body_cursor_survives_update(self):
        self.init();body='猫😀é' * 1400
        saved,code=self.runop('save',{'request_id':'long-create','action':'create','record':{'title':'long','kind':'reference','body':body,'provenance':'user_stated'}})
        self.assertEqual(code,0);eid=saved['data']['id'];pieces=[];cursor=None
        while True:
            params={'id':eid,'revision':1,'budget_bytes':2048}
            if cursor:params={'cursor':cursor,'budget_bytes':2048}
            page,code=self.runop('get',params);self.assertEqual(code,0);pieces.append(page['data']['record']['body']);cursor=page['next']
            if cursor is None:break
            if len(pieces)==1:
                changed,code=self.runop('save',{'request_id':'long-update','action':'update','id':eid,'expected_revision':1,'body_replace':'new body','expected_body_sha256':m.digest(body.encode())})
                self.assertEqual(code,0);self.assertEqual(changed['data']['revision'],2)
        self.assertEqual(''.join(pieces),body)
    def test_runtime_only_doctor_without_scope(self):
        out,code=m.execute(b'{"api_version":1,"op":"maintain","params":{"action":"doctor","runtime_only":true}}',str(self.home))
        value=json.loads(out);self.assertEqual(code,0);self.assertEqual(value['status'],'OK');self.assertIsNone(value['store_id']);self.assertFalse(value['data']['project_confirmed']);self.assertFalse(self.home.exists())
    def test_runtime_minimums_gate_operations(self):
        from unittest.mock import patch
        with patch.object(m.sqlite3,'sqlite_version_info',(3,34,9)):
            result,code=self.runop('search',{'terms':['x']})
            self.assertEqual(result['code'],'RUNTIME_UNSUPPORTED');self.assertEqual(code,m.EXIT['RUNTIME_UNSUPPORTED'])
            doctor,code=m.execute(b'{"api_version":1,"op":"maintain","params":{"action":"doctor","runtime_only":true}}',str(self.home))
            self.assertEqual(json.loads(doctor)['code'],'RUNTIME_UNSUPPORTED');self.assertEqual(code,m.EXIT['RUNTIME_UNSUPPORTED'])
        with patch.object(m.sys,'version_info',(3,10,13)):
            result,code=self.runop('search',{'terms':['x']});self.assertEqual(result['code'],'RUNTIME_UNSUPPORTED');self.assertEqual(code,m.EXIT['RUNTIME_UNSUPPORTED'])
        with patch.object(m.sys,'version_info',(3,11,0)),patch.object(m.sqlite3,'sqlite_version_info',(3,35,0)):
            self.assertTrue(m.runtime_minimums_met())
    def test_adapter_timeout_tracks_maintenance_deadline(self):
        from adapter_common import operation_timeout,canonical
        req=Path(self.tmp.name)/'request.json'
        for params,expected in (({'action':'export'},65),({'action':'import','deadline_sec':600},605),({'action':'validate'},65),({'action':'status'},30),({'action':'reindex','deadline_sec':True},30)):
            req.write_bytes(canonical({'api_version':1,'op':'maintain','context':{},'params':params})+b'\n')
            self.assertEqual(operation_timeout(req),expected)
    def test_cross_process_config_lock_timeout_and_retry(self):
        self.init()
        code_text=('import sys,time; from pathlib import Path; sys.path.insert(0,sys.argv[1]); import memory_core as m; '
                   'f=m.acquire_lock(Path(sys.argv[2])); print("LOCK_HELD",flush=True); time.sleep(3); m.release_lock(f)')
        holder=subprocess.Popen([sys.executable,'-I','-B','-c',code_text,str(CORE.parent),str(m.lock_path(self.home))],
                                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(),'LOCK_HELD')
            req={'api_version':1,'op':'maintain','context':{'host':self.host,'project_id':'second-project','selection':'agent_asserted_host_verified'},'params':{'action':'init'}}
            started=m.time.monotonic();raw,result_code=m.execute(m.canonical(req),str(self.home));elapsed=m.time.monotonic()-started
            result=json.loads(raw)
            self.assertEqual(result['code'],'CONFIG_BUSY');self.assertEqual(result_code,m.EXIT['CONFIG_BUSY'])
            self.assertGreaterEqual(elapsed,1.8);self.assertLess(elapsed,3.2)
        finally:
            holder.terminate();holder.communicate(timeout=5)
        raw,code=m.execute(m.canonical(req),str(self.home));retried=json.loads(raw)
        self.assertEqual(code,0,retried);self.assertEqual(retried['status'],'OK')
    def test_sqlite_writer_lock_timeout_and_exact_retry(self):
        self.init();sid=m.config_read(self.home)['bindings'][0]['store_id'];database=m.root_path(self.home,sid)/'memory.sqlite'
        code_text=('import sqlite3,sys,time; c=sqlite3.connect(sys.argv[1],timeout=1,isolation_level=None); '
                   'c.execute("BEGIN IMMEDIATE"); print("LOCK_HELD",flush=True); time.sleep(3); c.execute("ROLLBACK"); c.close()')
        holder=subprocess.Popen([sys.executable,'-I','-B','-c',code_text,str(database)],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        request=self.req('save',{'request_id':'sqlite-busy-retry','action':'create','record':{'title':'retry after busy','kind':'fact','body':'one receipt','provenance':'user_stated'}})
        try:
            self.assertEqual(holder.stdout.readline().strip(),'LOCK_HELD')
            started=m.time.monotonic();raw,result_code=m.execute(m.canonical(request),str(self.home));elapsed=m.time.monotonic()-started;result=json.loads(raw)
            self.assertEqual(result['code'],'STORE_BUSY');self.assertEqual(result_code,m.EXIT['STORE_BUSY']);self.assertGreaterEqual(elapsed,1.8);self.assertLess(elapsed,3.2)
        finally:
            holder.terminate();holder.communicate(timeout=5)
        raw,code=m.execute(m.canonical(request),str(self.home));retried=json.loads(raw);self.assertEqual(code,0,retried);self.assertEqual(retried['code'],'OK');self.assertFalse(retried['data']['replayed'])
        raw,code=m.execute(m.canonical(request),str(self.home));replayed=json.loads(raw);self.assertEqual(code,0,replayed);self.assertTrue(replayed['data']['replayed'])
    def test_adapter_timeout_kills_stalled_core_process(self):
        from adapter_common import invoke,canonical
        core=Path(self.tmp.name)/'slow_core.py';marker=Path(self.tmp.name)/'late-marker'
        core.write_text('import pathlib,time; time.sleep(1.5); pathlib.Path('+repr(str(marker))+').write_text("late")\n',encoding='utf-8')
        request=Path(self.tmp.name)/'request.json';request.write_bytes(canonical({'api_version':1})+b'\n')
        response=Path(self.tmp.name)/'response.json';stderr=Path(self.tmp.name)/'stderr.log'
        started=m.time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):invoke(core,self.home,request,response,stderr,timeout=0.15)
        elapsed=m.time.monotonic()-started
        self.assertLess(elapsed,1.2);self.assertTrue(response.exists());self.assertEqual(response.read_bytes(),b'')
        m.time.sleep(1.6);self.assertFalse(marker.exists())
    def test_normal_operation_deadline_fails_closed(self):
        self.init();old=m.NORMAL_DEADLINE_SEC;m.NORMAL_DEADLINE_SEC=0
        try:
            result,code=self.runop('search',{'terms':['not-present']})
        finally:m.NORMAL_DEADLINE_SEC=old
        self.assertEqual(result['code'],'TIME_BUDGET_EXCEEDED');self.assertEqual(code,m.EXIT['TIME_BUDGET_EXCEEDED']);self.assertIsNone(result['data'])
    def test_maintenance_deadline_fails_before_mutation(self):
        from unittest.mock import patch
        self.init();before,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0);generation=before['data']['generation']
        with patch.object(m.time,'monotonic',side_effect=[100.0,102.0]):
            result,code=self.runop('maintain',{'action':'reindex','deadline_sec':1})
        self.assertEqual(result['code'],'TIME_BUDGET_EXCEEDED');self.assertEqual(code,m.EXIT['TIME_BUDGET_EXCEEDED'])
        after,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0,after);self.assertEqual(after['data']['generation'],generation,after)
        for invalid in (0,-1,601,3601,True,1.5):
            result,code=self.runop('maintain',{'action':'reindex','deadline_sec':invalid})
            self.assertEqual(result['code'],'INVALID_PARAMS');self.assertEqual(code,m.EXIT['INVALID_PARAMS'])
    def test_runtime_database_pragmas_and_unknown_schema_fail_closed(self):
        self.init();status,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0,status);dbpath=m.root_path(self.home,status['store_id'])/'memory.sqlite'
        conn=m.connect(dbpath);self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0],1);self.assertEqual(conn.execute('PRAGMA synchronous').fetchone()[0],2);self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0].lower(),'delete');conn.close()
        direct=__import__('sqlite3').connect(dbpath);direct.execute('PRAGMA user_version=999');direct.commit();direct.close();before=m.digest(dbpath.read_bytes())
        refused,code=self.runop('maintain',{'action':'status'});self.assertEqual(refused['code'],'SCHEMA_UNSUPPORTED');self.assertEqual(code,m.EXIT['SCHEMA_UNSUPPORTED']);self.assertEqual(m.digest(dbpath.read_bytes()),before)
    def test_save_deadline_rolls_back_before_commit(self):
        from unittest.mock import patch
        self.init();before,code=self.runop('maintain',{'action':'status'});generation=before['data']['generation']
        record={'title':'deadline','kind':'fact','body':'must rollback','provenance':'user_stated'}
        with patch.object(m.time,'monotonic',side_effect=[10.0,10.0,16.0]):
            result,code=self.runop('save',{'request_id':'deadline-save','action':'create','record':record})
        self.assertEqual(result['code'],'TIME_BUDGET_EXCEEDED');self.assertEqual(code,m.EXIT['TIME_BUDGET_EXCEEDED'])
        after,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0);self.assertEqual(after['data']['generation'],generation);self.assertEqual(after['data']['entries'],0)
    def test_legacy_binary_cursor_export_import_and_tamper_refusal(self):
        self.init();cfg=m.config_read(self.home);sid=cfg['bindings'][0]['store_id'];raw=bytes((i*29)%256 for i in range(12000))
        db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite')
        db.execute('INSERT INTO legacy_sources VALUES(?,?,?,?,?,?,?,?,?,?,?)',('a'*32,'bam_v07','facts.md',raw,m.digest(raw),'missing',None,None,None,'untracked',m.utcnow()))
        db.execute('UPDATE store_meta SET legacy_review_pending=1');db.commit();db.close()
        offset=0;parts=[];cursor=None
        while True:
            params={'part':'legacy','source_id':'a'*32,'budget_bytes':2048}
            if cursor:params={'part':'legacy','cursor':cursor,'budget_bytes':2048}
            page,code=self.runop('get',params);self.assertEqual(code,0,page);data=page['data'];self.assertEqual(data['offset_bytes'],offset)
            chunk=__import__('base64').b64decode(data['data_base64']);parts.append(chunk);offset+=len(chunk);cursor=page['next']
            if cursor is None:break
        self.assertEqual(b''.join(parts),raw)
        exported,code=self.runop('maintain',{'action':'export'});self.assertEqual(code,0);root=Path(exported['data']['export_dir'])
        imported,code=self.runop('maintain',{'action':'import','format':'export','input_path':str(root)});self.assertEqual(code,0,imported)
        stage=Path(m.root_path(self.home,imported['data']['stage_store_id']))/'memory.sqlite';db=__import__('sqlite3').connect(stage);self.assertEqual(db.execute('SELECT raw_bytes FROM legacy_sources WHERE source_id=?',('a'*32,)).fetchone()[0],raw);db.close()
        self.assertTrue((root/'metadata.json').is_file());self.assertTrue((root/'readable.md').is_file())
        files=list((root/'legacy').glob('*.bin'));self.assertEqual(len(files),1)
        extra=root/'unexpected.txt';extra.write_text('extra',encoding='utf-8')
        refused,code=self.runop('maintain',{'action':'import','format':'export','input_path':str(root)});self.assertEqual(refused['code'],'INTEGRITY_FAILED');self.assertEqual(code,4)
        extra.unlink();files[0].unlink()
        refused,code=self.runop('maintain',{'action':'import','format':'export','input_path':str(root)});self.assertEqual(refused['code'],'INTEGRITY_FAILED');self.assertEqual(code,4)
        files[0].write_bytes(raw);files[0].write_bytes(b'tampered')
        refused,code=self.runop('maintain',{'action':'import','format':'export','input_path':str(root)});self.assertEqual(refused['code'],'INTEGRITY_FAILED');self.assertEqual(code,4)
    def test_migration_review_complete_exact_source_coverage(self):
        self.init();cfg=m.config_read(self.home);sid=cfg['bindings'][0]['store_id'];db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite')
        raw=b'legacy evidence';db.execute('INSERT INTO legacy_sources VALUES(?,?,?,?,?,?,?,?,?,?,?)',('b'*32,'codex_v02','facts.md',raw,m.digest(raw),'missing',None,None,None,'untracked',m.utcnow()));db.execute('UPDATE store_meta SET legacy_review_pending=1,generation=1');db.commit();db.close()
        report={'report_version':1,'store_id':sid,'incarnation_id':m.config_read(self.home)['bindings'][0]['store_id'],'sources':[{'source_id':'b'*32,'status':'reviewed','entry_ids':[],'note':'reviewed in test'}]}
        db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite');inc=db.execute('SELECT incarnation_id FROM store_meta').fetchone()[0];db.close();report['incarnation_id']=inc
        rp=Path(self.tmp.name)/'review.json';rp.write_bytes(m.canonical(report)+b'\n');params={'action':'migrate','phase':'review-complete','review_report_path':str(rp),'review_report_sha256':m.digest(rp.read_bytes())}
        done,code=self.runop('maintain',params);self.assertEqual(code,0,done);self.assertEqual(done['data']['generation'],2)
        again,code=self.runop('maintain',params);self.assertEqual(code,0);self.assertEqual(again['code'],'NO_CHANGE');self.assertEqual(again['data']['generation'],2)
    def test_codex_v02_migration_creates_unbound_stage(self):
        self.init();source=Path(self.tmp.name)/'legacy';(source/'canonical').mkdir(parents=True);(source/'optional').mkdir()
        content='方針と記憶の内容\n'*8;file=source/'canonical'/'facts.md';file.write_text(content,encoding='utf-8',newline='')
        optional=source/'optional'/'notes.md';optional.write_text('optional text\n',encoding='utf-8',newline='')
        manifest=('version = "0.2"\ncanonical_sources = ["canonical/facts.md"]\ndefault_read_order = ["canonical/facts.md"]\noptional_sources = ["optional/notes.md"]\n[integrity]\n"canonical/facts.md" = "'+m.digest(file.read_bytes())+'"\n').encode()
        (source/'manifest.toml').write_bytes(manifest)
        source_before=self.tree_hashes(source)
        staged,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(source),'source_format':'codex_v02'})
        self.assertEqual(self.tree_hashes(source),source_before)
        self.assertEqual(code,0,staged);stage=staged['data']['stage_store_id'];self.assertEqual(staged['store_id'],stage);self.assertTrue(staged['data']['legacy_review_pending']);self.assertFalse(staged['data']['binding_changed'])
        self.assertEqual(m.config_read(self.home)['bindings'][0]['store_id'],self.runop('maintain',{'action':'status'})[0]['store_id'])
        db=__import__('sqlite3').connect(m.root_path(self.home,stage)/'memory.sqlite');rows=db.execute('SELECT source_id,relative_path,raw_sha256 FROM legacy_sources ORDER BY relative_path').fetchall();entries=db.execute('SELECT entry_id,state,provenance,body,sources_json FROM current_records').fetchall();self.assertEqual(len(rows),3);self.assertEqual(len(entries),2);self.assertTrue(all((entry[1],entry[2])==('archived','unverified') for entry in entries));self.assertEqual({entry[3] for entry in entries},{content,'optional text\n'});db.close()
        report={'report_version':1,'store_id':stage,'incarnation_id':None,'sources':[{'source_id':row[0],'status':'reviewed','entry_ids':[entry[0] for entry in entries if row[0] in entry[4]],'note':'reviewed'} for row in rows]}
        db=__import__('sqlite3').connect(m.root_path(self.home,stage)/'memory.sqlite');report['incarnation_id']=db.execute('SELECT incarnation_id FROM store_meta').fetchone()[0];db.close()
        rp=Path(self.tmp.name)/'migration-review.json';rp.write_bytes(m.canonical(report)+b'\n')
        finished,code=self.runop('maintain',{'action':'migrate','phase':'review-complete','target_store_id':stage,'review_report_path':str(rp),'review_report_sha256':m.digest(rp.read_bytes())})
        self.assertEqual(code,0,finished);self.assertEqual(finished['store_id'],stage);self.assertFalse(finished['data']['legacy_review_pending'])
    def test_codex_migration_crlf_bom_unicode_split_invalid_raw_and_source_change(self):
        from unittest.mock import patch
        self.init();root=Path(self.tmp.name)/'codex-migration-boundaries';(root/'canonical').mkdir(parents=True)
        content='\ufeffheader\r\n'+('猫🙂' * 180000)+'\r\nend\r\n';raw=content.encode('utf-8')
        valid=root/'canonical'/'facts.md';valid.write_bytes(raw);invalid_bytes=b'raw-only\xff\x00';invalid=root/'canonical'/'invalid.md';invalid.write_bytes(invalid_bytes)
        manifest=('version = "0.2"\r\ncanonical_sources = ["canonical/facts.md", "canonical/invalid.md"]\r\ndefault_read_order = ["canonical/facts.md"]\r\n\r\n[integrity]\r\n"canonical/facts.md" = "'+m.digest(raw)+'"\r\n"canonical/invalid.md" = "'+m.digest(invalid_bytes)+'"\r\n').encode('utf-8')
        (root/'manifest.toml').write_bytes(manifest);before=self.tree_hashes(root)
        staged,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(root),'source_format':'codex_v02'})
        self.assertEqual(code,0,staged);self.assertEqual(self.tree_hashes(root),before);self.assertEqual(staged['data']['raw_only_paths'],['canonical/invalid.md'])
        sid=staged['data']['stage_store_id'];db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite')
        rows={rel:(rid,blob,sha) for rid,rel,blob,sha in db.execute('SELECT source_id,relative_path,raw_bytes,raw_sha256 FROM legacy_sources')}
        self.assertEqual(rows['canonical/facts.md'][1],raw);self.assertEqual(rows['canonical/facts.md'][2],m.digest(raw));self.assertEqual(rows['canonical/invalid.md'][1],invalid_bytes)
        parts=[]
        for sources_json,body in db.execute('SELECT sources_json,body FROM current_records'):
            src=json.loads(sources_json)[0]
            if src['locator']==rows['canonical/facts.md'][0]:parts.append((int(src['note'].rsplit(' ',1)[1]),body))
        db.close();parts.sort();self.assertGreaterEqual(len(parts),2);self.assertTrue(all(len(body.encode('utf-8'))<=m.MAX_BODY for _,body in parts));self.assertEqual(''.join(body for _,body in parts),content)
        changed_root=Path(self.tmp.name)/'codex-source-changes';(changed_root/'canonical').mkdir(parents=True);change_file=changed_root/'canonical'/'facts.md';change_file.write_bytes(b'initial\r\n')
        change_manifest=('version = "0.2"\r\ncanonical_sources = ["canonical/facts.md"]\r\n[integrity]\r\n"canonical/facts.md" = "'+m.digest(b'initial\r\n')+'"\r\n').encode();(changed_root/'manifest.toml').write_bytes(change_manifest)
        old_binding=m.config_read(self.home)['bindings'][0]['store_id'];original_file_hash=m.file_hash;calls={'n':0};source_stat=change_file.stat()
        def change_same_size_and_mtime(path,deadline=None):
            if Path(path)==change_file:
                calls['n']+=1
                if calls['n']==2:
                    change_file.write_bytes(b'CHANGED\r\n');os.utime(change_file,ns=(source_stat.st_atime_ns,source_stat.st_mtime_ns))
            return original_file_hash(path,deadline)
        with patch.object(m,'file_hash',side_effect=change_same_size_and_mtime):
            refused,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(changed_root),'source_format':'codex_v02'})
        self.assertEqual(refused['code'],'SOURCE_CHANGED');self.assertEqual(code,m.EXIT['SOURCE_CHANGED']);self.assertEqual(m.config_read(self.home)['bindings'][0]['store_id'],old_binding)
    def test_migration_single_file_cap_rejects_without_binding_or_stage(self):
        self.init();root=Path(self.tmp.name)/'oversized-migration';(root/'canonical').mkdir(parents=True);large=root/'canonical'/'facts.md'
        with large.open('wb') as stream:stream.truncate(64*1024*1024+1)
        (root/'manifest.toml').write_text('version = "0.2"\ncanonical_sources = ["canonical/facts.md"]\n[integrity]\n"canonical/facts.md" = "'+'0'*64+'"\n',encoding='utf-8')
        old_binding=m.config_read(self.home)['bindings'][0]['store_id'];old_stores=set((self.home/'stores').iterdir())
        refused,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(root),'source_format':'codex_v02'})
        self.assertEqual(refused['code'],'LEGACY_FILE_TOO_LARGE');self.assertEqual(code,m.EXIT['LEGACY_FILE_TOO_LARGE']);self.assertEqual(m.config_read(self.home)['bindings'][0]['store_id'],old_binding);self.assertEqual(set((self.home/'stores').iterdir()),old_stores)
    def test_bam_v07_migration_preserves_raw_manifest_and_stages_text(self):
        self.init();root=Path(self.tmp.name)/'bam-v07';original=self.make_bam_v07_root(root,wrong_hash_path='canonical/profile.md')
        source_before=self.tree_hashes(root)
        initial=m.config_read(self.home)['bindings'][0]['store_id']
        staged,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(root),'source_format':'bam_v07'})
        self.assertEqual(self.tree_hashes(root),source_before)
        self.assertEqual(code,0,staged);self.assertEqual(staged['data']['source_files'],10);self.assertEqual(staged['data']['semantic_entries'],7);self.assertEqual(staged['data']['raw_only_paths'],['decisions/decisions.md']);self.assertFalse(staged['data']['binding_changed'])
        self.assertEqual(m.config_read(self.home)['bindings'][0]['store_id'],initial)
        sid=staged['data']['stage_store_id'];db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite')
        rows={row[0]:row[1:] for row in db.execute('SELECT relative_path,raw_bytes,raw_sha256,declaration_state,declared_sha256,integrity_state FROM legacy_sources')}
        self.assertEqual(set(rows),set(m.BAM_V07_TRACKED)|{'manifest.toml'})
        for rel,raw in original.items():self.assertEqual(rows[rel][0],raw)
        facts=rows['canonical/facts.md'];self.assertEqual(facts[1],m.digest(original['canonical/facts.md']));self.assertEqual((facts[2],facts[4]),('valid','match'))
        mismatch=rows['canonical/profile.md'];self.assertEqual((mismatch[2],mismatch[4]),('valid','mismatch'))
        manifest=rows['manifest.toml'];self.assertEqual((manifest[2],manifest[4]),('missing','untracked'))
        current=list(db.execute('SELECT title,summary,state,provenance FROM current_records'))
        self.assertEqual(len(current),7);self.assertTrue(all(row[2:]==('archived','unverified') for row in current));self.assertFalse(any('runtime/' in row[1] for row in current))
        meta=db.execute('SELECT legacy_review_pending,store_id FROM store_meta').fetchone();self.assertEqual(meta,(1,sid));db.close()
        for rel,raw in original.items():self.assertEqual((root/rel).read_bytes(),raw)
        missing_root=Path(self.tmp.name)/'bam-missing-declaration';self.make_bam_v07_root(missing_root,missing_hash_path='canonical/policy.md')
        staged,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(missing_root),'source_format':'bam_v07'})
        self.assertEqual(code,0,staged);db=__import__('sqlite3').connect(m.root_path(self.home,staged['data']['stage_store_id'])/'memory.sqlite')
        row=db.execute('SELECT declaration_state,integrity_state FROM legacy_sources WHERE relative_path=?',('canonical/policy.md',)).fetchone();self.assertEqual(row,('missing','untracked'));db.close()
    def test_bam_v07_migration_rejects_scope_and_unknown_manifest_paths(self):
        self.init();initial=m.config_read(self.home)['bindings'][0]['store_id'];before=set((self.home/'stores').iterdir())
        chat=Path(self.tmp.name)/'bam-chat';self.make_bam_v07_root(chat,scope='chat')
        rejected,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(chat),'source_format':'bam_v07'})
        self.assertEqual(rejected['code'],'SCOPE_MISMATCH');self.assertEqual(code,m.EXIT['SCOPE_MISMATCH'])
        unknown=Path(self.tmp.name)/'bam-unknown';self.make_bam_v07_root(unknown,extra_path='extra.md')
        rejected,code=self.runop('maintain',{'action':'migrate','phase':'stage','source_root':str(unknown),'source_format':'bam_v07'})
        self.assertEqual(rejected['code'],'INTEGRITY_FAILED');self.assertEqual(code,m.EXIT['INTEGRITY_FAILED'])
        self.assertEqual(set((self.home/'stores').iterdir()),before);self.assertEqual(m.config_read(self.home)['bindings'][0]['store_id'],initial)
    def test_legacy_sync_root_setting_does_not_reject_init(self):
        self.home.mkdir(parents=True,exist_ok=True);m.config_path(self.home).write_bytes(m.canonical({'schema':1,'bindings':[],'sync_roots':[{'provider':'Other','root':str(self.home)}]})+b'\n')
        result,code=self.runop('maintain',{'action':'init'});self.assertEqual(result['code'],'OK');self.assertEqual(code,0);self.assertTrue(m.lock_path(self.home).exists());self.assertTrue((self.home/'stores').exists())
    def test_config_link_within_selected_root_accepted(self):
        self.init();cfg=m.config_path(self.home);saved=self.home/'saved-config.json';cfg.rename(saved)
        try:os.symlink(saved,cfg)
        except OSError as exc:
            saved.rename(cfg);self.skipTest('file symlink unavailable: '+str(exc))
        result,code=self.runop('maintain',{'action':'status'});self.assertEqual(result['code'],'OK');self.assertEqual(code,0)
    def test_code_status_exit_contract_is_complete(self):
        expected={name:item for name,item in m._contract['codes'].items() if item['layer']=='core'}
        self.assertEqual(set(m.EXIT),set(expected))
        self.assertEqual(m.INCOMPLETE,{name for name,item in expected.items() if item['status']=='INCOMPLETE'})
        self.assertEqual(m.EXIT,{name:item['exit'] for name,item in expected.items()})
    def test_readonly_sqlite_error_classification_is_narrow(self):
        simple=__import__('types').SimpleNamespace
        self.assertEqual(m.sqlite_error_code(simple(sqlite_errorname='SQLITE_READONLY_ROLLBACK')),'RECOVERY_REQUIRED')
        self.assertEqual(m.sqlite_error_code(simple(sqlite_errorname='SQLITE_READONLY_CANTLOCK')),'READ_ONLY_OPEN_FAILED')
        self.assertEqual(m.sqlite_error_code(__import__('sqlite3').OperationalError('database is locked')),'STORE_BUSY')
    def test_hot_journal_requires_explicit_recovery(self):
        self.init();status,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0);generation=status['data']['generation'];sid=status['store_id'];db=m.root_path(self.home,sid)/'memory.sqlite'
        conn=__import__('sqlite3').connect(db);conn.execute('BEGIN IMMEDIATE')
        for i in range(400):m._create(conn,m.validate_record({'title':f'crash-{i}','kind':'fact','body':'journal test','provenance':'user_stated'}))
        conn.commit();conn.close()
        script="import os,sqlite3,sys; c=sqlite3.connect(sys.argv[1],isolation_level=None); c.execute('PRAGMA cache_size=1'); c.execute('BEGIN IMMEDIATE'); c.execute('UPDATE entries SET current_revision=99'); os._exit(73)"
        killed=subprocess.run([sys.executable,'-I','-B','-c',script,str(db)],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5)
        self.assertEqual(killed.returncode,73)
        readonly,code=self.runop('maintain',{'action':'status'});self.assertEqual(readonly['code'],'RECOVERY_REQUIRED');self.assertEqual(code,m.EXIT['RECOVERY_REQUIRED'])
        recovered,code=self.runop('maintain',{'action':'recover','mode':'sqlite_journal'});self.assertEqual(code,0,recovered);self.assertEqual(recovered['code'],'OK');self.assertTrue(recovered['data']['validation']['valid'])
        after,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0,after);self.assertEqual(after['data']['generation'],generation,after)
    def test_nonhot_journal_marker_is_cleared_by_explicit_recover(self):
        self.init();status,code=self.runop('maintain',{'action':'status'});generation=status['data']['generation'];sid=status['store_id'];db=m.root_path(self.home,sid)/'memory.sqlite'
        script="import os,sqlite3,sys; c=sqlite3.connect(sys.argv[1],isolation_level=None); c.execute('BEGIN IMMEDIATE'); c.execute('UPDATE store_meta SET generation=generation+7 WHERE singleton=1'); os._exit(73)"
        killed=subprocess.run([sys.executable,'-I','-B','-c',script,str(db)],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5);self.assertEqual(killed.returncode,73)
        blocked,code=self.runop('maintain',{'action':'status'});self.assertEqual(blocked['code'],'RECOVERY_REQUIRED');self.assertEqual(code,m.EXIT['RECOVERY_REQUIRED'])
        recovered,code=self.runop('maintain',{'action':'recover','mode':'sqlite_journal'});self.assertEqual(code,0,recovered);self.assertTrue(recovered['data']['validation']['valid'])
        status,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0,status);self.assertEqual(status['data']['generation'],generation)
    def test_validate_detects_missing_terms_and_malformed_receipt(self):
        self.init();saved,code=self.runop('save',{'request_id':'validate-me','action':'create','record':{'title':'indexed','kind':'fact','body':'body','provenance':'user_stated','aliases':['alias'],'tags':['tag']}});self.assertEqual(code,0)
        sid=m.config_read(self.home)['bindings'][0]['store_id'];db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite')
        db.execute("DELETE FROM terms WHERE term_type='alias'");db.commit();db.close()
        invalid,code=self.runop('maintain',{'action':'validate'});self.assertEqual(invalid['code'],'INTEGRITY_FAILED');self.assertEqual(code,m.EXIT['INTEGRITY_FAILED'])
        repaired,code=self.runop('maintain',{'action':'reindex'});self.assertEqual(code,0,repaired)
        db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite');db.execute('DROP TRIGGER versions_no_update');db.execute("UPDATE versions SET aliases_json='[ \"alias\" ]' WHERE entry_id=?",(saved['data']['id'],));db.commit();db.close()
        invalid,code=self.runop('maintain',{'action':'validate'});self.assertEqual(invalid['code'],'INTEGRITY_FAILED');self.assertEqual(code,m.EXIT['INTEGRITY_FAILED'])
        db=__import__('sqlite3').connect(m.root_path(self.home,sid)/'memory.sqlite');db.execute('DROP TRIGGER receipts_no_update');db.execute("UPDATE receipts SET result_json='{}' WHERE request_id='validate-me'");db.commit();db.close()
        invalid,code=self.runop('maintain',{'action':'validate'});self.assertEqual(invalid['code'],'INTEGRITY_FAILED');self.assertEqual(code,m.EXIT['INTEGRITY_FAILED'])
    def test_concurrent_save_replay_and_revision_cas(self):
        self.init();create=self.req('save',{'request_id':'shared-create','action':'create','record':{'title':'concurrent','kind':'fact','body':'initial','provenance':'user_stated'}})
        def execute(req):
            raw,code=m.execute(m.canonical(req),str(self.home));return json.loads(raw),code
        with ThreadPoolExecutor(max_workers=2) as pool:created=list(pool.map(execute,(create,create)))
        self.assertEqual([item[1] for item in created],[0,0]);ids={item[0]['data']['id'] for item in created};self.assertEqual(len(ids),1);self.assertEqual({item[0]['data']['replayed'] for item in created},{False,True})
        eid=ids.pop();updates=[self.req('save',{'request_id':'race-a','action':'update','id':eid,'expected_revision':1,'body_replace':'A','expected_body_sha256':m.digest(b'initial')}),self.req('save',{'request_id':'race-b','action':'update','id':eid,'expected_revision':1,'body_replace':'B','expected_body_sha256':m.digest(b'initial')})]
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(execute,updates))
        self.assertEqual(sorted(result['code'] for result,_ in results),sorted(('OK','REVISION_CONFLICT')))
        final,code=self.runop('get',{'id':eid});self.assertEqual(code,0);self.assertEqual(final['data']['record']['revision'],2);self.assertIn(final['data']['record']['body'],('A','B'))
    def test_concurrent_projects_are_isolated_in_shared_data_home(self):
        self.init();other='other-project';other_init={'api_version':1,'op':'maintain','context':{'host':self.host,'project_id':other,'selection':'agent_asserted_host_verified'},'params':{'action':'init'}}
        raw,code=m.execute(m.canonical(other_init),str(self.home));second=json.loads(raw);self.assertEqual(code,0,second);self.assertNotEqual(m.config_read(self.home)['bindings'][0]['store_id'],second['store_id'])
        first_req=self.req('save',{'request_id':'project-a','action':'create','record':{'title':'private-a','kind':'fact','body':'scope A marker','provenance':'user_stated'}})
        second_req={'api_version':1,'op':'save','context':{'host':self.host,'project_id':other,'selection':'agent_asserted_host_verified'},'params':{'request_id':'project-b','action':'create','record':{'title':'private-b','kind':'fact','body':'scope B marker','provenance':'user_stated'}}}
        def execute(req):
            payload,exit_code=m.execute(m.canonical(req),str(self.home));return json.loads(payload),exit_code
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(execute,(first_req,second_req)))
        self.assertEqual([r[1] for r in results],[0,0]);
        for project,expected,forbidden in ((self.pid,'scope A marker','scope B marker'),(other,'scope B marker','scope A marker')):
            query={'api_version':1,'op':'search','context':{'host':self.host,'project_id':project,'selection':'agent_asserted_host_verified'},'params':{'terms':[expected]}};found,exit_code=execute(query);self.assertEqual(exit_code,0,found);self.assertEqual(found['data']['returned_count'],1)
            absent={'api_version':1,'op':'search','context':{'host':self.host,'project_id':project,'selection':'agent_asserted_host_verified'},'params':{'terms':[forbidden]}};found,exit_code=execute(absent);self.assertEqual(exit_code,0,found);self.assertEqual(found['data']['returned_count'],0)
    def test_backup_export_import_bind(self):
        self.init()
        rec={'title':'backup','kind':'reference','body':'原文','provenance':'user_stated'}
        self.runop('save',{'request_id':'saved','action':'create','record':rec})
        backup,code=self.runop('maintain',{'action':'backup'});self.assertEqual(code,0)
        exported,code=self.runop('maintain',{'action':'export'});self.assertEqual(code,0)
        imported,code=self.runop('maintain',{'action':'import','format':'sqlite','input_path':backup['data']['file']});self.assertEqual(code,0)
        stage=imported['data']['stage_store_id'];cfg=m.config_read(self.home);old=cfg['bindings'][0]['store_id']
        bound,code=self.runop('maintain',{'action':'bind','expected_old_store_id':old,'binding':{'host':'codex','project_id':self.pid,'store_id':stage,'workspace_reference':'test'}});self.assertEqual(code,0)
        status,code=self.runop('maintain',{'action':'validate'});self.assertEqual(code,0);self.assertTrue(status['data']['valid'])
        listed,code=self.runop('search',{'terms':['原文']});self.assertEqual(code,0);self.assertEqual(listed['data']['returned_count'],1)
        exported,code=self.runop('maintain',{'action':'export'});self.assertEqual(code,0)
        imported2,code=self.runop('maintain',{'action':'import','format':'export','input_path':exported['data']['export_dir']});self.assertEqual(code,0,imported2)
        stage2=imported2['data']['stage_store_id']
        _,code=self.runop('maintain',{'action':'bind','expected_old_store_id':stage,'binding':{'host':'codex','project_id':self.pid,'store_id':stage2,'workspace_reference':'test'}});self.assertEqual(code,0)
    def test_export_import_binding_change_invalidates_old_search_cursor(self):
        self.init()
        for index in range(2):
            saved,code=self.runop('save',{'request_id':f'restore-cursor-{index}','action':'create','record':{'title':f'restore-{index}','kind':'fact','body':'restore cursor marker','provenance':'user_stated'}});self.assertEqual(code,0,saved)
        query={'terms':['restore cursor marker'],'fields':['body'],'limit':1};page,code=self.runop('search',query);self.assertEqual(code,0);self.assertIsNotNone(page['next'])
        old=self.runop('maintain',{'action':'status'})[0]['store_id'];exported,code=self.runop('maintain',{'action':'export'});self.assertEqual(code,0,exported)
        imported,code=self.runop('maintain',{'action':'import','format':'export','input_path':exported['data']['export_dir']});self.assertEqual(code,0,imported);stage=imported['data']['stage_store_id']
        rebound,code=self.runop('maintain',{'action':'bind','expected_old_store_id':old,'binding':{'host':'codex','project_id':self.pid,'store_id':stage,'workspace_reference':'restored test root'}});self.assertEqual(code,0,rebound)
        stale,code=self.runop('search',{**query,'cursor':page['next']});self.assertEqual(stale['code'],'STALE_CURSOR');self.assertEqual(code,m.EXIT['STALE_CURSOR'])
        fresh,code=self.runop('search',query);self.assertEqual(code,0,fresh);self.assertEqual(fresh['data']['returned_count'],1)
    def test_backup_export_import_failure_boundaries(self):
        from unittest.mock import patch
        self.init();self.runop('save',{'request_id':'boundary-save','action':'create','record':{'title':'boundary','kind':'fact','body':'stable','provenance':'user_stated'}})
        initial=m.config_read(self.home)['bindings'][0]['store_id'];backup_parent=Path(self.tmp.name)/'failed-backups'
        with patch.object(m,'hash_file',side_effect=m.Fault('TIME_BUDGET_EXCEEDED')):
            failed,code=self.runop('maintain',{'action':'backup','output_parent':str(backup_parent)})
        self.assertEqual(failed['code'],'TIME_BUDGET_EXCEEDED');self.assertEqual(code,m.EXIT['TIME_BUDGET_EXCEEDED'])
        snapshots=list(backup_parent.glob('*.sqlite'));self.assertEqual(len(snapshots),1);self.assertFalse(Path(str(snapshots[0])+'.manifest.json').exists())
        export_parent=Path(self.tmp.name)/'failed-exports'
        with patch.object(m,'write_readable_export',side_effect=m.Fault('TIME_BUDGET_EXCEEDED')):
            failed,code=self.runop('maintain',{'action':'export','output_parent':str(export_parent)})
        self.assertEqual(failed['code'],'TIME_BUDGET_EXCEEDED');self.assertEqual(code,m.EXIT['TIME_BUDGET_EXCEEDED'])
        partial_exports=[p for p in export_parent.iterdir() if p.is_dir()];self.assertEqual(len(partial_exports),1);self.assertTrue((partial_exports[0]/'snapshot.sqlite').is_file());self.assertFalse((partial_exports[0]/'MANIFEST.json').exists())
        completed_backup,code=self.runop('maintain',{'action':'backup'});self.assertEqual(code,0,completed_backup)
        normal_reindex=m.reindex
        def fail_after_stage_validation(db,meta,deadline=None):
            normal_reindex(db,meta,deadline);raise m.Fault('TIME_BUDGET_EXCEEDED')
        before_stores=set((self.home/'stores').iterdir())
        with patch.object(m,'reindex',side_effect=fail_after_stage_validation):
            failed,code=self.runop('maintain',{'action':'import','format':'sqlite','input_path':completed_backup['data']['file']})
        self.assertEqual(failed['code'],'TIME_BUDGET_EXCEEDED');self.assertEqual(code,m.EXIT['TIME_BUDGET_EXCEEDED'])
        after_stores=set((self.home/'stores').iterdir());new_stores=after_stores-before_stores;self.assertEqual(len(new_stores),1)
        cfg=m.config_read(self.home);self.assertEqual(len(cfg['bindings']),1);self.assertEqual(cfg['bindings'][0]['store_id'],initial)
        stage_db=next(iter(new_stores))/'memory.sqlite';self.assertTrue(stage_db.is_file());check=__import__('sqlite3').connect(stage_db);self.assertEqual(check.execute('SELECT store_id FROM store_meta').fetchone()[0],next(iter(new_stores)).name);check.close()
    def test_hard_process_exit_during_export_and_import(self):
        import base64
        self.init();self.runop('save',{'request_id':'hard-exit-save','action':'create','record':{'title':'hard-exit','kind':'fact','body':'preserve binding','provenance':'user_stated'}})
        initial=m.config_read(self.home)['bindings'][0]['store_id'];code_text="import sys,os,base64;sys.path.insert(0,sys.argv[1]);import memory_core as m;raw=base64.b64decode(sys.argv[4]);mode=sys.argv[3];m.write_readable_export=(lambda *a,**k:os._exit(73)) if mode=='export' else m.write_readable_export;m.reindex=(lambda *a,**k:os._exit(74)) if mode=='import' else m.reindex;m.execute(raw,sys.argv[2])"
        export_parent=Path(self.tmp.name)/'hard-exit-exports';request=self.req('maintain',{'action':'export','output_parent':str(export_parent)});payload=base64.b64encode(m.canonical(request)).decode('ascii')
        killed=subprocess.run([sys.executable,'-I','-B','-c',code_text,str(CORE.parent),str(self.home),'export',payload],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15);self.assertEqual(killed.returncode,73,killed.stderr.decode(errors='replace'))
        partial=[p for p in export_parent.iterdir() if p.is_dir()];self.assertEqual(len(partial),1);self.assertTrue((partial[0]/'snapshot.sqlite').is_file());self.assertFalse((partial[0]/'MANIFEST.json').exists())
        backup,code=self.runop('maintain',{'action':'backup'});self.assertEqual(code,0,backup);before=set((self.home/'stores').iterdir());request=self.req('maintain',{'action':'import','format':'sqlite','input_path':backup['data']['file']});payload=base64.b64encode(m.canonical(request)).decode('ascii')
        killed=subprocess.run([sys.executable,'-I','-B','-c',code_text,str(CORE.parent),str(self.home),'import',payload],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15);self.assertEqual(killed.returncode,74,killed.stderr.decode(errors='replace'))
        new=set((self.home/'stores').iterdir())-before;self.assertEqual(len(new),1);self.assertTrue((next(iter(new))/'memory.sqlite').is_file());self.assertEqual(m.config_read(self.home)['bindings'][0]['store_id'],initial)
    def test_hard_process_exit_during_save_recovers_uncommitted_write(self):
        import base64
        self.init();before,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0);generation=before['data']['generation']
        request=self.req('save',{'request_id':'killed-save','action':'create','record':{'title':'killed','kind':'fact','body':'must roll back','provenance':'user_stated'}});payload=base64.b64encode(m.canonical(request)).decode('ascii')
        script="import sys,os,base64;sys.path.insert(0,sys.argv[1]);import memory_core as m;m.generation_bump=lambda *a,**k:os._exit(75);m.execute(base64.b64decode(sys.argv[3]),sys.argv[2])"
        killed=subprocess.run([sys.executable,'-I','-B','-c',script,str(CORE.parent),str(self.home),payload],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15);self.assertEqual(killed.returncode,75,killed.stderr.decode(errors='replace'))
        blocked,code=self.runop('maintain',{'action':'status'});self.assertEqual(blocked['code'],'RECOVERY_REQUIRED');self.assertEqual(code,m.EXIT['RECOVERY_REQUIRED'])
        recovered,code=self.runop('maintain',{'action':'recover','mode':'sqlite_journal'});self.assertEqual(code,0,recovered);self.assertTrue(recovered['data']['validation']['valid'])
        after,code=self.runop('maintain',{'action':'status'});self.assertEqual(code,0,after);self.assertEqual(after['data']['generation'],generation);self.assertEqual(after['data']['entries'],0)
    def test_codex_adapter_process_and_envelope(self):
        self.init();job=Path(self.tmp.name)/'jobs';job.mkdir()
        result=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','search','--term-file',str(self._text('needle'))],capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        envelope=json.loads(result.stdout.decode());self.assertEqual(envelope['status'],'OK');self.assertFalse(envelope['bootstrap_complete']);self.assertEqual(envelope['warning_count'],0);self.assertTrue(Path(envelope['job_path']).is_dir())
        saved=json.loads((job/envelope['job_id']/envelope['files']['response']['path']).read_text(encoding='utf-8'));self.assertEqual(saved['code'],'OK')
        title=Path(self.tmp.name)/'adapter-title.txt';body=Path(self.tmp.name)/'adapter-body.txt';title.write_text('adapter record',encoding='utf-8');body.write_text('adapter body',encoding='utf-8')
        created=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','save','--action','create','--title-file',str(title),'--body-file',str(body),'--kind','fact','--provenance','user_stated'],capture_output=True,timeout=15)
        self.assertEqual(created.returncode,0,created.stderr.decode(errors='replace'));created_env=json.loads(created.stdout.decode());created_payload=json.loads((job/created_env['job_id']/'response.json').read_text(encoding='utf-8'));self.assertEqual(created_payload['code'],'OK')
        request_path=job/created_env['job_id']/'request.json';original_request=request_path.read_bytes()
        retried=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--retry-job',created_env['job_id']],capture_output=True,timeout=15)
        self.assertEqual(retried.returncode,0,retried.stderr.decode(errors='replace'));retry_env=json.loads(retried.stdout.decode());self.assertEqual(retry_env['job_id'],created_env['job_id']);self.assertTrue(retry_env['replayed']);self.assertEqual(request_path.read_bytes(),original_request)
        retry_payload=json.loads((job/created_env['job_id']/retry_env['files']['response']['path']).read_text(encoding='utf-8'));self.assertTrue(retry_payload['data']['replayed'])
        set_file=Path(self.tmp.name)/'update-fields.json';set_values={'title':'adapter revised','kind':'fact','state':'active','provenance':'user_stated','required':False,'priority':25,'summary':'updated summary','aliases':['alternate'],'tags':['adapter'],'sources':[]};set_file.write_bytes(m.canonical(set_values))
        updated=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','save','--action','update','--id',created_payload['data']['id'],'--expected-revision','1','--set-file',str(set_file)],capture_output=True,timeout=15)
        self.assertEqual(updated.returncode,0,updated.stderr.decode(errors='replace'));updated_env=json.loads(updated.stdout.decode());updated_payload=json.loads((job/updated_env['job_id']/'response.json').read_text(encoding='utf-8'));self.assertEqual(updated_payload['data']['revision'],2)
        got,code=self.runop('get',{'id':created_payload['data']['id']});self.assertEqual(code,0);self.assertEqual(got['data']['record']['body'],'adapter body')
        metadata,code=self.runop('get',{'id':created_payload['data']['id'],'part':'metadata'});self.assertEqual(code,0);self.assertEqual(metadata['data']['record']['title'],'adapter revised');self.assertEqual(metadata['data']['record']['aliases'],['alternate']);self.assertEqual(metadata['data']['record']['priority'],25)
        fetched=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','get','--id',created_payload['data']['id']],capture_output=True,timeout=15)
        self.assertEqual(fetched.returncode,0,fetched.stderr.decode(errors='replace'));fetch_env=json.loads(fetched.stdout.decode());fetch_payload=json.loads((job/fetch_env['job_id']/'response.json').read_text(encoding='utf-8'));self.assertEqual(fetch_payload['data']['record']['body'],'adapter body');self.assertLessEqual(fetch_env['files']['view']['size_bytes'],2048);self.assertEqual((job/fetch_env['job_id']/fetch_env['files']['view']['path']).read_text(encoding='utf-8'),'adapter body')
        viewed=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--view-job',fetch_env['job_id'],'--max-bytes','512'],capture_output=True,timeout=15)
        self.assertEqual(viewed.returncode,0,viewed.stderr.decode(errors='replace'));view_env=json.loads(viewed.stdout.decode());self.assertEqual(view_env['view_range']['returned_bytes'],12);self.assertEqual((job/view_env['job_id']/view_env['files']['view']['path']).read_text(encoding='utf-8'),'adapter body')
        long_body='猫🙂' * 3000;longrec,code=self.runop('save',{'request_id':'long-adapter-get','action':'create','record':{'title':'long adapter','kind':'reference','body':long_body,'provenance':'user_stated'}});self.assertEqual(code,0)
        first=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','get','--id',longrec['data']['id']],capture_output=True,timeout=15)
        self.assertEqual(first.returncode,0,first.stdout.decode(errors='replace')+' '+first.stderr.decode(errors='replace'));first_env=json.loads(first.stdout.decode());first_payload=json.loads((job/first_env['job_id']/'response.json').read_text(encoding='utf-8'));self.assertIsNotNone(first_payload['next'])
        continued=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--next-from-job',first_env['job_id']],capture_output=True,timeout=15)
        self.assertEqual(continued.returncode,0,continued.stderr.decode(errors='replace'));continued_env=json.loads(continued.stdout.decode());continued_payload=json.loads((job/continued_env['job_id']/'response.json').read_text(encoding='utf-8'));self.assertEqual(continued_payload['op'],'get');self.assertGreater(continued_payload['data']['record']['offset_codepoints'],0)
        first_response=job/first_env['job_id']/'response.json';first_response.write_bytes(first_response.read_bytes()+b' ')
        refused_next=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--next-from-job',first_env['job_id']],capture_output=True,timeout=15)
        self.assertEqual(refused_next.returncode,4);self.assertEqual(json.loads(refused_next.stdout.decode())['outcome'],'NOT_RUN')
        boot=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','bootstrap'],capture_output=True,timeout=15)
        self.assertEqual(boot.returncode,0,boot.stderr.decode(errors='replace'));self.assertEqual(json.loads(boot.stdout.decode())['status'],'OK')
        status=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','maintain','--action','status'],capture_output=True,timeout=15)
        self.assertEqual(status.returncode,0,status.stderr.decode(errors='replace'));status_env=json.loads(status.stdout.decode());status_payload=json.loads((job/status_env['job_id']/'response.json').read_text(encoding='utf-8'));self.assertGreaterEqual(status_payload['data']['entries'],1)
        backup_dir=Path(self.tmp.name)/'adapter-backups'
        backup=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','maintain','--action','backup','--output-parent',str(backup_dir)],capture_output=True,timeout=15)
        self.assertEqual(backup.returncode,0,backup.stderr.decode(errors='replace'))
        invalid=subprocess.run([sys.executable,'-B','-X','utf8',str(CORE.with_name('codex_adapter.py')),'--data-home',str(self.home),'--project-id',self.pid,'--job-parent',str(job),'--op','save','--action','create','--kind','fact','--provenance','user_stated'],capture_output=True,timeout=15)
        self.assertEqual(invalid.returncode,4);self.assertEqual(invalid.stdout.count(b'\n'),1);self.assertEqual(json.loads(invalid.stdout.decode())['code'],'ADAPTER_IO_ERROR');self.assertEqual(invalid.stderr,b'')
    def test_bionic_adapter_uses_shared_cli_with_bionic_scope(self):
        job_parent=Path(self.tmp.name)/'bionic-jobs'
        result=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(CORE.with_name('bionic_adapter.py')),
                               '--data-home',str(self.home),'--project-id','verified-bionic-project',
                               '--job-parent',str(job_parent),'--op','maintain','--action','init'],
                              capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        envelope=json.loads(result.stdout.decode('utf-8','strict'))
        self.assertEqual(envelope['code'],'OK');self.assertEqual(envelope['outcome'],'CONFIRMED')
        saved=json.loads((Path(envelope['job_path'])/'request.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['context']['host'],'bionic')
        self.assertEqual(saved['context']['project_id'],'verified-bionic-project')
    def _text(self,value):
        p=Path(self.tmp.name)/'term.txt';p.write_text(value,encoding='utf-8');return p

if __name__=='__main__':unittest.main(verbosity=2)
