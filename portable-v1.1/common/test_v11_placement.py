"""Placement regression on the actual project filesystem; all data is disposable."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import memory_core as core
import codex_adapter


class PlacementTests(unittest.TestCase):
    def setUp(self):
        fixtures = BASE / 'evidence' / 'placement-fixtures'
        fixtures.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='case-', dir=fixtures)
        self.root = Path(self.temp.name)
        self.home = self.root / 'data'

    def tearDown(self):
        self.temp.cleanup()

    def op(self, op, params, home=None):
        raw, exit_code = core.execute(core.canonical({'api_version': 1, 'op': op,
            'context': {'host': 'codex', 'project_id': 'placement-fixture',
                        'selection': 'agent_asserted_host_verified'}, 'params': params}), str(home or self.home))
        result = json.loads(raw)
        self.assertEqual(exit_code, core.EXIT[result['code']], result)
        return result, exit_code

    def init(self, home=None):
        result, code = self.op('maintain', {'action': 'init'}, home)
        self.assertEqual(code, 0, result)
        return result

    def save(self, home=None):
        request = {'request_id': 'placement-save', 'action': 'create', 'record': {
            'title': '配置確認', 'body': '猫🙂 quote " and CRLF\r\n' * 80,
            'kind': 'fact', 'provenance': 'user_stated'}}
        result, code = self.op('save', request, home)
        self.assertEqual(code, 0, result)
        return result, request

    def link_dir(self, link, target):
        if os.name == 'nt':
            p = subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(link), str(target)],
                               capture_output=True, timeout=10)
            if p.returncode:
                self.skipTest('junction creation unavailable: ' + (p.stderr or p.stdout).decode('mbcs', 'replace').strip()[:300])
        else:
            link.symlink_to(target, target_is_directory=True)

    def test_real_project_onedrive_roundtrip_export_backup_import(self):
        # This test's actual path is retained in the test report, rather than
        # pretending a temp folder merely named OneDrive is cloud-backed.
        self.assertTrue(self.root.is_relative_to(BASE))
        self.init()
        saved, request = self.save()
        replay, code = self.op('save', request)
        self.assertEqual(code, 0); self.assertTrue(replay['data']['replayed'])
        got, code = self.op('get', {'id': saved['data']['id']})
        self.assertEqual(code, 0)
        chunks = [got['data']['record']['body']]
        while got['next']:
            got, code = self.op('get', {'id': saved['data']['id'], 'cursor': got['next']})
            self.assertEqual(code, 0); chunks.append(got['data']['record']['body'])
        self.assertEqual(''.join(chunks), request['record']['body'])
        found, code = self.op('search', {'terms': ['配置確認'], 'match': 'exact', 'fields': ['title']})
        self.assertEqual(code, 0); self.assertEqual(found['data']['returned_count'], 1)
        exports = self.root / 'exports'; backups = self.root / 'backups'
        exported, code = self.op('maintain', {'action': 'export', 'output_parent': str(exports)})
        self.assertEqual(code, 0, exported)
        backed, code = self.op('maintain', {'action': 'backup', 'output_parent': str(backups)})
        self.assertEqual(code, 0, backed)
        restored, code = self.op('maintain', {'action': 'import', 'format': 'export',
                                            'input_path': exported['data']['export_dir']})
        self.assertEqual(code, 0, restored)
        validated, code = self.op('maintain', {'action': 'validate'})
        self.assertEqual(code, 0); self.assertTrue(validated['data']['valid'])

    def test_provider_names_and_env_do_not_gate_operations(self):
        for name in ('OneDrive', 'Dropbox', 'Google Drive', '日本語 # %'):
            home = self.root / name
            with self.subTest(name=name), patch.dict(os.environ, {'OneDrive': str(self.root),
                    'OneDriveCommercial': str(self.root), 'OneDriveConsumer': str(self.root)}):
                self.init(home); self.save(home)
                result, code = self.op('maintain', {'action': 'doctor'}, home)
                self.assertEqual(code, 0, result)
                self.assertFalse(result['data']['sync_root_check']['path_class_restrictions'])
                self.assertFalse(result['data']['sync_root_check']['cloud_sync_verified'])

    def test_obsolete_sync_roots_contents_are_not_interpreted(self):
        self.home.mkdir()
        (self.home / 'config.json').write_bytes(core.canonical({'schema': 1, 'bindings': [],
            'sync_roots': [{'obsolete_provider_data': True}]}))
        self.init(); self.save()

    def test_cloud_reparse_predicate_cannot_block_operation(self):
        # A contract probe, not an actual online-only placeholder test.
        with patch.object(core, 'is_reparse_path', return_value=True):
            self.init(); saved, _ = self.save()
            got, code = self.op('get', {'id': saved['data']['id']})
            self.assertEqual(code, 0, got)
            exported, code = self.op('maintain', {'action': 'export', 'output_parent': str(self.root / 'export')})
            self.assertEqual(code, 0, exported)
            imported, code = self.op('maintain', {'action': 'import', 'format': 'export', 'input_path': exported['data']['export_dir']})
            self.assertEqual(code, 0, imported)

    def test_explicit_junction_root_and_output_parent(self):
        actual = self.root / 'actual'; actual.mkdir()
        link = self.root / 'selected'; self.link_dir(link, actual)
        self.init(link); self.save(link)
        output = self.root / 'chosen-export'; self.link_dir(output, actual)
        result, code = self.op('maintain', {'action': 'export', 'output_parent': str(output)}, link)
        self.assertEqual(code, 0, result)
        self.assertTrue(Path(result['data']['export_dir']).is_relative_to(actual))

    def test_generated_store_redirect_outside_home_is_not_written(self):
        self.home.mkdir(); outside = self.root / 'outside'; outside.mkdir()
        self.link_dir(self.home / 'stores', outside)
        result, code = self.op('maintain', {'action': 'init'})
        self.assertEqual(result['code'], 'INTEGRITY_FAILED'); self.assertEqual(code, core.EXIT['INTEGRITY_FAILED'])
        self.assertEqual(list(outside.iterdir()), [])

    def test_package_internal_link_allowed_escape_and_cycle_rejected(self):
        package = self.root / 'package'; package.mkdir()
        inside = package / 'inside'; inside.mkdir(); (inside / 'data.txt').write_bytes(b'original')
        alias = package / 'alias'; self.link_dir(alias, inside)
        self.assertEqual(core.inventory_package(package), {'inside/data.txt', 'alias/data.txt'})
        outside = self.root / 'outside'; outside.mkdir(); (outside / 'private.txt').write_bytes(b'other')
        escape = package / 'escape'; self.link_dir(escape, outside)
        with self.assertRaises(core.Fault): core.inventory_package(package)
        escape.rmdir() if os.name == 'nt' else escape.unlink()
        cycle = inside / 'cycle'; self.link_dir(cycle, package)
        with self.assertRaises(core.Fault): core.inventory_package(package)

    def test_explicit_legacy_source_junction_preserves_raw_bytes(self):
        self.init()
        source = self.root / 'legacy-source'; (source / 'canonical').mkdir(parents=True)
        raw = b'\xef\xbb\xbf- dated fact\r\n'; (source / 'canonical/facts.md').write_bytes(raw)
        (source / 'manifest.toml').write_text('version = "0.2"\ncanonical_sources = ["canonical/facts.md"]\n[integrity]\n"canonical/facts.md" = "' + core.digest(raw) + '"\n', encoding='utf-8')
        link = self.root / 'legacy-selected'; self.link_dir(link, source)
        staged, code = self.op('maintain', {'action': 'migrate', 'phase': 'stage',
            'source_root': str(link), 'source_format': 'codex_v02'})
        self.assertEqual(code, 0, staged); self.assertFalse(staged['data']['binding_changed'])
        self.assertEqual((source / 'canonical/facts.md').read_bytes(), raw)

    def test_actual_os_wrong_type_returns_error_not_false_success(self):
        # A file as data-home yields a real OS error without altering user data.
        chosen = self.root / 'not-a-directory'; chosen.write_bytes(b'sentinel')
        result, code = self.op('maintain', {'action': 'init'}, chosen)
        self.assertEqual(result['code'], 'IO_ERROR'); self.assertNotEqual(code, 0)
        self.assertEqual(chosen.read_bytes(), b'sentinel')

    def test_missing_root_normal_operation_is_not_initialized(self):
        result, code = self.op('bootstrap', {})
        self.assertEqual(result['code'], 'NOT_INITIALIZED'); self.assertNotEqual(code, 0)

    def test_saved_job_with_cloud_predicate_still_checks_hash(self):
        import adapter_common
        parent = self.root / 'jobs'; job = 'a' * 16
        request = {'api_version': 1, 'op': 'save', 'context': {'host': 'codex',
            'project_id': 'placement-fixture', 'selection': 'agent_asserted_host_verified'}, 'params': {}}
        adapter_common.write_new(parent / job, request)
        with patch.object(core, 'is_reparse_path', return_value=True):
            restored = codex_adapter.saved_job(parent, job, 'codex', 'placement-fixture', True)
            self.assertEqual(restored[3], request)
        (parent / job / 'request.json').write_bytes(b'{}\n')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            codex_adapter.saved_job(parent, job, 'codex', 'placement-fixture', True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
