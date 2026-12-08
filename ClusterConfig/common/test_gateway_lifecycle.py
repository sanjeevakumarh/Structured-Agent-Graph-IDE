#!/usr/bin/env python3
"""Offline tests for launchd transitions and failure preservation; no real services."""
import json
import tempfile
import profile_fixtures as fixtures
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
import manage as m
import plistlib
import shutil
import gateway
import seed


def result(code=0, stderr=''):
    return SimpleNamespace(returncode=code, stdout='', stderr=stderr)


class GatewayLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        h = patch.object(m.Path, 'home', return_value=home)
        h.start(); self.addCleanup(h.stop)
        self.c = c = m.Cluster(SimpleNamespace(dry_run=True,node=fixtures.GATEWAY, backend=None, yes=True, model=None, prune=False))
        c.host_check = lambda: None
        c.prepare()
        c.service_path = lambda: home / 'gateway.plist'
        c.service_path().write_text('local-ai-cluster')
        c.key = lambda name: 'sk-' + name + 'x'*40
        c.configure_gateway_serve = MagicMock()

    def test_bootstrap_loaded_is_noop(self):
        with patch.object(self.c, 'gateway_loaded', return_value=True), patch.object(m, 'run') as run:
            self.c.gateway_bootstrap()
            run.assert_not_called()

    def test_bootout_waits_for_unload(self):
        with patch.object(self.c, 'gateway_loaded', side_effect=[True, True, False]), patch.object(m, 'run', return_value=result()) as run, patch.object(m.time, 'sleep'):
            self.c.gateway_bootout()
            run.assert_called_once_with('sudo','launchctl','bootout','system/'+m.LABEL,check=False,capture=True)

    def test_bootstrap_eio_when_job_loaded_is_idempotent(self):
        with patch.object(self.c, 'gateway_loaded', side_effect=[False, True]), patch.object(m, 'run', side_effect=[result(),result(),result(5,'Input/output error')]) as run:
            self.c.gateway_bootstrap()
            self.assertEqual(run.call_count,3)

    def test_bootstrap_reports_real_failure(self):
        with patch.object(self.c, 'gateway_loaded', return_value=False), patch.object(m, 'run', side_effect=[result(),result(),result(5,'Input/output error'),result(5,'Input/output error')]), patch.object(m.time,'sleep'):
            with self.assertRaisesRegex(RuntimeError,'bootstrap failed.*Input/output error'):
                self.c.gateway_bootstrap()

    def test_diagnostics_redacts_keys(self):
        c=self.c
        logs=c.root/'logs';logs.mkdir();(logs/'gateway.log').write_text(c.key('gateway'))
        with patch.object(m,'run',return_value=result()):
            c.gateway_failure_log(RuntimeError(c.key('worker')))
        report=next((c.root/'benchmarks').glob('gateway-failure-*.log'))
        self.assertNotIn(c.key('gateway'),report.read_text())
        self.assertNotIn(c.key('worker'),report.read_text())
        self.assertIn('[REDACTED]',report.read_text())

    def simulate_mac(self, legacy=False):
        c = self.c
        c.service_path().unlink()
        self.loaded = False
        self.events = []
        for key in ('worker', 'gateway'):
            m.atomic(c.cfg / (key + '.key'), c.key(key))
        def plist(args):
            c.service_path().write_bytes(plistlib.dumps(dict(Label=m.LABEL, Comment='local-ai-cluster',
                                                             ProgramArguments=args)))
        if legacy:
            old = c.litellm_venv
            (old / 'bin').mkdir(parents=True)
            m.atomic(old / m.MARK, 'local-ai-cluster\n')
            (old / 'bin/litellm').touch()
            plist([str(old / 'bin/litellm'), '--config', str(c.cfg / 'litellm.yaml')])
            m.atomic(c.cfg / 'litellm.yaml', 'legacy-config')
            m.atomic(c.active, json.dumps(dict(endpoint=c.endpoint,runtimes=[old.name])))
            m.atomic(c.cfg / 'seed-complete.json', '{}')
            self.loaded = True
        def stage(c):
            for directory, exe in [(gateway.runtime(c), gateway.executable(c)),
                                   (gateway.shim(c),gateway.shim(c)/'bin/python')]:
                exe.parent.mkdir(parents=True,exist_ok=True)
                exe.touch()
                m.atomic(directory / m.MARK,'local-ai-cluster\n')
            self.events.append('stage')
        def start():
            self.loaded = True
            self.events.append('start')
        def stop():
            self.loaded = False
            self.events.append('stop')
        def install(*args, **kwargs):
            if args[:2] == ('plutil','-lint'):
                self.assertEqual(plistlib.loads(args[-1].read_bytes())['Label'],m.LABEL)
                return
            if args[:2] == ('id','-un'):
                return SimpleNamespace(stdout='testuser')
            if args[:2] == ('sudo','rm'):
                args[-1].unlink()
                return
            self.assertEqual(args[:2],('sudo','install'))
            shutil.copyfile(args[-2],args[-1])
        for obj,name,impl in [(gateway,'stage_runtime',stage),(gateway,'preflight',lambda *a:self.events.append('probe')),
                              (gateway,'verify',lambda *a:self.events.append('verify')),(gateway,'run',install),
                              (c,'gateway_loaded',lambda **kw:self.loaded),(c,'gateway_bootout',stop),
                              (c,'start',start),(c,'pull_ollama',lambda:None),
                              (c,'gateway_bootstrap',start),(c,'wait_ready',lambda:None),
                              (c,'gateway_forward',lambda port:True),(c,'liveness',lambda:None),
                              (c,'gateway_failure_log',lambda error:None)]:
            patcher=patch.object(obj,name,side_effect=impl)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_fresh_and_repeat(self):
        self.simulate_mac()
        seed.deploy(self.c)
        self.assertEqual(self.events,['stage','probe','stop','start','verify'])
        self.events.clear()
        gateway.activate(self.c)
        self.assertEqual(self.events,['verify'])

    def test_legacy_upgrade_and_switch_back(self):
        from inventory import runtime_name
        self.assertEqual(runtime_name({'role':'gateway'}),'bifrost')
        c=self.c
        self.simulate_mac(legacy=True)
        operator=c.bin/'other-operator-install'
        operator.mkdir()
        keys=(c.cfg/'worker.key').read_bytes(),(c.cfg/'gateway.key').read_bytes()
        m.atomic(c.cfg/'setup-state.json', '{"files":"old-litellm-receipt"}')
        with patch.object(m,'Cluster',return_value=c), patch.object(m.sys,'argv',['manage.py',fixtures.GATEWAY]), \
             patch.object(m,'fcntl',SimpleNamespace(flock=lambda *a:None,LOCK_EX=1,LOCK_NB=2)):
            m.main()
        self.assertFalse(c.litellm_venv.exists())
        first=gateway.runtime(c)
        c.c['gateway_provider']=c.provider='litellm'
        gateway.activate(c)
        self.assertFalse(first.exists())
        self.assertTrue(operator.is_dir())
        self.assertTrue(c.litellm_venv.is_dir())
        self.assertEqual(keys,((c.cfg/'worker.key').read_bytes(),(c.cfg/'gateway.key').read_bytes()))
        self.assertEqual(json.loads(c.active.read_text())['provider'],'litellm')

    def test_failed_activation_restores_legacy(self):
        self.simulate_mac(legacy=True)
        c=self.c
        state, service=c.active.read_bytes(),c.service_path().read_bytes()
        with patch.object(gateway,'verify',side_effect=RuntimeError('wrong key')):
            with self.assertRaisesRegex(RuntimeError,'wrong key'):
                gateway.activate(c)
        self.assertTrue(self.loaded)
        self.assertEqual((state,service),(c.active.read_bytes(),c.service_path().read_bytes()))
        self.assertFalse(c.native.exists())
        self.assertTrue(c.litellm_venv.exists())
        self.assertEqual((c.cfg/'litellm.yaml').read_text(),'legacy-config')

    def test_failed_switch_back_restores_bifrost(self):
        self.simulate_mac()
        c = self.c
        gateway.activate(c)
        saved = [path.read_bytes() for path in (c.native, c.active, c.service_path())]
        original = gateway.runtime(c)
        c.c['gateway_provider'] = c.provider = 'litellm'
        with patch.object(c, 'liveness', side_effect=RuntimeError('embedding failed')):
            with self.assertRaisesRegex(RuntimeError, 'embedding failed'):
                gateway.activate(c)
        self.assertTrue(self.loaded)
        self.assertTrue(original.is_dir())
        self.assertEqual(saved, [path.read_bytes() for path in (c.native, c.active, c.service_path())])

    def test_failed_fresh_install_removes_new_plist(self):
        self.simulate_mac()
        c=self.c
        with patch.object(c,'start',side_effect=RuntimeError('bootstrap failed')):
            with self.assertRaisesRegex(RuntimeError,'bootstrap failed'):
                gateway.activate(c)
        self.assertFalse(self.loaded)
        for path in (c.native,c.active,c.service_path(),c.cfg/'seed-complete.json'):
            self.assertFalse(path.exists())

    def test_unmarked_previous_runtime_survives(self):
        self.simulate_mac(legacy=True)
        old = self.c.litellm_venv
        (old / m.MARK).unlink()
        gateway.activate(self.c)
        self.assertTrue((old / 'bin/litellm').is_file())

    def test_preflight_failure_leaves_active_job(self):
        self.simulate_mac(legacy=True)
        with patch.object(gateway,'preflight',side_effect=RuntimeError('invalid config')):
            with self.assertRaisesRegex(RuntimeError,'invalid config'):
                gateway.activate(self.c)
        self.assertTrue(self.loaded)
        self.assertNotIn('stop',self.events)

    def test_ollama_retirement_preserves_changed_untracked_and_loaded_tags(self):
        c = self.c
        base = 'http://localhost:11434'
        c.c['nodes'] = {c.a.node:{'url':base+'/v1'}}
        c.c['routes'] = {'embedding':{'node':c.a.node,'model':'wanted'}}
        receipt = c.cfg/'ollama-managed.json'
        receipt.write_text(json.dumps({base:{n:'original' for n in ('wanted','retired','loaded','changed')}}))
        current = {n:'original' for n in ('wanted','retired','loaded','personal')}
        current['changed'] = 'replacement'
        stats = [{'models':[{'name':n,'digest':d} for n,d in current.items()]},{'models':[{'name':'loaded'}]}]
        with patch.object(m,'api',side_effect=stats), patch.object(m,'run') as run:
            c.prune_ollama()
            self.assertEqual(run.call_args.args,('ollama','rm','retired'))
            run.assert_called_once()
        self.assertEqual(set(json.loads(receipt.read_text())[base]),{'wanted','loaded'})

    def test_gateway_tailnet_uses_loopback(self):
        self.assertEqual(self.c.endpoint, 'http://127.0.0.1:4001')
        self.assertTrue(self.c.gateway_tailnet)

    def test_private_serve_config(self):
        c=self.c
        with patch.object(c,'gateway_serve_config',return_value={'TCP':{'4001':{'TCPForward':'127.0.0.1:4001'}}}):
            self.assertTrue(c.gateway_forward(4001))
        with patch.object(c,'gateway_serve_config',return_value={'TCP':{'4001':{'HTTP':True}}}):
            with self.assertRaisesRegex(RuntimeError,'different handler'): c.gateway_forward(4001)
        with patch.object(c,'gateway_serve_config',return_value={'AllowFunnel':{'example.ts.net:4001':True}}):
            with self.assertRaisesRegex(RuntimeError,'Funnel'): c.gateway_forward(4001)

    def test_serve_install_and_retire_owned_port(self):
        c=self.c
        with patch.object(c,'gateway_forward',side_effect=[None,{'TCPForward':'127.0.0.1:4001'}, {'TCPForward':'127.0.0.1:4001'}]), patch.object(c,'tailscale') as cli:
            m.Cluster.configure_gateway_serve(c)
            cli.assert_called_once_with('serve','--bg','--tcp=4001','tcp://127.0.0.1:4001')
            self.assertTrue((c.cfg/'gateway-serve.json').is_file())
            c.remove_gateway_serve()
            cli.assert_called_with('serve','--tcp=4001','off')
            self.assertFalse((c.cfg/'gateway-serve.json').exists())

    def test_serve_idempotent_and_no_unowned_removal(self):
        c=self.c
        with patch.object(c,'gateway_forward',return_value={'TCPForward':'127.0.0.1:4001'}), patch.object(c,'tailscale') as cli:
            c.remove_gateway_serve()  # no marker
            m.Cluster.configure_gateway_serve(c)
            cli.assert_not_called()

    def test_local_readiness_uses_direct_api(self):
        with patch.object(m,'api',return_value={'data':[]}) as api:
            self.c.wait_ready()
            api.assert_called_once_with('http://127.0.0.1:4001/v1/models',self.c.key('gateway'),timeout=2)
