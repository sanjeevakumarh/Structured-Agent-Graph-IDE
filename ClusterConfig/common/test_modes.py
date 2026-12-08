"""Offline mode safety tests. Portable; no SSH, GPU, service or downloads."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import profile_fixtures as fixtures
import unittest
from unittest.mock import patch, Mock

import modes as m


class ModesTests(unittest.TestCase):
    def test_repair_installed_media_unit_can_resume_after_reload_failure(self):
        from pathlib import PurePosixPath
        base = PurePosixPath('/private/video files')
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, 'ROOT', PurePosixPath('/inference')), patch.object(m, 'run') as run:
            path = Path(tmp) / m.MEDIA
            install = Path(tmp) / 'receipt.json'
            run.return_value.stdout = 'worker'
            unit = m.media_unit(base, base / 'comfy', 'cuda')
            self.assertIn('WorkingDirectory=/private/video files\n', unit)
            self.assertIn('EnvironmentFile=/inference/config/media.env\n', unit)
            self.assertIn('"--base-directory" "/private/video files"', unit)
            legacy = unit.replace('WorkingDirectory=/private/video files', 'WorkingDirectory="/private/video files"').replace(
                'EnvironmentFile=/inference/config/media.env', 'EnvironmentFile="/inference/config/media.env"')
            path.write_bytes(legacy.encode())
            receipt = dict(node='worker', base=str(base), runtime=str(base / 'comfy'), unit=m.digest(path))
            install.write_text(json.dumps(receipt))
            with patch.object(m, 'private_path', return_value=base), patch.object(m, 'media_unit', return_value=unit), patch.object(m, 'media_backend', return_value='cuda'), patch.object(m, 'install_text', side_effect=lambda p, text: p.write_bytes(text.encode())) as replace, patch.object(m, 'write', side_effect=lambda p, data: p.write_text(json.dumps(data))):
                run.side_effect = RuntimeError('reload failed')
                with self.assertRaisesRegex(RuntimeError, 'reload failed'):
                    m.repair_media_unit(install, path, 'worker', base)
                run.side_effect = None
                m.repair_media_unit(install, path, 'worker', base)
                m.repair_media_unit(install, path, 'worker', base)
                replace.assert_called_once()
                self.assertEqual(m.read(install)['unit'], m.digest(path))
                path.write_bytes(b'edited')
                with self.assertRaisesRegex(RuntimeError, 'differs'):
                    m.repair_media_unit(install, path, 'worker', base)

    def test_gpu_profiles_match_sysfs(self):
        from inventory import check_gpu
        with tempfile.TemporaryDirectory() as tmp:
            drm = Path(tmp)
            card = drm / 'card1/device'
            card.mkdir(parents=True)
            for node, vendor, device in ((fixtures.AMD, '0x1002', '0x1586'),
                                         (fixtures.XPU, '0x8086', '0xe223'),
                                         (fixtures.CUDA, '0x10de', '0x2232')):
                with self.subTest(node=node):
                    (card / 'vendor').write_text(vendor)
                    (card / 'device').write_text(device)
                    check_gpu(fixtures.NODES[node]['hardware'], drm)
                    (card / 'device').write_text('0xffff')
                    with self.assertRaisesRegex(RuntimeError, vendor + ':0xffff'):
                        check_gpu(fixtures.NODES[node]['hardware'], drm)

    def test_cluster_previews_need_no_ssh_settings(self):
        for mode in fixtures.NODES[fixtures.CUDA]['modes']:
            args = argparse.Namespace(profile=mode, node=fixtures.CUDA, dry_run=True)
            with patch.object(m, 'ssh_command', side_effect=AssertionError('SSH')), contextlib.redirect_stdout(io.StringIO()) as output:
                m.cluster(args, fixtures.NODES)
                self.assertIn(mode, output.getvalue())
                self.assertIn(fixtures.CUDA, output.getvalue())

    def test_live_status_uses_gateway_members_and_continues_after_failure(self):
        import yaml
        nodes = fixtures.NODES.copy()
        config = dict(nodes[fixtures.GATEWAY], nodes=[fixtures.XPU, fixtures.CUDA])
        args = argparse.Namespace(profile=None, node=None, dry_run=False)
        with patch.object(sys, 'platform', 'win32'), patch.object(m, 'ssh_command', return_value=(['ssh', 'gateway'], '')), patch.object(subprocess, 'run', return_value=types.SimpleNamespace(stdout=yaml.safe_dump(config))), patch.object(m, 'remote', side_effect=[RuntimeError('offline'), None]) as remote:
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                m.cluster(args, nodes)
            self.assertEqual([call.args[0].node for call in remote.call_args_list], config['nodes'])

    def test_missing_workflow_review_continues_then_reports_incomplete_switch(self):
        args = argparse.Namespace(profile='video-abliterated', node=None, dry_run=False)
        def perform(action):
            if action.node == fixtures.XPU:
                raise m.ReviewRequired('pending workflow review')
        with patch.object(sys, 'platform', 'darwin'), patch.object(m, 'remote', side_effect=perform) as remote:
            with self.assertRaisesRegex(RuntimeError, fixtures.XPU + ': pending workflow review'):
                m.cluster(args, fixtures.NODES)
            self.assertIn(fixtures.CUDA, [call.args[0].node for call in remote.call_args_list])

    def test_setup_failure_is_local_and_gateway_runs_last(self):
        import cluster_admin as admin
        nodes = fixtures.NODES.copy()
        router = fixtures.GATEWAY
        names = [fixtures.XPU, router, fixtures.CUDA, fixtures.AMD]
        batches = []

        def check_version(node, **kwargs):
            if node == fixtures.XPU:
                raise RuntimeError('offline')

        def run(jobs, **kwargs):
            batches.append([job.node for job in jobs])
            return {job.node: ('FAILED', 'installer failed') if job.node == fixtures.CUDA
                    else ('OK', '') for job in jobs}

        with patch.object(sys, 'argv', ['admin', 'setup']), patch.object(sys, 'platform', 'win32'), patch.object(
                admin, 'enabled_members', return_value=dict.fromkeys(names)), patch.object(admin, 'profiles',
                return_value=nodes), patch.object(admin, 'prepare', side_effect=check_version), patch.object(
                admin, 'call', return_value=b'sk-' + b'x' * 32), patch.object(admin, 'run_group', side_effect=run), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(admin.main(), 1)
        self.assertEqual(batches, [[fixtures.CUDA, fixtures.AMD], [router]])
        for node, result in [(fixtures.XPU, 'FAILED'), (fixtures.CUDA, 'FAILED'), (fixtures.AMD, 'OK'), (router, 'OK')]:
            self.assertIn(f'[{node}] {result}', output.getvalue())

    def test_parallel_switch_finishes_healthy_worker_after_ssh_failure(self):
        import yaml
        nodes = fixtures.NODES.copy()
        config = dict(nodes[fixtures.GATEWAY], nodes=[fixtures.XPU, fixtures.CUDA])
        args = argparse.Namespace(profile='video', node=None, dry_run=False, parallel=True,
                                  catalog='standard', suite=None, storage=None, bundle=None)
        real_popen = subprocess.Popen
        def simulate(argv, **kwargs):
            code = 255 if argv[-2] == fixtures.XPU else 0
            return real_popen([sys.executable, '-c', f'print("worker output"); raise SystemExit({code})'], **kwargs)
        output = io.StringIO()
        with patch.object(sys, 'platform', 'win32'), patch.object(m, 'ssh_command', side_effect=lambda name: (['ssh', name], '')), patch.object(subprocess, 'run', return_value=types.SimpleNamespace(stdout=yaml.safe_dump(config))), patch.object(subprocess, 'Popen', side_effect=simulate), contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, 'SSH connection failed'):
                m.cluster(args, nodes)
        self.assertIn(f'[{fixtures.XPU}] FAILED', output.getvalue())
        self.assertIn(f'[{fixtures.CUDA}] SWITCHED video', output.getvalue())
        self.assertIn(f'[{fixtures.CUDA}] worker output', output.getvalue())

    def test_parallel_sudo_prompts_reach_only_their_node(self):
        import parallel_modes as pm
        real_popen = subprocess.Popen
        def simulate(argv, **kwargs):
            node = argv[-2]
            token = argv[-1].split('CLUSTER_SUDO_', 1)[1].splitlines()[0]
            script = f'print("CLUSTER_SUDO_{token}", flush=True); raise SystemExit(input() != "{node}-answer")'
            return real_popen([sys.executable, '-c', script], **kwargs)
        jobs = [types.SimpleNamespace(node=name, profile='video') for name in ('one', 'two')]
        with patch.object(pm, 'remote_command', side_effect=lambda job: (['ssh', job.node], 'run')), patch.object(sys.stdin, 'isatty', return_value=True), patch.object(subprocess, 'Popen', side_effect=simulate), patch.object(pm.getpass, 'getpass', side_effect=lambda prompt: prompt.split(']')[0][1:] + '-answer'), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(pm.run_group(jobs), {job.node: ('OK', '') for job in jobs})
            self.assertNotIn('-answer', output.getvalue())

    def test_live_switch_stops_at_first_failure(self):
        args = argparse.Namespace(profile='video', node=None, dry_run=False)
        with patch.object(sys, 'platform', 'darwin'), patch.object(m, 'remote', side_effect=RuntimeError('busy')) as remote:
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                m.cluster(args, fixtures.NODES)
            remote.assert_called_once()
            self.assertEqual(remote.call_args.args[0].profile, 'video')

    def test_gateway_status_on_mac_is_local(self):
        args = argparse.Namespace(profile=None, node=fixtures.GATEWAY, dry_run=False)
        with patch.object(sys, 'platform', 'darwin'), patch.object(m, 'remote') as remote, patch.object(m, 'gateway_status') as local:
            m.cluster(args, fixtures.NODES)
            local.assert_called_once_with(fixtures.GATEWAY)
            remote.assert_not_called()

    def test_existing_standard_catalog(self):
        import yaml
        for selection, advertised, busy in ((['one', 'two'], ['one', 'two'], False),
                                             (['one'], ['one', 'two'], True),
                                             (['one', 'two'], ['one'], True),
                                             (['one'], ['one', 'two'], False)):
            with self.subTest(selection=selection, advertised=advertised, busy=busy), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = root / 'config'
                cfg.mkdir()
                native = cfg / 'llama-swap.yaml'
                base = yaml.safe_dump({'models': {'one': {}, 'two': {}}})
                native.write_text(base)
                service = root / 'unit'
                service.touch()
                receipt = cfg / 'active.json'
                receipt.touch()
                c = types.SimpleNamespace(role='node', uses_llama_swap=True, native=native, active=receipt,
                    desired={'one': {}, 'two': {}}, c={'modes': {'video': {'models': selection}}},
                    endpoint='http://worker', key=lambda _: 'key', stop=Mock(), wait_ready=Mock(),
                    service_path=lambda: service, service_owned=Mock())
                def atomic(path, content):
                    path.write_bytes(content if isinstance(content, bytes) else content.encode())
                fake = types.SimpleNamespace(Cluster=lambda _: c, atomic=atomic)
                with patch.dict(sys.modules, {'manage': fake}), patch.object(m, 'ROOT', root), patch.object(m, 'active', side_effect=[True, False, False, False, True]), patch.object(m, 'gpu_free'), patch.object(m, 'run') as run, patch.object(m, 'check_llm_requests', side_effect=RuntimeError('busy') if busy else None), patch.object(m, 'http', side_effect=[{'data': [{'id': a} for a in advertised if len(selection) == 2 or a in selection]}]):
                    if busy:
                        with self.assertRaisesRegex(RuntimeError, 'busy'):
                            m.switch('test', 'general', 'standard', True, 'video')
                        self.assertEqual(native.read_text(), base)
                        c.stop.assert_not_called()
                        self.assertEqual(run.call_count, 1)
                        self.assertEqual(run.call_args.args[-1], 'true')
                        continue
                    m.switch('test', 'general', 'standard', True, 'video')
                    self.assertEqual(json.loads((cfg / 'mode-state.json').read_text())['mode'], 'video')
                    if len(selection) == 2:
                        c.stop.assert_not_called()
                        run.assert_not_called()
                    else:
                        c.stop.assert_called_once()
                        self.assertEqual((cfg / 'catalogs/standard.yaml').read_text(), base)
                        self.assertEqual(list(yaml.safe_load(native.read_text())['models']), selection)

    def test_existing_worker_setup_prepares_each_catalog_and_bundle(self):
        for node in (fixtures.AMD, fixtures.XPU, fixtures.CUDA):
            with self.subTest(node=node), tempfile.TemporaryDirectory() as tmp:
                cfg = Path(tmp)
                c = Mock(active=cfg / 'active', cfg=cfg, native=cfg / 'native', v={'version': 'test'})
                c.c = fixtures.NODES[node]
                c.runtime = cfg / 'new-runtime'
                c.a.dry_run = False
                c.service_path.return_value = cfg / 'unit'
                for path in (c.active, c.native, c.service_path(), cfg / 'seed-complete.json', cfg / 'worker.key'):
                    path.touch()
                groups = dict.fromkeys(['standard', 'abliterated', 'media-runtime'] + ['bundle/' + b for mode in c.c['modes'].values() for b in mode.get('bundles', [])], 'fingerprint')
                with contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(m, 'check_media_review'))
                    stack.enter_context(patch.object(m, 'components', return_value=groups))
                    stack.enter_context(patch.object(m, 'write'))
                    stack.enter_context(patch.object(m, 'ROOT', cfg))
                    stack.enter_context(patch.object(m, 'prepare_gpu_probe'))
                    stack.enter_context(patch.object(m, 'active', side_effect=[True, False, False, False]))
                    activity = stack.enter_context(patch.object(m, 'check_llm_requests'))
                    stack.enter_context(patch.object(m, 'gpu_free'))
                    run = stack.enter_context(patch.object(m, 'run'))
                    provision = stack.enter_context(patch.object(m, 'provision_catalog'))
                    validation = stack.enter_context(patch.object(m, 'validate_catalog'))
                    resolve_uv = stack.enter_context(patch.object(m, 'media_uv', return_value='managed-uv'))
                    media = stack.enter_context(patch.object(m, 'provision_media'))
                    stack.enter_context(patch.object(m, 'verify_media'))
                    ready = stack.enter_context(patch.object(m, 'media_ready'))
                    bundles = stack.enter_context(patch.object(m, 'download_media'))
                    with patch.object(m, 'prune_worker_models') as prune, patch.object(m, 'setup_native', return_value=b'new'):
                        m.setup_worker(c)
                    prune.assert_called_once()
                    c.install_worker.assert_called_once_with()
                    activity.assert_called_once_with(c.endpoint, c.key('worker'))
                    c.reconcile.assert_not_called()
                    self.assertEqual([call.args[1] for call in provision.call_args_list], ['standard', 'abliterated'])
                    validation.assert_not_called()
                    c.liveness.assert_called_once_with(quick_worker=True)
                    self.assertEqual(run.call_args.args, ('sudo', 'systemctl', 'start', m.LLM))
                    expected = {bundle for mode in c.c['modes'].values() for bundle in mode.get('bundles', [])}
                    self.assertEqual({call.args[0] for call in bundles.call_args_list}, expected)
                    self.assertEqual(resolve_uv.call_count, bool(expected))
                    if expected:
                        media.assert_called_once_with(node, c.c['media_storage'], 'managed-uv')
                    self.assertEqual(media.call_count, bool(expected))
                    self.assertEqual(ready.call_count, bool(expected))

    def test_current_setup_only_checks_liveness_and_probe_failure_preserves_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            c = Mock(cfg=cfg, native=cfg / 'native', active=cfg / 'active')
            c.c = fixtures.NODES[fixtures.CUDA]
            c.a.dry_run = False
            c.service_path.return_value = cfg / 'unit'
            for path in (c.active, c.native, c.service_path(), cfg / 'seed-complete.json', cfg / 'worker.key', cfg / 'media.env'):
                path.touch()
            groups = {'standard': 'verified'}
            (cfg / 'setup-state.json').write_text(json.dumps(dict(m.checkout_stamp(m.REPO), components=groups)))
            with patch.object(m, 'prune_worker_models') as prune, patch.object(m, 'setup_native', return_value=b''), patch.object(m, 'components', return_value=groups), patch.object(m, 'active', side_effect=[True, False]), patch.object(m, 'prepare_gpu_probe') as probe, patch.object(m, 'run') as run:
                m.setup_worker(c)
                prune.assert_called_once()
                c.liveness.assert_called_once()
                probe.assert_not_called()
                run.assert_not_called()
            with patch.object(m, 'prune_worker_models') as prune, patch.object(m, 'components', return_value={'standard': None}), patch.object(m, 'prepare_gpu_probe', side_effect=RuntimeError('permission denied')), patch.object(m, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'permission denied'):
                    m.setup_worker(c)
                run.assert_not_called()
                prune.assert_not_called()
                c.reconcile.assert_not_called()

    def test_prune_uses_union_of_modes_and_ownership(self):
        import manage
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            c = types.SimpleNamespace(models=root/'models', cfg=root/'config',
                                      c={'node':'worker'}, desired={})
            c.models.mkdir()
            c.cfg.mkdir()
            def weight(name):
                spec = {'source': {'repo': 'test/' + name}}
                folder = c.models / manage.model_id(spec)
                folder.mkdir()
                (folder/manage.MARK).write_text('local-ai-cluster\n')
                (folder/'weight.gguf').write_bytes(b'GGUF')
                return spec, folder
            standard, first = weight('standard')
            alternate, second = weight('alternate')
            _, retired = weight('retired')
            _, personal = weight('personal')
            (personal/manage.MARK).unlink()
            c.desired = {'worker/standard': standard}
            with patch.object(m, 'catalog_models', return_value={'worker/alt': alternate}):
                m.prune_worker_models(c, [], preview=True)
                self.assertTrue(retired.exists())
                m.prune_worker_models(c, [])
                m.prune_worker_models(c, [])
            self.assertFalse(retired.exists())
            self.assertTrue(all((p/'weight.gguf').is_file() for p in (first,second,personal)))

    def test_prune_media_requires_matching_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            c = types.SimpleNamespace(models=root/'gguf', cfg=root/'config', c={'node':'worker'})
            c.cfg.mkdir()
            base = root/'private'
            store = base/'models'
            store.mkdir(parents=True)
            (c.cfg/'media-install.json').write_text(json.dumps({'base':str(base),'node':'worker'}))
            records = {}
            for name in ('shared','retired','modified','personal'):
                f = store/name
                f.write_bytes(b'weights')
                if name != 'personal':
                    records[name] = ['digest',m.file_stamp(f)]
            (store/'modified').write_bytes(b'operator replacement')
            receipt = base/'verified-files.json'
            receipt.write_text(json.dumps(records))
            with patch.object(m, 'manifest', return_value={'models':[{'destination':'shared','bundles':['a','b']}]}):
                m.prune_worker_models(c, ['b'], preview=True)
                self.assertTrue((store/'retired').exists())
                m.prune_worker_models(c, ['b'])
            self.assertFalse((store/'retired').exists())
            self.assertNotIn('retired',m.read(receipt))
            for name in ('shared','modified','personal'):
                self.assertTrue((store/name).exists())

    def test_setup_native_replaces_retired_alias_and_respects_recorded_mode(self):
        import yaml
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            c = types.SimpleNamespace(cfg=cfg,c={'modes':{'alternate':{
                'runtime':'llm','catalog':'abliterated','models':['node/new']}}})
            (cfg/'catalogs').mkdir()
            (cfg/'catalogs/abliterated.yaml').write_text('models: {node/new: {}, node/other: {}}')
            (cfg/'mode-state.json').write_text('{"mode":"alternate"}')
            self.assertEqual(set(yaml.safe_load(m.setup_native(c))['models']),{'node/new'})

    def test_missing_media_uv_uses_verified_release(self):
        import yaml
        c = Mock(bin=Path('bin'), v=yaml.safe_load((m.REPO / 'config/versions.yaml').read_bytes()))
        pin = c.v['media_uv']
        with patch.object(m.shutil, 'which', return_value=None), patch.object(m, 'run') as run:
            self.assertEqual(m.media_uv(c), c.install_archive.return_value)
            c.asset.assert_called_once_with('astral-sh/uv', pin['version'], pin['file'], pin['sha256'], pin['size'])
            c.install_archive.assert_called_once_with(c.bin / ('uv-' + pin['version']), [c.asset.return_value], 'uv')
            run.assert_called_once_with(c.install_archive.return_value, '--version')

    def test_busy_media_and_unknown_queue_refused(self):
        for result in ({'queue_running': [1], 'queue_pending': []},
                       {'queue_running': [], 'queue_pending': [1]}, {}, {'queue_running': None}):
            with self.subTest(result=result), patch.object(m, 'http', return_value=result):
                with self.assertRaises(RuntimeError):
                    m.idle(False, True, '', '')

    def test_activity_probe_failure_prevents_setup_service_stop(self):
        with patch.object(m, 'run') as run, patch.object(m, 'check_llm_requests', side_effect=OSError('offline')):
            with self.assertRaisesRegex(OSError, 'offline'):
                m.idle(True, False, 'http://worker', 'key')
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[-1], 'true')

    def test_transitional_service_refused(self):
        with patch.object(m, 'run', return_value=types.SimpleNamespace(stdout='activating')):
            with self.assertRaises(RuntimeError):
                m.active(m.LLM)

    def test_gpu_unknown_busy_and_probe_error_refused(self):
        with patch.object(m.glob, 'glob', return_value=['/dev/dri/renderD128']):
            for code, out, err in ((0, '12', ''), (1, '', 'permission denied'), (2, '', '')):
                with patch.object(m, 'run', return_value=types.SimpleNamespace(returncode=code, stdout=out, stderr=err)):
                    with self.assertRaises(RuntimeError):
                        m.gpu_free()

    def test_missing_fuser_installed_and_checked_before_setup(self):
        with patch.object(m.shutil, 'which', side_effect=[None, '/usr/bin/apt-get']), patch.object(subprocess, 'run') as install, patch.object(m, 'sudo_probe', return_value=types.SimpleNamespace(returncode=0, stderr='')) as probe:
            m.prepare_gpu_probe()
            install.assert_called_once_with(['sudo', 'apt-get', 'install', '-y', '--no-install-recommends', 'psmisc'], check=True)
            probe.assert_called_once_with('fuser', '-V')

    def test_gpu_unused(self):
        with patch.object(m.glob, 'glob', return_value=['/dev/dri/renderD128']), patch.object(m, 'run', return_value=types.SimpleNamespace(returncode=1, stdout='', stderr='')):
            m.gpu_free()

    def test_no_gpu_is_not_safe(self):
        with patch.object(m.glob, 'glob', return_value=[]), self.assertRaises(RuntimeError):
            m.gpu_free()

    def test_reject_repo_and_relative_storage(self):
        for path in (str(m.REPO / 'private'), str(m.REPO.parent), 'relative-storage'):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                m.private_path(path)

    def test_unit_specifier_injection_refused(self):
        for value in ('%h/path', 'line\nExecStart=bad', '"quoted'):
            with self.assertRaises(RuntimeError):
                m.unit_quote(value)

    def test_all_dry_runs_have_no_effects(self):
        for action in ('general', 'video', 'off', 'provision-media', 'provision-catalog'):
            with patch.object(sys, 'argv', ['modes.py', action, '--node', fixtures.CUDA, '--dry-run']), patch.object(m, 'run', side_effect=AssertionError('service call')), patch.object(m, 'http', side_effect=AssertionError('network')), contextlib.redirect_stdout(io.StringIO()) as out:
                m.main()
                self.assertEqual(json.loads(out.getvalue())['effects'], 'none')

    def test_remote_dry_run_does_not_ssh(self):
        args = argparse.Namespace(node=fixtures.CUDA, action='video', catalog='standard', quiesced=False, dry_run=True, storage=None, bundle='starter')
        with patch.object(m, 'read', return_value={'repo': "~/a b/it's", 'targets': {fixtures.CUDA: 'my-alias'}}), patch.object(subprocess, 'run', side_effect=AssertionError('SSH')), contextlib.redirect_stdout(io.StringIO()) as out:
            m.remote(args)
            self.assertIn('SSH (not executed)', out.getvalue())

    def test_invalid_ssh_target_refused(self):
        args = argparse.Namespace(node=fixtures.CUDA)
        with patch.object(m, 'read', return_value={'targets': {fixtures.CUDA: '-oProxyCommand=bad'}}), self.assertRaises(RuntimeError):
            m.remote(args)

    def test_switch_checks_busy_before_stopping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'config/modes-enabled.json').write_text('{}')
            c = types.SimpleNamespace(role='node', uses_llama_swap=True, endpoint='http://worker', key=lambda _: 'key', stop=Mock())
            fake = types.SimpleNamespace(Cluster=lambda _: c, atomic=Mock())
            with patch.dict(sys.modules, {'manage': fake}), patch.object(m, 'ROOT', root), patch.object(m, 'active', side_effect=[True, False]), patch.object(m, 'check_llm_requests', side_effect=RuntimeError('busy')), patch.object(m, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'busy'):
                    m.switch(fixtures.CUDA, 'off', 'standard', True)
                c.stop.assert_not_called()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[-1], 'true')

    def test_switch_checks_requests_independently_of_loaded_models(self):
        for snapshot, allowed in [({'operation': 'snapshot'}, True),
                                  ({'operation': 'snapshot', 'requests': []}, True),
                                  ({'operation': 'snapshot', 'requests': [{'id': 'pending'}]}, False),
                                  ({'operation': 'snapshot', 'requests': None}, False),
                                  ({'operation': 'remove'}, False)]:
            event = json.dumps(dict(type='inflight', data=json.dumps(snapshot)))
            stream = io.BytesIO(('event:message\ndata:' + event + '\n\n').encode())
            with self.subTest(snapshot=snapshot), patch.object(m, 'open_worker_url', return_value=stream):
                if allowed:
                    m.check_llm_requests('http://worker', 'key')
                else:
                    with self.assertRaises(RuntimeError):
                        m.check_llm_requests('http://worker', 'key')

    def test_switch_requires_quiesced_clients(self):
        with patch.dict(sys.modules, {'manage': types.SimpleNamespace(Cluster=Mock(), atomic=Mock())}):
            with self.assertRaisesRegex(RuntimeError, 'clients'):
                m.switch(fixtures.CUDA, 'video', 'standard', False)

    def test_four_profiles_resolve_every_selected_model(self):
        import yaml
        shared = m.cluster_models()['abliterated']['models']
        media = m.manifest()['models']
        for node in (n for n, spec in fixtures.NODES.items() if spec.get('runtime') == 'llama-swap'):
            profile = fixtures.NODES[node]
            self.assertEqual(set(profile['modes']), set(m.cluster_models()['modes']))
            self.assertEqual(len(profile['modes']), 4)
            for name, mode in profile['modes'].items():
                self.assertEqual(mode['runtime'], 'comfyui' if name.startswith('video') else 'llm')
                if mode['runtime'] == 'comfyui':
                    self.assertEqual(set(mode['models']), {i['destination'] for i in media
                                     if set(mode['bundles']).intersection(i['bundles'])})
                else:
                    available = set(profile['models'])
                    if mode['catalog'] == 'abliterated':
                        available.update(node + '/' + name for name in shared)
                    self.assertTrue(mode['models'] and set(mode['models']) <= available)

    def test_reassign_standard_checkpoint_by_editing_only_mode_map(self):
        from inventory import model_settings
        catalog = m.cluster_models()
        mapping = catalog['modes']['general']['nodes']
        checkpoint = mapping[fixtures.CUDA][0]
        mapping[fixtures.AMD] = checkpoint
        profile = {'node': fixtures.AMD, 'runtime': 'llama-swap'}
        model_settings(profile, catalog)
        alias = fixtures.AMD + '/' + checkpoint
        self.assertEqual(profile['modes']['general']['models'], [alias])
        self.assertEqual(profile['models'][alias], catalog['models'][checkpoint])
        mapping[fixtures.AMD] = 'missing-checkpoint'
        with self.assertRaisesRegex(ValueError, 'unknown or disabled'):
            model_settings(profile, catalog)

    def test_manifest_pins_and_paths(self):
        spec = m.manifest()
        self.assertRegex(spec['comfyui']['revision'], r'^[a-f0-9]{40}$')
        for item in spec['models']:
            self.assertRegex(item['sha256'], r'^[a-f0-9]{64}$')
            self.assertRegex(item['revision'], r'^[a-f0-9]{40}$')
            self.assertNotIn('..', Path(item['destination']).parts)
            self.assertFalse(Path(item['destination']).is_absolute())
            self.assertGreater(item['size'], 0)


if __name__ == '__main__':
    unittest.main()
