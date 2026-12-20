"""Offline suite checks, using fixture endpoints and no live services."""
import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import profile_fixtures as fixtures
from release import version
from setup_state import fingerprint

# Windows controllers run these tests without acquiring a POSIX worker lock.
with patch.dict(sys.modules, {'fcntl': Mock(LOCK_EX=2, LOCK_NB=4)}) if os.name == 'nt' else nullcontext():
    import suites
    import video_suite


class SuiteTests(unittest.TestCase):
    def test_completion_uses_only_selected_alternate_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            node = fixtures.AMD
            profile = fixtures.NODES[node]
            selection = profile['modes']['general-abliterated']
            c = Mock(c=profile, role='node', uses_native_api=False, desired=profile['models'], endpoint='http://worker')
            args = argparse.Namespace(node=node, suite='smoketest', profile='general-abliterated', quiesced=True)
            rows = []
            with patch.object(suites, 'Cluster', return_value=c), patch.object(suites, 'ROOT', Path(tmp)), patch.object(suites, 'switch') as switch, patch.object(suites, 'write'), patch.object(suites, 'api', return_value={'choices': [{'message': {'content': 'Hello world'}}]}) as api:
                suites.run_suite(args)
                rows = [call.args[2]['model'] for call in api.call_args_list]
                switch.assert_called_once_with(node, 'general', 'abliterated', True, args.profile)
            self.assertEqual(rows, selection['models'])

    def test_calibration_bounds_contexts_and_stops_after_failed_trial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c = Mock(c=fixtures.NODES[fixtures.AMD], models=root, backend='test', v={'llama_cpp':'test'})
            c.isolated_gpu.return_value = nullcontext()
            alias = 'example'
            specs = {alias: dict(source={'repo':'test/one'}, context=32768, target_context=131072)}
            with patch.object(suites, 'ROOT', root), patch.object(suites, 'idle'), patch.object(suites, 'active', return_value=False), patch.object(suites, 'gpu_free'), patch.object(suites, 'owned', return_value=True), patch.object(suites, 'read', return_value=[]), patch.object(suites.fcntl, 'flock'), patch.object(suites, 'candidate', side_effect=[{'passed':True}, {'passed':False}]) as measure:
                rows = list(suites.language_trials(c, {'models':[alias]}, specs, root))
            self.assertEqual([r['passed'] for r in rows], [True, False])
            self.assertEqual([call.args[3] for call in measure.call_args_list], [8192, 32768])
            self.assertEqual(measure.call_args.args[7]['trials'], 1)

    def test_video_suite_samples_all_selected_denoisers_and_counts_decoded_frames(self):
        for node in (fixtures.AMD, fixtures.CUDA):
            for mode in ('video', 'video-abliterated'):
                selection = fixtures.NODES[node]['modes'][mode]
                seen = set()
                outputs = {}
                def api(url, payload=None):
                    if payload:
                        graph = payload['prompt']
                        for key, step in graph.items():
                            kind, inputs = step['class_type'], step['inputs']
                            if kind == 'UNETLoader':
                                seen.add('diffusion_models/' + inputs['unet_name'])
                            if 'length' in inputs:
                                length = inputs['length']
                            if kind == 'PreviewImage':
                                output = key
                        outputs['job'] = dict(status={'status_str': 'success'}, outputs={output: {'images': [{}] * length}})
                        return {'prompt_id': 'job'}
                    return outputs
                with self.subTest(node=node, mode=mode), patch.object(video_suite, 'idle'), patch.object(video_suite, 'api', side_effect=api):
                    rows = list(video_suite.render_trials(selection, True))
                    self.assertEqual(seen, {p for p in selection['models'] if p.startswith('diffusion_models/')})
                    self.assertEqual(len(rows), 5 * len({r['family'] for r in rows}))
                    self.assertEqual([r['repeat'] for r in rows if r['frames'] == 81], [1, 2] * len({r['family'] for r in rows}))

    def test_xpu_receipt_requires_completed_trials_and_visual_approval(self):
        import json
        import modes
        selection = {'bundles': ['sample']}
        trial = {'family': 'i2v', 'preview': '/view?filename=sample.webp'}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {'video_suite': video_suite}), patch.object(
                modes, 'write', side_effect=lambda path, data: path.write_text(json.dumps(data))), patch.object(
                modes, 'ROOT', Path(tmp)), patch.object(
                modes, 'bundle_hash', return_value='weights'), patch.object(video_suite, 'render_trials',
                return_value=[trial]), patch('builtins.input', side_effect=['no', 'yes']):
            (Path(tmp) / 'config').mkdir()
            with self.assertRaises(RuntimeError):
                modes.review_media_outputs('worker', 'manifest', selection)
            with self.assertRaises(modes.ReviewRequired):
                modes.check_media_review('worker', 'manifest', 'sample')
            modes.review_media_outputs('worker', 'manifest', selection)
            modes.check_media_review('worker', 'manifest', 'sample')
            with self.assertRaises(modes.ReviewRequired):
                modes.check_media_review('worker', 'other-manifest', 'sample')

    def test_setup_smoke_prefers_resident_then_smallest_total_weights(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            c = Mock(models=Path(tmp), endpoint='http://worker')
            models = {}
            for alias, sizes in [('large', [5, 40]), ('small', [30])]:
                folder = c.models / alias
                folder.mkdir()
                (folder / 'weights.json').write_text(json.dumps([{'size': n} for n in sizes]))
                models[alias] = {'cmd': 'server --model "' + (folder / 'part.gguf').as_posix() + '"'}
            for running, expected in [([], 'small'), ([{'state': 'ready', 'model': 'large'}], 'large')]:
                with patch.dict(suites.Cluster.setup_smoke_alias.__globals__, api=Mock(return_value={'running': running})):
                    self.assertEqual(suites.Cluster.setup_smoke_alias(c, models, 'key'), expected)

    def test_file_stamp_changes_on_missing_or_replaced_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            asset = Path(tmp) / 'weight'
            asset.write_bytes(b'one')
            original = fingerprint({}, [asset])
            self.assertEqual(original, fingerprint({}, [asset]))
            asset.unlink()
            self.assertIsNone(fingerprint({}, [asset]))
            asset.write_bytes(b'another')
            self.assertNotEqual(original, fingerprint({}, [asset]))

    def test_release_revision_increments_and_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                subprocess.run(['git', '-C', tmp, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                                '-c', 'commit.gpgsign=false', *args], capture_output=True, check=True)
            git('init')
            path = root / 'VERSION'
            path.write_text('1.0.0')
            git('add', 'VERSION')
            git('commit', '-m', 'release')
            self.assertEqual(version(root), '1.0.0')
            git('commit', '--allow-empty', '-m', 'revision')
            self.assertEqual(version(root), '1.0.1')
            path.write_text('1.1.0')
            git('commit', '-am', 'minor')
            self.assertEqual(version(root), '1.1.0')

