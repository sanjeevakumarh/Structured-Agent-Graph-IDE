"""Stage, probe and activate a Mac gateway under the existing LaunchDaemon label."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import plistlib
import socket
import subprocess
import tempfile
import time
import urllib.error

from manage import LABEL, MARK, REPO, api, atomic, download, fail, owned, remove_owned, run, sha


def runtime(c):
    return c.bin / (c.provider + '-' + c.v[c.provider])


def executable(c):
    return runtime(c) / ('bifrost-http' if c.provider == 'bifrost' else 'bin/litellm')


def shim(c):
    return c.bin / ('gateway-http-' + c.v['gateway_http'])


def stage_runtime(c):
    target = runtime(c)
    if c.provider == 'litellm':
        c.install_litellm()
    else:
        arch = {'arm64': 'arm64', 'x86_64': 'amd64'}.get(platform.machine())
        if not arch:
            fail('Unsupported Bifrost Mac architecture')
        pin = c.v['bifrost_macos'][arch]
        if target.exists() and not owned(target):
            fail(f'Unowned gateway directory: {target}')
        if not target.exists():
            target.mkdir()
            atomic(target / MARK, 'local-ai-cluster\n')
        url = f'https://downloads.getmaxim.ai/bifrost/{c.v["bifrost"]}/darwin/{arch}/bifrost-http'
        if executable(c).is_symlink():
            fail('Refusing a symlinked Bifrost executable')
        download(url, executable(c), pin['sha256'], pin['size'])
        executable(c).chmod(0o755)
    env = shim(c)
    if not env.exists():
        run('uv', 'venv', '--python', c.v['python'], env)
        atomic(env / MARK, 'local-ai-cluster\n')
        try:
            run('uv', 'pip', 'install', '--python', env / 'bin/python', 'aiohttp==' + c.v['gateway_http'])
        except BaseException:
            remove_owned(env)
            raise
    if not owned(env):
        fail(f'Unowned gateway HTTP environment: {env}')


def render(c):
    key = c.key('gateway')
    config = dict(provider=c.provider, key=key, executable=str(executable(c)), aliases={})
    if c.provider == 'litellm':
        config.update(native=c.render_litellm(), aliases={a: a for a in c.c['routes']})
        return config
    def secret(label):
        return hmac.new(c.key('worker').encode(), label.encode(), hashlib.sha256).hexdigest()
    vk = 'sk-bf-' + secret('inference')
    providers = {}
    for alias, route in c.c['routes'].items():
        node = 'cluster-' + route['node']
        model = route['model']
        config['aliases'][alias] = node + '/' + model
        upstream = providers.setdefault(node, {
            'custom_provider_config': {'base_provider_type': 'openai'},
            'network_config': {'base_url': route['url'].removesuffix('/v1'), 'allow_private_network': True,
                               'max_retries': 0, 'default_request_timeout_in_seconds': 1800},
            'keys': [{'name': 'local', 'value': 'local-external' if route['external'] else c.key('worker'),
                      'models': [], 'weight': 1}]})
        models = upstream['keys'][0]['models']
        if model not in models:
            models.append(model)
    config.update(vk=vk, native={
        'providers': providers, 'logs_store': {'enabled': False},
        'client': {'enforce_auth_on_inference': True, 'allow_direct_keys': False, 'enable_logging': False},
        'governance': {'auth_config': {'is_enabled': True, 'admin_username': 'cluster',
                                       'admin_password': secret('admin')},
                       'virtual_keys': [{'id': '00000000-0000-4000-8000-000000000001', 'name': 'cluster',
                                         'value': vk, 'allow_all_providers': True, 'is_active': True}]}})
    return config


def launchd_plist(c, command):
    logs = c.root / 'logs'
    logs.mkdir(exist_ok=True)
    plist = {'Label': LABEL, 'ProgramArguments': command, 'UserName': run('id', '-un', capture=True).stdout.strip(),
             'WorkingDirectory': str(c.root), 'RunAtLoad': True, 'KeepAlive': True,
             'EnvironmentVariables': {'HOME': str(Path.home()), 'PATH': '/opt/homebrew/bin:/usr/bin:/bin',
                                      'NO_PROXY': '*', 'no_proxy': '*'},
             'StandardOutPath': str(logs / 'gateway.log'), 'StandardErrorPath': str(logs / 'gateway.log'),
             'ProcessType': 'Background', 'ThrottleInterval': 10, 'Comment': 'local-ai-cluster'}
    return plistlib.dumps(plist)


def install_plist(c, data, *, lint_only=False):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / c.service_path().name
        path.write_bytes(data)
        run('plutil', '-lint', path)
        if not lint_only:
            run('sudo', 'install', '-o', 'root', '-g', 'wheel', '-m', '0644', path, c.service_path())


def verify(c, endpoint):
    for path in ('/v1/models', '/api/providers', '/health'):
        try:
            api(endpoint + path, timeout=3)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                continue
            raise
        fail('Anonymous gateway request accepted: ' + path)
    models = api(endpoint + '/v1/models', c.key('gateway'), timeout=5)
    if {m['id'] for m in models['data']} != set(c.c['routes']):
        fail('Gateway alias inventory mismatch')


def preflight(c, command, config):
    with tempfile.TemporaryDirectory(dir=c.cfg) as folder:
        path = Path(folder) / 'candidate.json'
        atomic(path, config)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        args = [*command[:2], str(path), '127.0.0.1', str(port)]
        proc = subprocess.Popen(args, start_new_session=True, env=dict(os.environ, NO_PROXY='*', no_proxy='*'))
        try:
            endpoint = f'http://127.0.0.1:{port}'
            for _ in range(120):
                if proc.poll() is not None:
                    fail('Staged gateway exited before readiness')
                try:
                    verify(c, endpoint)
                    return
                except urllib.error.URLError as e:
                    if isinstance(e, urllib.error.HTTPError):
                        raise
                time.sleep(.5)
            fail('Staged gateway failed readiness')
        finally:
            import signal
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def activate(c, install=True):
    c.prepare()
    c.service_owned()
    from setup_state import native_receipt
    source = REPO / 'common/gateway_http.py'
    script = shim(c) / ('serve-' + sha(source) + '.py')
    receipt = c.cfg / 'setup-state.json'
    paths = [c.native, c.active, c.service_path(), executable(c), shim(c) / 'bin/python',
             script, c.cfg / 'seed-complete.json', c.cfg / 'worker.key', c.cfg / 'gateway.key']
    retire = c.cfg / 'gateway-retirement.json'
    if install and not retire.exists() and receipt.is_file() and owned(runtime(c)) and owned(shim(c)):
        current = native_receipt(c, paths)
        if current['files'] and json.loads(receipt.read_text()) == current and c.gateway_loaded(privileged=True):
            c.pull_ollama()
            verify(c, c.endpoint)
            c.liveness()
            c.configure_gateway_serve()
            c.prune_ollama()
            return
    if install:
        c.pull_ollama()
        stage_runtime(c)
    if not owned(runtime(c)) or not executable(c).is_file() or not owned(shim(c)):
        fail('Run Mac setup to stage the selected provider')
    if not script.is_file() or sha(script) != sha(source):
        atomic(script, source.read_bytes())
    command = [str(shim(c) / 'bin/python'), str(script), str(c.native), c.c['bind'], str(c.c['port'])]
    config = json.dumps(render(c), sort_keys=True).encode()
    state = json.dumps(dict(service_schema=12, provider=c.provider, endpoint=c.endpoint,
                            models=[], runtimes=[runtime(c).name]), sort_keys=True).encode()
    service = c.service_path()
    previous = service.read_bytes() if service.is_file() else None
    if previous:
        plist = plistlib.loads(previous)
        if plist.get('Label') != LABEL or plist.get('Comment') != 'local-ai-cluster':
            fail('Refusing to replace unowned gateway LaunchDaemon')
    old_state = c.active.read_bytes() if c.active.is_file() else None
    old_config = c.native.read_bytes() if c.native.is_file() else None
    loaded = c.gateway_loaded(privileged=True)
    retiring = set(json.loads(retire.read_text()) if retire.is_file() else [])
    if previous and old_state:
        retiring.update(json.loads(old_state).get('runtimes', []))
    retiring.discard(runtime(c).name)
    def finish():
        if install:
            c.prune_ollama()
        if retiring:
            atomic(retire, json.dumps(sorted(retiring)))
            for name in retiring:
                if Path(name).name == name and name.startswith(('litellm-', 'bifrost-')):
                    old = c.bin / name
                    if owned(old):
                        remove_owned(old)
        retire.unlink(missing_ok=True)
        seed = c.cfg / 'seed-complete.json'
        if not seed.exists() or not same:
            atomic(seed, json.dumps({'gateway_provider': c.provider}))
        atomic(receipt, json.dumps(native_receipt(c, paths)))

    same = (previous and plist.get('ProgramArguments') == command
            and old_state == state and old_config == config)
    if same and loaded:
        verify(c, c.endpoint)
        c.liveness()
        c.configure_gateway_serve()
        finish()
        return
    candidate = launchd_plist(c, command)
    install_plist(c, candidate, lint_only=True)
    preflight(c, command, config)
    # Preserve the old provider, keys, and generated files until every check passes.
    serve_marker = c.cfg / 'gateway-serve.json'
    prior_marker = serve_marker.read_bytes() if serve_marker.is_file() else None
    forwarded = c.gateway_tailnet and c.gateway_forward(int(c.c['port']))
    c.gateway_bootout()
    try:
        atomic(c.native, config)
        atomic(c.active, state)
        install_plist(c, candidate)
        c.start()
        verify(c, c.endpoint)
        c.liveness()
        c.configure_gateway_serve()
    except BaseException as error:
        c.gateway_failure_log(error)
        c.gateway_bootout()
        for path, data in ((c.active, old_state), (c.native, old_config)):
            if data is None:
                path.unlink(missing_ok=True)
            else:
                atomic(path, data)
        if previous:
            install_plist(c, previous)
            if loaded:
                c.gateway_bootstrap()
                c.wait_ready()
        elif service.exists():
            run('sudo', 'rm', '--', service)
        if c.gateway_tailnet and not forwarded and serve_marker.exists():
            c.remove_gateway_serve()
        if prior_marker is not None:
            atomic(serve_marker, prior_marker)
        elif serve_marker.exists():
            serve_marker.unlink()
        raise
    finish()
