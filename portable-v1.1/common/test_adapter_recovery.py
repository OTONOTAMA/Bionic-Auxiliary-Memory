"""Shared C1/C2 regressions through both host launchers, temporary data only."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
import base64
import sqlite3

sys.path.insert(0, str(Path(__file__).resolve().parent))
from adapter_common import write_new, digest
import memory_core as core


class AdapterRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_source_id_initial_get_and_cursor_reassembly_both_hosts(self):
        for host in ('codex','bionic'):
            with self.subTest(host=host):
                self.init(host)
                source=self.root/host/'legacy-source';(source/'canonical').mkdir(parents=True)
                original=('猫🙂 quote " CRLF\r\n'*650).encode('utf-8')
                (source/'canonical/facts.md').write_bytes(original)
                (source/'manifest.toml').write_text('version = "0.2"\ncanonical_sources = ["canonical/facts.md"]\n[integrity]\n"canonical/facts.md" = "'+digest(original)+'"\n',encoding='utf-8')
                staged,code=self.call(host,'--op','maintain','--action','migrate','--phase','stage','--source-root',str(source),'--source-format','codex_v02')
                self.assertEqual(code,0,staged)
                info=self.response(staged)['data'];data=self.root/host/'data'
                db=Path(info['stage_root'])/'memory.sqlite'
                connection=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True);connection.execute('PRAGMA query_only=ON')
                source_id=connection.execute("SELECT source_id FROM legacy_sources WHERE relative_path='canonical/facts.md'").fetchone()[0]
                connection.close()
                current=json.loads((data/'config.json').read_bytes())['bindings'][0]['store_id']
                req={'api_version':1,'op':'maintain','context':{'host':host,'project_id':'project-A','selection':'agent_asserted_host_verified'},
                     'params':{'action':'bind','binding':{'host':host,'project_id':'project-A','store_id':info['stage_store_id'],'workspace_reference':str(source)},'expected_old_store_id':current}}
                raw,code=core.execute(core.canonical(req),str(data));self.assertEqual(code,0,raw)
                result,code=self.call(host,'--op','get','--part','legacy','--source-id',source_id)
                self.assertEqual(code,0,result);chunks=[];pages=0
                while True:
                    response=self.response(result);chunks.append(base64.b64decode(response['data']['data_base64'],validate=True));pages+=1
                    if not response['next']:break
                    result,code=self.call(host,'--next-from-job',result['job_id']);self.assertEqual(code,0,result)
                self.assertGreater(pages,1);self.assertEqual(b''.join(chunks),original)

    def test_legacy_get_without_source_or_cursor_never_runs_core(self):
        for host in ('codex','bionic'):
            self.init(host)
            result,code=self.call(host,'--op','get','--part','legacy')
            self.assertNotEqual(code,0);self.assertEqual(result['outcome'],'NOT_RUN')

    def call(self, host, *args, project='project-A'):
        script = Path(__file__).with_name(host + '_adapter.py')
        process = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', str(script),
                                  '--data-home', str(self.root / host / 'data'), '--project-id', project,
                                  '--job-parent', str(self.root / host / 'jobs'), *args], capture_output=True, timeout=20)
        return json.loads(process.stdout), process.returncode

    def init(self, host):
        result, code = self.call(host, '--op', 'maintain', '--action', 'init'); self.assertEqual(code, 0, result)

    def save(self, host):
        directory = self.root / host
        title = directory / 'title.txt'; body = directory / 'body.txt'
        title.write_text('fixture title', encoding='utf-8'); body.write_text('猫🙂' * 1000, encoding='utf-8')
        result, code = self.call(host, '--op', 'save', '--action', 'create', '--request-id', 'recovery-fixed-id',
                                 '--kind', 'fact', '--provenance', 'user_stated', '--title-file', str(title), '--body-file', str(body))
        self.assertEqual(code, 0, result)
        return Path(result['job_path']), result['job_id']

    def response(self, result):
        return json.loads((Path(result['job_path']) / result['files']['response']['path']).read_bytes())

    def assert_one(self, host):
        result, code = self.call(host, '--op', 'maintain', '--action', 'status')
        self.assertEqual(code, 0); self.assertEqual(self.response(result)['data']['entries'], 1)

    def test_committed_response_loss_exact_replay(self):
        for host in ('codex', 'bionic'):
            with self.subTest(host=host):
                self.init(host); job, ident = self.save(host); original = (job / 'request.json').read_bytes()
                (job / 'response.json').unlink(); (job / 'adapter.json').unlink()
                result, code = self.call(host, '--retry-job', ident)
                self.assertEqual(code, 0, result); self.assertTrue(result['replayed'])
                self.assertEqual((job / 'request.json').read_bytes(), original); self.assert_one(host)
                self.assertFalse((job / 'response.json').exists())  # Evidence is not overwritten.

    def test_uncommitted_request_only_commits_once(self):
        for host in ('codex', 'bionic'):
            with self.subTest(host=host):
                self.init(host); ident = 'a' * 16; job = self.root / host / 'jobs' / ident
                request = {'api_version': 1, 'op': 'save', 'context': {'host': host, 'project_id': 'project-A', 'selection': 'agent_asserted_host_verified'},
                           'params': {'action': 'create', 'request_id': 'request-only-fixed-id', 'record': {'title': 'pending', 'body': 'pending body', 'kind': 'fact', 'provenance': 'user_stated'}}}
                write_new(job, request); original = (job / 'request.json').read_bytes()
                result, code = self.call(host, '--retry-job', ident)
                self.assertEqual(code, 0, result); self.assertFalse(result['replayed'])
                again, code = self.call(host, '--retry-job', ident)
                self.assertEqual(code, 0); self.assertTrue(again['replayed'])
                self.assertEqual((job / 'request.json').read_bytes(), original); self.assert_one(host)

    def test_partial_unconfirmed_transport_preserved(self):
        for host in ('codex', 'bionic'):
            self.init(host); job, ident = self.save(host)
            (job / 'adapter.json').unlink(); (job / 'response.json').write_bytes(b'{"partial":')
            result, code = self.call(host, '--retry-job', ident)
            self.assertEqual(code, 0); self.assertTrue(result['replayed'])
            self.assertEqual((job / 'response.json').read_bytes(), b'{"partial":'); self.assert_one(host)

    def test_tampered_request_and_changed_scope_refused(self):
        for host in ('codex', 'bionic'):
            self.init(host); job, ident = self.save(host); raw = (job / 'request.json').read_bytes()
            (job / 'response.json').unlink(); (job / 'adapter.json').unlink()
            wrong, code = self.call(host, '--retry-job', ident, project='other-project')
            self.assertEqual(code, 4); self.assertEqual(wrong['outcome'], 'NOT_RUN')
            (job / 'request.json').write_bytes(raw.replace(b'fixture title', b'modified title'))
            wrong, code = self.call(host, '--retry-job', ident)
            self.assertEqual(code, 4); self.assertEqual(wrong['outcome'], 'NOT_RUN'); self.assert_one(host)

    def test_legacy_complete_job_still_replays_but_unpinned_recovery_refused(self):
        for host in ('codex', 'bionic'):
            self.init(host); job, ident = self.save(host); (job / 'request.sha256').unlink()
            result, code = self.call(host, '--retry-job', ident)
            self.assertEqual(code, 0); self.assertTrue(result['replayed'])
            (job / 'response.json').unlink()
            result, code = self.call(host, '--retry-job', ident)
            self.assertEqual(code, 4); self.assertEqual(result['outcome'], 'NOT_RUN'); self.assert_one(host)

    def test_existing_confirmed_response_tamper_still_refused(self):
        for host in ('codex', 'bionic'):
            self.init(host); job, ident = self.save(host)
            (job / 'response.json').write_bytes((job / 'response.json').read_bytes() + b' ')
            result, code = self.call(host, '--retry-job', ident)
            self.assertEqual(code, 4); self.assertEqual(result['outcome'], 'NOT_RUN')

    def test_view_boundaries_utf8_and_full_reassembly(self):
        for host in ('codex', 'bionic'):
            self.init(host); job, _ = self.save(host)
            item = json.loads((job / 'response.json').read_bytes())['data']['id']
            result, code = self.call(host, '--op', 'get', '--id', item)
            self.assertEqual(code, 0); ident = result['job_id']
            self.assertLessEqual(result['view_range']['returned_bytes'], 1536)
            for size in (511, 1537, 2048):
                refused, code = self.call(host, '--view-job', ident, '--max-bytes', str(size))
                self.assertEqual(code, 4); self.assertEqual(refused['outcome'], 'NOT_RUN')
            for size in (512, 1536):
                offset = 0; chunks = []
                while True:
                    view, code = self.call(host, '--view-job', ident, '--offset', str(offset), '--max-bytes', str(size))
                    self.assertEqual(code, 0, view)
                    raw = (Path(view['job_path']) / view['files']['view']['path']).read_bytes()
                    chunks.append(raw.decode('utf-8', 'strict')); self.assertLessEqual(len(raw), size)
                    offset = view['view_range']['next_offset_bytes']
                    if offset is None: break
                original = self.response(result)['data']['record']['body']
                self.assertEqual(''.join(chunks), original)


if __name__ == '__main__':
    unittest.main(verbosity=2)
