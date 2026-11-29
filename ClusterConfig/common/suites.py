"""Mode-scoped worker tests. Use staged assets and the normal service lifecycle."""
import argparse
import fcntl
import time
import uuid

from calibrate import candidate
from inventory import cluster_models, profiles
from manage import Cluster, api, flash_mode, model_id, owned
from modes import (ROOT, LLM, MEDIA, active, catalog_models, gpu_free, idle,
                   read, require, switch, write)


def language_trials(c, selection, specs, reportdir):
    cfg = dict(c.c['calibration'], hardware=c.c['hardware'], trials=1)
    idle(active(LLM), active(MEDIA), c.endpoint, c.key('worker'))
    with c.isolated_gpu(), (ROOT / '.accelerator.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        gpu_free()
        for alias in selection['models']:
            spec = specs[alias]
            folder = c.models / model_id(spec)
            require(owned(folder), 'Missing staged weights for ' + alias)
            records = read(folder / 'weights.json')
            contexts = sorted(set([min(8192, max(1024, spec['context'] // 2)), spec['context'],
                                   spec.get('target_context', spec['context'])]))
            logs = reportdir / alias.replace('/', '--')
            logs.mkdir()
            for ctx in contexts:
                row = candidate(c, alias, spec, ctx, spec.get('cache_type_k', 'f16'),
                                spec.get('cache_type_v', 'f16'), flash_mode(spec.get('flash_attention', 'auto')),
                                cfg, folder, records, logs)
                yield dict(row, model=alias, backend=c.backend, engine=c.v['llama_cpp'], logs=str(logs))
                if not row['passed']:
                    break


def locked_suite(args):
    ROOT.mkdir(exist_ok=True)
    with (ROOT / '.manage.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_suite(args)


def run_suite(args):
    c = Cluster(argparse.Namespace(node=args.node, backend=None, dry_run=False, model=None))
    name = args.suite
    calibrating = name == 'calibrate'
    directory = ROOT / 'benchmarks' / f'{args.profile}-{name}-{uuid.uuid4().hex[:10]}'
    directory.mkdir(parents=True)
    path = directory / 'report.json'
    report = dict(node=args.node, mode=args.profile, suite=name, results=[], passed=False)
    print(f'{args.node}: {path}', flush=True)

    def record(row):
        report['results'].append(row)
        write(path, report)
        print(f"{args.node}: {row.get('model', c.role)} | {'PASS' if row['passed'] else 'FAIL'}", flush=True)

    try:
        if c.role == 'gateway':
            advertised = api(c.endpoint + '/v1/models', c.key('gateway'))
            ids = {item['id'] for item in advertised['data']}
            if cluster_models()['modes'][args.profile]['runtime'] == 'llm':
                nodes = profiles()
                for node, member in c.c['nodes'].items():
                    if not member.get('enabled'):
                        continue
                    profile = nodes[node]
                    expected = (profile['modes'][args.profile]['models'] if profile.get('runtime') == 'llama-swap'
                                else [alias for alias, spec in profile.get('edge_models', {}).items()
                                      if spec.get('enabled', True)])
                    require(set(expected) <= ids, f'Gateway missing routes for {node}: {set(expected) - ids}')
                c.liveness()
            record(dict(model='gateway', check='gateway readiness', passed=True))
        elif c.uses_native_api:
            require(cluster_models()['modes'][args.profile]['runtime'] == 'llm',
                    f'{args.node} has no media runtime for {args.profile}')
            from edge import Edge
            edge = Edge(c)
            for alias, spec in edge.models.items():
                for tokens in ([32, 128, 256] if calibrating else [64]):
                    prompt = ('Describe a walk in the mountains in detail.' if calibrating else 'Say hello world.')
                    result = edge.request(spec, prompt, tokens=tokens)
                    result.pop('text', None)
                    record(dict(result, model=alias, max_tokens=tokens, passed=True))
        else:
            selection = c.c['modes'][args.profile]
            language = selection['runtime'] == 'llm'
            catalog = selection.get('catalog', 'standard')
            switch(args.node, 'general' if language else 'video', catalog, args.quiesced, args.profile)
            if language:
                specs = c.desired if catalog == 'standard' else catalog_models(c)
                if calibrating:
                    for row in language_trials(c, selection, specs, directory):
                        record(row)
                else:
                    for alias in selection['models']:
                        started = time.monotonic()
                        try:
                            response = api(c.endpoint + '/v1/chat/completions', c.key('worker'),
                                           dict(model=alias, messages=[dict(role='user', content='Reply with hello world.')],
                                                max_tokens=256, **specs[alias].get('test_request', {})), 600)
                            content = response['choices'][0]['message'].get('content')
                            require(isinstance(content, str) and content.strip(), alias + ': empty visible reply')
                        except (OSError, ValueError, KeyError, IndexError, RuntimeError) as error:
                            record(dict(model=alias, seconds=round(time.monotonic()-started, 2), passed=False, error=str(error)))
                            continue
                        record(dict(model=alias, seconds=round(time.monotonic()-started, 2), passed=True))
            else:
                from video_suite import render_trials
                for row in render_trials(selection, calibrating):
                    record(row)
        require(report['results'] and all(row['passed'] for row in report['results']), 'Suite has failed trials')
        report['passed'] = True
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        write(path, report)
