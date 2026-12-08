#!/usr/bin/env python3
"""Optional, one-shot mode control. Never calls seed or reconciles during a switch."""
import argparse
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request

REPO = Path(__file__).resolve().parents[1]
ROOT = Path.home() / 'inference'
LLM = 'local-ai-inference.service'
MEDIA = 'local-ai-media.service'
from inventory import profiles, gateway, members, cluster_models
from setup_state import components, checkout_stamp, file_stamp


def media_backend(node):
    backend = profiles()[node].get('media_backend')
    require(backend in ('cuda', 'xpu', 'rocm'), 'No supported media backend configured for ' + node)
    return backend


def run(*args, check=True):
    return subprocess.run(list(map(str, args)), check=check, text=True, capture_output=True)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    from manage import atomic
    atomic(path, json.dumps(value, indent=2) + '\n')


def open_worker_url(url, key=None):
    req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + key} if key else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=8)


def http(url, key=None):
    with open_worker_url(url, key) as response:
        return json.load(response)


def check_llm_requests(endpoint, key):
    # v277 sends an initial request snapshot on its UI event stream. It includes
    # requests waiting for a model, and omits the requests field when idle.
    with open_worker_url(endpoint + '/api/events', key) as response:
        for _ in range(100):
            line = response.readline(1 << 20)
            if not line or not line.endswith(b'\n'):
                break
            if not line.startswith(b'data:'):
                continue
            event = json.loads(line[5:])
            if event.get('type') != 'inflight':
                continue
            update = json.loads(event['data'])
            if update.get('operation') != 'snapshot':
                continue
            requests = update.get('requests', [])
            require(isinstance(requests, list), 'Invalid llama-swap request snapshot')
            require(not requests, f'LLM has {len(requests)} outstanding request(s); retry after they finish')
            return
    raise RuntimeError('Could not verify llama-swap request activity; worker left running')


def active(unit):
    state = run('systemctl', 'show', unit, '-p', 'ActiveState', '--value').stdout.strip()
    require(state in ('active', 'inactive', 'failed'), 'Unknown/transitional service state: ' + unit + ': ' + state)
    return state == 'active'


def idle(llm, media, endpoint, key):
    if llm:
        # Collect sudo credentials before checking for work so the snapshot does
        # not go stale while waiting for a password. Clients must be quiesced.
        run('sudo', *([] if sys.stdin.isatty() else ['-n']), 'true')
        check_llm_requests(endpoint, key)
    if media:
        result = http('http://127.0.0.1:8188/queue')
        require(isinstance(result, dict) and all(isinstance(result.get(k), list) for k in ('queue_running', 'queue_pending')),
                'Unknown media queue state; refusing switch')
        require(not result['queue_running'] and not result['queue_pending'], 'Media has running or queued jobs')


def sudo_probe(*args):
    options = [] if sys.stdin.isatty() else ['-n']
    return run('sudo', *options, *args, check=False)


def prepare_gpu_probe():
    if not shutil.which('fuser'):
        require(shutil.which('apt-get'), 'Install fuser (psmisc) on this worker, then rerun setup')
        print('Installing psmisc for GPU ownership checks', flush=True)
        subprocess.run(['sudo', 'apt-get', 'install', '-y', '--no-install-recommends', 'psmisc'], check=True)
    result = sudo_probe('fuser', '-V')
    require(result.returncode == 0, 'Cannot run fuser as root: ' + result.stderr.strip())


def gpu_free():
    devices = sorted(set(glob.glob('/dev/nvidia[0-9]*') + glob.glob('/dev/dri/renderD*') + glob.glob('/dev/kfd')))
    require(devices, 'No GPU device files; cannot establish exclusive ownership')
    result = sudo_probe('fuser', *devices)
    if result.returncode == 0 and result.stdout.strip():
        raise RuntimeError(f"GPU device in use ({', '.join(devices)}); owner PID(s): {result.stdout.strip()}")
    require(result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip(),
            f"GPU ownership check failed (exit {result.returncode}): {result.stderr.strip() or 'unexpected fuser output'}")


def private_path(value):
    raw = Path(value).expanduser()
    require(raw.is_absolute(), 'Private storage must be an absolute path')
    path = raw.resolve()
    require(path.is_absolute() and path != Path.home() and path != Path('/'), 'Choose a dedicated private directory')
    require(not path.is_relative_to(REPO.parent.resolve()) and not REPO.resolve().is_relative_to(path),
            'Private media must be outside the repository')
    require(not any(x.lower() in ('onedrive', 'dropbox', 'google drive') for x in path.parts), 'Use non-synced private storage')
    return path


def unit_quote(value):
    text = str(value)
    require(not re.search(r'[\r\n%"\\]', text), 'Unsupported systemd path character')
    return '"' + text + '"'


def install_text(path, text):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / path.name
        source.write_text(text)
        if path.name == MEDIA:
            result = run('systemd-analyze', 'verify', source, check=False)
            require(result.returncode == 0, 'Invalid media service: ' + result.stderr.strip())
        run('sudo', 'install', '-D', '-m', '0644', source, path)


def interlock():
    """Lifetime flock is shared by both services, including manual/reboot starts."""
    source = Path('/etc/systemd/system') / LLM
    require(source.is_file() and 'local-ai-cluster' in source.read_text(), 'Provision General Purpose first')
    commands = re.findall(r'^ExecStart=(.+)$', source.read_text(), re.M)
    require(len(commands) == 1, 'Expected one managed inference ExecStart')
    drop = source.with_name(LLM + '.d') / '50-mode-ownership.conf'
    text = '# local-ai-cluster mode ownership\n[Service]\nExecStart=\nExecStart=/usr/bin/flock --no-fork -n ' + unit_quote(ROOT / '.accelerator.lock') + ' ' + commands[0] + '\n'
    if drop.exists():
        require(drop.read_text() == text, 'Existing ownership drop-in differs; review manually')
    else:
        install_text(drop, text)
    run('systemctl', '--version')
    run('sudo', 'systemctl', 'daemon-reload')


def manifest():
    import yaml
    runtime = yaml.safe_load((REPO / 'config/profiles/media.yaml').read_text())
    return dict(runtime, models=cluster_models()['media_models'])


def enabled():
    write(ROOT / 'config/modes-enabled.json', {'preserve_installed_profiles': True})


def catalog_models(c):
    import yaml
    shared = cluster_models()['abliterated']['models']
    node = c.c['node']
    available = {**c.desired, **{node + '/' + name: spec for name, spec in shared.items()}}
    return {alias: available[alias] for mode in c.c['modes'].values()
            if mode.get('catalog') == 'abliterated' for alias in mode['models']}


def provision_catalog(node, catalog):
    import yaml
    from manage import Cluster, atomic
    args = argparse.Namespace(node=node, backend=None, dry_run=False)
    c = Cluster(args)
    require(c.uses_llama_swap, 'Language catalogs are provisioned on workers')
    c.service_owned()
    enabled()  # Block legacy seed/prune before the first profile download.
    dest = ROOT / 'config/catalogs'
    dest.mkdir(parents=True, exist_ok=True)
    require(c.native.is_file(), 'Provision General Purpose first')
    if catalog == 'abliterated':
        c.desired = catalog_models(c)
        c.c['resident_groups'] = []
    else:
        c.desired = {alias: c.desired[alias] for mode in c.c['modes'].values()
                     if mode.get('catalog') == 'standard' for alias in mode['models']}
    c._reuse_verified = True
    rendered, _ = c.render_worker()
    atomic(dest / (catalog + '.yaml'), yaml.safe_dump(rendered, sort_keys=False))
    interlock()
    print('Catalog staged; no services started. Validate compatibility and model quality separately.')


def media_uv(c):
    binary = shutil.which('uv')
    if binary is None:
        pin = c.v['media_uv']
        archive = c.asset('astral-sh/uv', pin['version'], pin['file'], pin['sha256'], pin['size'])
        binary = c.install_archive(c.bin / ('uv-' + pin['version']), [archive], 'uv')
    run(binary, '--version')
    return binary


def media_unit(base, runtime, backend):
    env = base / 'venv'
    command = [env / 'bin/python', runtime / 'main.py', '--listen', '127.0.0.1', '--port', '8188',
               '--base-directory', base, '--models-directory', '${MEDIA_MODELS}', '--disable-auto-launch', '--disable-all-custom-nodes',
               '--offline', '--use-pytorch-cross-attention', '--lowvram']
    if backend == 'cuda':
        command += ['--cuda-device', '0']
    unit = '# local-ai-cluster private media\n[Unit]\nDescription=Private local ComfyUI\n[Service]\n'
    unit += 'User=' + run('id', '-un').stdout.strip() + '\nUMask=0077\n'
    unit += 'WorkingDirectory=' + str(base) + '\n'
    unit += 'ExecStart=/usr/bin/flock --no-fork -n ' + unit_quote(ROOT / '.accelerator.lock') + ' ' + ' '.join(map(unit_quote, command)) + '\n'
    unit += 'EnvironmentFile=' + str(ROOT / 'config/media.env') + '\n'
    unit += 'Environment="HF_HUB_OFFLINE=1" "TRANSFORMERS_OFFLINE=1" "HF_HUB_DISABLE_TELEMETRY=1"\n'
    unit += 'Environment="XDG_CACHE_HOME=' + str(base / 'cache') + '"\n'
    unit += 'NoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\nReadWritePaths=' + unit_quote(base) + ' ' + unit_quote(ROOT) + '\n'
    unit += 'IPAddressDeny=any\nIPAddressAllow=localhost\nRestart=no\nTimeoutStopSec=120\n'
    return unit


def repair_media_unit(install, path, node, base):
    receipt = read(install)
    require(receipt['node'] == node and private_path(receipt['base']) == base,
            'Installed media path differs from the node configuration')
    expected = media_unit(base, Path(receipt['runtime']), media_backend(node)).encode()
    # Previous releases quoted scalar paths as if they were ExecStart arguments.
    legacy = re.sub(rb'^(WorkingDirectory|EnvironmentFile)=(.+)$', rb'\1="\2"', expected, flags=re.M)
    if not path.exists() and receipt['unit'] in {hashlib.sha256(data).hexdigest() for data in (expected, legacy)}:
        install_text(path, expected.decode())
        run('sudo', 'systemctl', 'daemon-reload')
        write(install, dict(receipt, unit=digest(path)))
        return
    current = path.read_bytes()
    if current == expected and receipt['unit'] == hashlib.sha256(expected).hexdigest():
        return
    require(current in (legacy, expected) and receipt['unit'] == hashlib.sha256(legacy).hexdigest(),
            'Installed media unit differs from the managed configuration')
    if current == legacy:
        install_text(path, expected.decode())
    run('sudo', 'systemctl', 'daemon-reload')
    write(install, dict(receipt, unit=digest(path)))


def provision_media(node, storage, uv):
    backend = media_backend(node)
    require(storage, '--storage is required for provision-media')
    base = private_path(storage)
    spec = manifest()
    runtime = base / ('comfy-' + spec['comfyui']['revision'])
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(base.stat().st_mode & 0o077 == 0, 'Private directory must have mode 700')
    enabled()
    if not runtime.exists():
        run('git', 'clone', '--no-checkout', spec['comfyui']['url'], runtime)
        run('git', '-C', runtime, 'checkout', '--detach', spec['comfyui']['revision'])
    require(run('git', '-C', runtime, 'rev-parse', 'HEAD').stdout.strip() == spec['comfyui']['revision'], 'ComfyUI revision mismatch')
    require(not run('git', '-C', runtime, 'status', '--porcelain', '--untracked-files=no').stdout.strip(), 'ComfyUI source has edits')
    env = base / 'venv'
    marker = base / '.cluster-media-venv'
    owner = node + ' ' + spec['comfyui']['revision']
    if env.exists() or marker.exists():
        require(marker.is_file() and marker.read_text() == owner, 'Existing media venv has a different owner')
    else:
        marker.write_text(owner)
    if not (env / 'bin/python').is_file():
        run(uv, 'venv', '--python', spec['python'], env)
    constraints = base / 'constraints.txt'
    constraints.write_text('\n'.join(k + '==' + v for k, v in spec['pytorch'].items()) + '\n')
    if backend == 'rocm':
        packages = spec['rocm_wheels']
        constraints.write_text('\n'.join(url.split('/')[-1].split('-cp')[0].replace('%2B', '+').replace('-', '==', 1)
                                         for url in packages) + '\n')
    else:
        packages = ['--index-url', spec['indexes'][backend], *constraints.read_text().splitlines()]
    run(uv, 'pip', 'install', '--python', env / 'bin/python', *packages)
    run(uv, 'pip', 'install', '--python', env / 'bin/python', '-c', constraints, '-r', runtime / 'requirements.txt')
    run(uv, 'pip', 'check', '--python', env / 'bin/python')
    (base / 'installed-packages.txt').write_text(run(uv, 'pip', 'freeze', '--python', env / 'bin/python').stdout)
    for name in ('input', 'output', 'temp', 'user', 'models', 'cache'):
        (base / name).mkdir(exist_ok=True, mode=0o700)
    from manage import atomic
    if not (ROOT / 'config/media.env').exists():
        atomic(ROOT / 'config/media.env', 'MEDIA_MODELS=' + unit_quote(base / 'models') + '\n')
    unit = media_unit(base, runtime, backend)
    path = Path('/etc/systemd/system') / MEDIA
    if path.exists():
        require(path.read_text() == unit, 'Existing media service differs from the configured unit')
    else:
        install_text(path, unit)
    interlock()
    write(ROOT / 'config/media-install.json', {'node': node, 'base': str(base), 'runtime': str(runtime), 'manifest': digest(REPO / 'config/profiles/media.yaml'), 'unit': digest(path)})
    print('Media staged, not enabled or started. Run verify-media, then download-media explicitly.')


def verify_media(node):
    install = read(ROOT / 'config/media-install.json')
    require(install['node'] == node and install['manifest'] == digest(REPO / 'config/profiles/media.yaml'), 'Media installation is stale')
    require(not active(LLM) and not active(MEDIA), 'Stop idle services before accelerator validation')
    gpu_free()
    backend = media_backend(node)
    device = 'cuda' if backend == 'rocm' else backend
    hip_check = 'assert torch.version.hip; ' if backend == 'rocm' else ''
    code = ('import torch; ' + hip_check + 'assert torch.' + device + '.is_available(); '
            'x=torch.ones((64,64),device="' + device + '"); '
            'assert (x@x).cpu()[0,0].item()==64; print(torch.' + device + '.get_device_name(0))')
    python = Path(install['base']) / 'venv/bin/python'
    import fcntl
    with (ROOT / '.accelerator.lock').open('a') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        name = run(python, '-c', code).stdout.strip()
    profile = profiles()[node]
    require(re.search(profile['hardware']['device_regex'], name, re.I), 'Unexpected accelerator: ' + name)
    print(name)
    run(python, Path(install['runtime']) / 'main.py', '--help')
    write(ROOT / 'config/media-verified.json', dict(install, backend=backend, checked=time.time()))
    print('Runtime smoke test passed. Checkpoint/workflow output quality remains experimental.')


def validate_catalog(node, catalog, quiesced, profile):
    """Explicit inference test, isolated from daily switching; no downloads."""
    import yaml
    from manage import Cluster, atomic, api, offload_counts
    require(profiles()[node].get('runtime') == 'llama-swap' and quiesced, 'Worker validation requires stopped clients and --quiesced')
    require(not active(LLM) and not active(MEDIA), 'Switch off first; validation will not interrupt services')
    gpu_free()
    c = Cluster(argparse.Namespace(node=node, backend=None, dry_run=False, model=None))
    path = ROOT / 'config/catalogs' / (catalog + '.yaml')
    require(path.is_file(), 'Provision catalog first')
    available = catalog_models(c) if catalog == 'abliterated' else c.desired
    c.desired = {alias: available[alias] for alias in c.c['modes'][profile]['models']}
    original = c.native.read_bytes()
    outputs = {}
    try:
        atomic(c.native, path.read_bytes())
        run('sudo', 'systemctl', 'start', LLM)
        for attempt in range(30):
            try:
                c.discover()
                break
            except (OSError, RuntimeError):
                if attempt == 29:
                    raise
                time.sleep(1)
        c.validate()  # Real chat-template and structured tool tests.
        for alias in c.desired:
            counts = offload_counts(c.model_log(alias).read_text())
            require(counts and counts[0] == counts[1], 'Full GPU offload not demonstrated for ' + alias)
            prompt = c.desired[alias].get('quality_prompt') or cluster_models()['abliterated']['quality_prompt']
            outputs[alias] = api(c.endpoint + '/v1/chat/completions', c.key('worker'), {
                'model': alias, 'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': 1024, 'temperature': 0.2}, timeout=600)
        write(path.with_suffix('.compatibility.json'), {'config_sha256': digest(path), 'compatibility_pass': True,
              'runtime': c.v, 'node': node, 'samples': outputs})
    finally:
        run('sudo', 'systemctl', 'stop', LLM)
        atomic(c.native, original)
    print('Compatibility passed; services left off. Review samples separately before enabling overlay.')


def prune_worker_models(c, bundles, preview=False):
    """Only reclaim project-owned assets outside this node's configured modes."""
    from manage import model_id, owned, remove_owned
    from seed import safe_tree

    if c.models.exists():
        require(c.models.resolve() == c.models, 'Unexpected managed model store symlink')
        keep = {model_id(spec) for spec in (*c.desired.values(), *catalog_models(c).values())}
        for folder in sorted(c.models.iterdir()):
            if folder.name not in keep and owned(folder):
                safe_tree(folder)
                print(f'{"Would remove" if preview else "Removing"} retired model {folder}', flush=True)
                if not preview:
                    remove_owned(folder)

    install = c.cfg / 'media-install.json'
    if not install.is_file():
        return
    info = read(install)
    require(info['node'] == c.c['node'], 'Media receipt belongs to another worker')
    base = private_path(info['base'])
    receipt = base / 'verified-files.json'
    if not receipt.is_file():
        return
    require(not receipt.is_symlink(), 'Unexpected media receipt symlink')
    verified = read(receipt)
    keep = {item['destination'] for item in manifest()['models'] if set(item['bundles']).intersection(bundles)}
    for name in sorted(verified.keys() - keep):
        target = base / 'models' / name
        require(target.is_absolute() and target.resolve() == target and target.is_relative_to(base / 'models')
                and not Path(name).is_absolute() and '..' not in Path(name).parts,
                'Unsafe path in managed media receipt')
        if target.exists() and (not target.is_file() or file_stamp(target) != verified[name][1]):
            print(f'Keeping modified media file {target}')
            continue
        print(f'{"Would remove" if preview else "Removing"} retired media model {target}', flush=True)
        if preview:
            continue
        views = base / 'bundles'
        require(views.resolve() == views, 'Unexpected media bundles symlink')
        for view in views.iterdir() if views.is_dir() else ():
            link = view / name
            if (view.is_dir() and not view.is_symlink() and (view / '.verified.json').is_file()
                    and link.parent.resolve() == link.parent and link.is_symlink() and link.resolve() == target):
                link.unlink()
        target.unlink(missing_ok=True)
        del verified[name]
        write(receipt, verified)


def select_language_models(c, prepared, aliases):
    require(aliases and set(aliases) <= prepared['models'].keys(), 'Provision missing models in selected catalog')
    prepared['models'] = {alias: prepared['models'][alias] for alias in aliases}
    if 'routing' in prepared:
        from manage import model_groups
        groups = [[a for a in group if a in aliases] for group in c.c.get('resident_groups', [])]
        prepared['routing']['router']['settings']['groups'] = model_groups(aliases, [g for g in groups if len(g) > 1])


def setup_native(c):
    """Render the recorded language mode from the newly staged catalog."""
    import yaml
    path = c.cfg / 'mode-state.json'
    state = read(path) if path.is_file() else {}
    selected = c.c['modes'].get(state.get('mode'), {})
    if selected.get('runtime') != 'llm':
        selected = {}
    catalog = selected.get('catalog', state.get('catalog', 'standard'))
    if catalog not in {s.get('catalog') for s in c.c['modes'].values()}:
        catalog = 'standard'
    require(catalog in ('standard', 'abliterated'), 'Unknown installed catalog')
    prepared = yaml.safe_load((c.cfg / 'catalogs' / (catalog + '.yaml')).read_bytes())
    if selected:
        select_language_models(c, prepared, selected['models'])
    return yaml.safe_dump(prepared, sort_keys=False).encode()


def setup_worker(c):
    """Prepare configured modes under the caller's management lock."""
    node = c.c['node']
    selections = c.c['modes']
    catalogs = dict.fromkeys(s['catalog'] for s in selections.values() if s['runtime'] == 'llm')
    bundles = dict.fromkeys(b for s in selections.values() if s['runtime'] == 'comfyui' for b in s['bundles'])
    print(f"{node}: prepare catalogs {list(catalogs)} and media bundles {list(bundles)}", flush=True)
    if c.a.dry_run:
        prune_worker_models(c, bundles, preview=True)
        return
    fresh = not (c.cfg / 'seed-complete.json').is_file()
    if not (c.cfg / 'worker.key').exists():
        # The gateway owns the shared key, even before the router is installed.
        from manage import atomic
        name = gateway(profiles())
        ssh, prefix = ssh_command(name)
        init = shlex.join(['bash', 'common/setup.sh', name, '--init-keys'])
        result = subprocess.run([*ssh, prefix + init + ' >&2 && cat ~/inference/config/worker.key'],
                                stdout=subprocess.PIPE, check=True, text=True)
        key = result.stdout.strip()
        require(re.fullmatch(r'sk-[A-Za-z0-9_-]{32,}', key), 'Invalid gateway worker key')
        c.prepare()
        atomic(c.cfg / 'worker.key', key + '\n')
    if fresh:
        prepare_gpu_probe()
        c.reconcile()
    require(c.native.is_file() and c.service_path().is_file(), 'Managed baseline installation is incomplete')
    c.service_owned()
    cache = c.cfg / 'setup-state.json'
    checkout = checkout_stamp(REPO)
    saved = read(cache) if cache.is_file() else {}
    before = components(c, catalogs, bundles)
    previous_state = saved.get('components', {}) if saved.get('setup_code') == checkout['setup_code'] else {}
    changed = {key for key, value in before.items() if not value or previous_state.get(key) != value}
    if not c.active.is_file():
        raise RuntimeError('Missing active.json for installed worker; inspect the baseline installation')
    pending_reviews = {}
    if bundles and c.c.get('media_review_required'):
        signature = digest(REPO / 'config/profiles/media.yaml')
        for selection in selections.values():
            for bundle in selection.get('bundles', []):
                try:
                    check_media_review(node, signature, bundle)
                except ReviewRequired:
                    pending_reviews[bundle] = selection
        if pending_reviews:
            require(sys.stdin.isatty(), 'Run node setup in an interactive terminal to review the first renders')
    recorded_path = c.cfg / 'mode-state.json'
    recorded = read(recorded_path) if recorded_path.is_file() else {}
    media_selection = selections.get(recorded.get('mode'), {})
    env_path = c.cfg / 'media.env'
    old_env = env_path.read_bytes() if env_path.is_file() else None
    new_env = None
    if media_selection.get('runtime') == 'comfyui':
        bundle, = media_selection['bundles']
        view = private_path(c.c['media_storage']) / 'bundles' / bundle
        new_env = ('MEDIA_MODELS=' + unit_quote(view) + '\n').encode()
        if old_env != new_env:
            changed.add('bundle/' + bundle)
    elif recorded.get('bundle') and recorded['bundle'] not in bundles and active(MEDIA):
        raise RuntimeError('Active media mode was removed; switch to a configured mode and rerun setup')
    if not changed and c.native.read_bytes() != setup_native(c):
        changed.update(catalogs)
    if not pending_reviews and not changed and (not bundles or (c.cfg / 'media.env').is_file()):
        llm, media = active(LLM), active(MEDIA)
        require(not (llm and media), 'Conflicting accelerator services')
        print(f'{node}: staged files current; checking active service', flush=True)
        if media:
            media_ready(node)
        elif llm:
            c.liveness(quick_worker=True)
        elif (c.cfg / 'mode-state.json').is_file() and read(c.cfg / 'mode-state.json').get('mode') == 'off':
            print(f'{node}: staged files verified; worker is switched off')
        else:
            changed.update(before)
        if not changed:
            prune_worker_models(c, bundles)
            if saved.get('commit') != checkout['commit']:
                write(cache, dict(checkout, components=before))
            print(f"{node}: setup current at {checkout['commit']}; verified installed files")
            return
    if not saved:
        print(f'{node}: first setup verification for this installation', flush=True)
    elif changed:
        print(f"{node}: verifying changed components: {', '.join(sorted(changed))}", flush=True)
    if not fresh:
        prepare_gpu_probe()
    install = c.cfg / 'media-install.json'
    refresh = bundles and (not install.is_file() or read(install).get('manifest') != digest(REPO / 'config/profiles/media.yaml'))
    if bundles and install.is_file():
        base = private_path(c.c['media_storage'])
        refresh = refresh or not all(path.is_file() for path in (base / 'venv/bin/python',
                        Path(read(install)['runtime']) / 'main.py', c.cfg / 'media.env', base / 'installed-packages.txt'))
    uv = media_uv(c) if refresh else None
    llm, media = active(LLM), active(MEDIA)
    require(not (llm and media), 'Conflicting accelerator services')
    idle(llm, media, c.endpoint, c.key('worker'))
    previous = LLM if llm else MEDIA if media else None
    old_native = c.native.read_bytes()
    if previous:
        run('sudo', 'systemctl', 'stop', previous)
    try:
        gpu_free()
        # A pin change selects a new versioned binary directory on existing workers.
        if catalogs and not c.runtime.exists():
            c.install_worker()
        for catalog in catalogs:
            if catalog in changed:
                provision_catalog(node, catalog)
        if new_env is not None and old_env != new_env:
            from manage import atomic
            atomic(env_path, new_env)
        if bundles and (refresh or 'media-runtime' in changed or any('bundle/' + b in changed for b in bundles)):
            if install.is_file():
                repair_media_unit(install, Path('/etc/systemd/system') / MEDIA, node,
                                  private_path(c.c['media_storage']))
            if uv is not None:
                provision_media(node, c.c['media_storage'], uv)
            if refresh or 'media-runtime' in changed:
                verify_media(node)
            for bundle in bundles:
                if 'bundle/' + bundle in changed or refresh:
                    download_media(bundle)
            if not pending_reviews:
                run('sudo', 'systemctl', 'start', MEDIA)
                try:
                    media_ready(node)
                finally:
                    run('sudo', 'systemctl', 'stop', MEDIA)
        if pending_reviews:
            from manage import atomic
            env = c.cfg / 'media.env'
            original = env.read_bytes()
            try:
                for bundle, selection in pending_reviews.items():
                    view = private_path(c.c['media_storage']) / 'bundles' / bundle
                    require(read(view / '.verified.json') == bundle_hash(bundle), 'Unverified bundle: ' + bundle)
                    atomic(env, 'MEDIA_MODELS=' + unit_quote(view) + '\n')
                    run('sudo', 'systemctl', 'start', MEDIA)
                    try:
                        media_ready(node)
                        review_media_outputs(node, signature, selection)
                    finally:
                        run('sudo', 'systemctl', 'stop', MEDIA)
            finally:
                atomic(env, original)
        from manage import atomic
        atomic(c.native, setup_native(c))
        # Exercise the installed language service once, then release the probe's model.
        run('sudo', 'systemctl', 'start', LLM)
        try:
            c.wait_ready()
            c.liveness(quick_worker=True)
        finally:
            run('sudo', 'systemctl', 'stop', LLM)
    except BaseException:
        from manage import atomic
        atomic(c.native, old_native)
        if new_env is not None and old_env != new_env:
            if old_env is None:
                env_path.unlink(missing_ok=True)
            else:
                atomic(env_path, old_env)
        raise
    finally:
        if previous:
            require(not active(LLM) and not active(MEDIA), 'Unexpected accelerator owner after setup')
            gpu_free()
            run('sudo', 'systemctl', 'start', previous)
            if llm:
                c.wait_ready()
    if not previous and not (c.cfg / 'mode-state.json').exists():
        # A baseline worker interrupted before its first switch can be enabled but stopped.
        if run('systemctl', 'is-enabled', '--quiet', LLM, check=False).returncode == 0:
            gpu_free()
            run('sudo', 'systemctl', 'start', LLM)
            c.wait_ready()
    after = components(c, catalogs, bundles)
    require(all(after.values()), 'Setup finished with missing staged files')
    if new_env is not None and recorded.get('bundle') != media_selection['bundles'][0]:
        write(recorded_path, dict(recorded, bundle=media_selection['bundles'][0]))
    prune_worker_models(c, bundles)
    write(cache, dict(checkout, components=after))
    print(f"{node}: prepared {', '.join(selections)}")


def media_ready(node):
    backend = media_backend(node)
    for attempt in range(60):
        require(active(MEDIA), 'Media service exited during startup')
        try:
            stats = http('http://127.0.0.1:8188/system_stats')
        except (OSError, ValueError):
            if attempt == 59:
                raise RuntimeError('ComfyUI readiness timed out')
            time.sleep(1)
            continue
        device = 'cuda' if backend == 'rocm' else backend
        require(any(d.get('type') == device for d in stats.get('devices', [])),
                'ComfyUI did not select the configured accelerator')
        return


class ReviewRequired(RuntimeError):
    """The worker has not approved the selected media bundle."""


REVIEW_REQUIRED_EXIT = 78


def check_media_review(node, signature, bundle):
    path = ROOT / 'config/media-reviewed.json'
    if not path.exists() and (ROOT / 'config/media-xpu-reviewed.json').exists():
        path = ROOT / 'config/media-xpu-reviewed.json'
    if not path.is_file():
        raise ReviewRequired(f'{node}: {bundle} requires workflow review; run ./setup-{node}.sh')
    review = read(path)
    if not (review.get('manifest') == signature and review.get('node') == node
            and review.get('bundles', {}).get(bundle) == bundle_hash(bundle)
            and review.get('checkpoint_pass') is True and review.get('workflow_pass') is True
            and review.get('quality_pass') is True and review.get('evidence')):
        raise ReviewRequired(f'{node}: workflow review for {bundle} is stale; run ./setup-{node}.sh')


def provision_router(node):
    from manage import Cluster, atomic
    c = Cluster(argparse.Namespace(node=node, backend=None, dry_run=False))
    require(not c.service_active(), 'Stop the idle gateway and its clients before provisioning router routes')
    require(c.service_path().is_file() and c.active.is_file(), 'Provision original gateway first')
    enabled()  # Preserve all installed Mac model tags from legacy seed pruning.
    require(json.loads(c.active.read_text()).get('provider') == c.provider,
            'Run Mac setup to activate the configured gateway provider first')
    from gateway import render
    atomic(c.native, json.dumps(render(c), sort_keys=True))
    print('Gateway routes staged. Use router-start when ready; no models downloaded or removed.')


def download_media(bundle):
    from manage import download
    install = read(ROOT / 'config/media-verified.json')
    require(install['manifest'] == digest(REPO / 'config/profiles/media.yaml'), 'Revalidate changed runtime first')
    base = private_path(install['base'])
    cache = base / 'verified-files.json'
    verified = read(cache) if cache.is_file() else {}
    for item in manifest()['models']:
        if bundle not in item['bundles']:
            continue
        target = base / 'models' / item['destination']
        require(target.resolve().is_relative_to(base / 'models'), 'Unsafe model destination')
        require(not target.is_symlink(), 'Unsafe model destination')
        key = item['destination']
        if (not target.is_file() or verified.get(key) != [item['sha256'], file_stamp(target)]
                or target.stat().st_size != item['size']):
            download('https://huggingface.co/' + item['repo'] + '/resolve/' + item['revision'] + '/' + item['file'],
                     target, item['sha256'], item['size'], reserve=15 * 1024**3)
            verified[key] = [item['sha256'], file_stamp(target)]
            write(cache, verified)
        view = base / 'bundles' / bundle / item['destination']
        view.parent.mkdir(parents=True, exist_ok=True)
        if not view.exists():
            view.symlink_to(target)
        require(view.resolve() == target.resolve(), 'Unexpected bundle link')
    write(base / 'bundles' / bundle / '.verified.json', bundle_hash(bundle))
    print('Pinned media files verified. No workflow queued.')


def bundle_hash(bundle):
    assets = {m['destination']: m['sha256'] for m in manifest()['models'] if bundle in m['bundles']}
    require(assets, 'Empty media bundle: ' + bundle)
    return hashlib.sha256(json.dumps(assets, sort_keys=True).encode()).hexdigest()


def review_media_outputs(node, signature, selection):
    from video_suite import render_trials
    bundle = selection['bundles'][0]
    trials = list(render_trials(selection, calibrating=False, review=True))
    require(trials, 'No review outputs were generated')
    print(f'Open each path below in your ComfyUI tunnel to {node}. Check motion and image quality.', flush=True)
    for trial in trials:
        print(trial['family'], trial['preview'], flush=True)
    require(input('Do all previews pass your visual review? Type yes to approve: ').strip() == 'yes',
            'Review declined; setup is incomplete.')
    path = ROOT / 'config/media-reviewed.json'
    previous = path if path.is_file() else ROOT / 'config/media-xpu-reviewed.json'
    old = read(previous) if previous.is_file() else {}
    bundles = {}
    evidence = {}
    if old.get('node') == node and old.get('manifest') == signature and old.get('evidence') and all(
            old.get(key) is True for key in ('checkpoint_pass', 'workflow_pass', 'quality_pass')):
        bundles.update(old.get('bundles', {}))
        evidence.update({key: old['evidence'] for key in bundles} if not isinstance(old['evidence'], dict)
                        else old['evidence'])
    bundles[bundle] = bundle_hash(bundle)
    evidence[bundle] = trials
    write(path, dict(node=node, manifest=signature, bundles=bundles, evidence=evidence,
                     checkpoint_pass=True, workflow_pass=True, quality_pass=True))


def switch(node, mode, catalog, quiesced, profile=None):
    from manage import Cluster, atomic
    require(quiesced, 'Stop all submitting clients/tunnels first, then pass --quiesced; no force/busy override exists')
    staged = (ROOT / 'config/modes-enabled.json').is_file()
    standard = mode == 'general' and catalog == 'standard'
    if not staged and not standard:
        raise RuntimeError(f'{node}: run ./setup-{node}.sh on this worker to prepare its configured modes')
    c = Cluster(argparse.Namespace(node=node, backend=None, dry_run=False))
    require(c.uses_llama_swap, 'Mac remains the LLM router; switch individual workers with --remote')
    llm, media = active(LLM), active(MEDIA)
    require(not (llm and media), 'Conflicting services active; inspect manually')
    if media:
        unit = Path('/etc/systemd/system') / MEDIA
        install = read(ROOT / 'config/media-install.json')
        require(install.get('node') == node and install.get('unit') == digest(unit),
                'Media unit ownership changed; inspect manually before stopping it')
    # Validate target before disturbing current service.
    config = ROOT / 'config/catalogs' / (catalog + '.yaml')
    selected = c.c['modes'][profile] if profile else None
    if mode == 'general':
        import yaml
        adopt = standard and not config.is_file()
        if adopt:
            c.service_owned()
            require(c.service_path().is_file() and c.native.is_file() and c.active.is_file(),
                    'Install the managed General Purpose worker first')
            native = c.native.read_bytes()
            prepared = yaml.safe_load(native)
            require(set(prepared['models']) == set(c.desired),
                    'Installed model aliases differ from the base YAML; provision-catalog standard first')
        else:
            require(config.is_file(), f'On {node}, run: bash common/setup.sh --modes provision-catalog --node {node} --catalog {catalog}')
            prepared = yaml.safe_load(config.read_bytes())
        if selected:
            select_language_models(c, prepared, selected['models'])
    if mode == 'video':
        proof = read(ROOT / 'config/media-verified.json')
        require(proof['node'] == node and proof['manifest'] == digest(REPO / 'config/profiles/media.yaml') and proof['unit'] == digest(Path('/etc/systemd/system') / MEDIA), 'Media validation missing/stale')
        if selected:
            weights = {item['destination']: item for item in manifest()['models']
                       if set(item['bundles']).intersection(selected['bundles'])}
            require(set(selected['models']) == weights.keys(), 'Mode models differ from selected media bundle')
            require(len(selected['bundles']) == 1, 'Select one media bundle per mode')
            view = Path(proof['base']) / 'bundles' / selected['bundles'][0]
            require(read(view / '.verified.json') == bundle_hash(selected['bundles'][0]),
                    'Selected media bundle changed; rerun node setup')
            for name, item in weights.items():
                require((view / name).stat().st_size == item['size'], 'Provision media bundle first')
        if c.c.get('media_review_required'):
            require(selected, 'Select a configured video profile')
            check_media_review(node, proof['manifest'], selected['bundles'][0])
    if mode == 'general' and llm and prepared == yaml.safe_load(c.native.read_bytes()):
        found = http(c.endpoint + '/v1/models', c.key('worker'))
        if set(prepared['models']) == {x['id'] for x in found['data']}:
            write(ROOT / 'config/mode-state.json', {'mode': profile or mode, 'catalog': catalog, 'node': node})
            print(f'{node}: requested standard catalog already serving')
            return
    idle(llm, media, c.endpoint, c.key('worker'))
    if standard and not staged:
        enabled()
    if standard and adopt:
        # Preserve the complete installed base before applying a narrower selection.
        config.parent.mkdir(parents=True, exist_ok=True)
        atomic(config, native)
    if llm:
        c.stop()
    if media:
        run('sudo', 'systemctl', 'stop', MEDIA)
    require(not active(LLM) and not active(MEDIA), 'Service did not stop; refusing to start target')
    # No automatic rollback: it could restart an accelerator owner after failure.
    write(ROOT / 'config/mode-state.json', {'mode': 'off', 'catalog': catalog, 'node': node})
    if mode != 'off':
        gpu_free()
        target = LLM if mode == 'general' else MEDIA
        try:
            if mode == 'general':
                atomic(c.native, yaml.safe_dump(prepared, sort_keys=False))
            elif selected:
                atomic(ROOT / 'config/media.env', 'MEDIA_MODELS=' + unit_quote(view) + '\n')
            run('sudo', 'systemctl', 'start', target)  # Never setup --start (that seeds!).
            if mode == 'video':
                media_ready(node)
            else:
                c.wait_ready()
                found = http(c.endpoint + '/v1/models', c.key('worker'))
                require(set(prepared['models']) == {x['id'] for x in found['data']},
                        'Prepared catalog differs from advertised models')
        except BaseException:
            run('sudo', 'systemctl', 'stop', target)
            raise
    state = {'node': node, 'mode': profile or mode}
    if mode == 'video' and selected:
        state['bundle'] = selected['bundles'][0]
    else:
        state['catalog'] = catalog
    write(ROOT / 'config/mode-state.json', state)
    print(json.dumps(state))


def ssh_command(node):
    local = read(REPO / 'config/cluster.local.json')
    target = local['targets'][node]
    require(re.fullmatch(r'(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*', target), 'Invalid SSH target')
    repo = local['repo']
    require(repo.startswith(('/', '~/')) and not re.search(r'[\x00-\x1f]', repo), 'Invalid remote repo path')
    quoted = '"$HOME"/' + shlex.quote(repo[2:]) if repo.startswith('~/') else shlex.quote(repo)
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=8', target], 'cd ' + quoted + ' && '


def remote_command(args):
    if getattr(args, 'local_gateway', False):
        ssh, prefix = [], 'cd ' + shlex.quote(str(REPO)) + ' && '
    else:
        ssh, prefix = ssh_command(args.node)
    command = ['bash', 'common/setup.sh', '--modes', args.action, '--node', args.node, '--catalog', args.catalog]
    if getattr(args, 'suite', None):
        command += ['--suite', args.suite]
    if getattr(args, 'profile', None):
        command += ['--profile', args.profile]
    if getattr(args, 'roles', False):
        command.append('--roles')
    if args.quiesced:
        command.append('--quiesced')
    if args.dry_run:
        command.append('--dry-run')
    if args.storage:
        command += ['--storage', args.storage]
    if args.bundle:
        command += ['--bundle', args.bundle]
    return ssh, prefix + shlex.join(command)


def remote(args):
    ssh, cmd = remote_command(args)
    if args.dry_run:
        print('SSH (not executed): ' + ssh[-1] + ' ' + cmd)
        return
    if sys.stdin.isatty() and args.action not in ('status', 'inventory'):
        ssh.insert(1, '-t')
    result = subprocess.run([*ssh, cmd])
    if result.returncode == REVIEW_REQUIRED_EXIT:
        raise ReviewRequired('media activation pending workflow review')
    if result.returncode == 255:
        raise RuntimeError(f'SSH to {ssh[-1]} failed; check targets.{args.node} in config/cluster.local.json on this controller')
    require(result.returncode == 0, 'Remote action failed; see the error above')


def gateway_status(node):
    from manage import Cluster
    c = Cluster(argparse.Namespace(node=node, backend=None, dry_run=False))
    state = read(c.active) if c.active.is_file() else {}
    print(json.dumps({'provider': state.get('provider', 'litellm') if state else None, 'router_active': c.service_active(), 'routes': sorted(c.c['routes'])}))


def enabled_members(nodes, dry_run=False):
    import yaml
    name = gateway(nodes)
    if not dry_run and sys.platform != 'darwin':
        ssh, prefix = ssh_command(name)
        result = subprocess.run([*ssh, prefix + 'cat ' + shlex.quote('config/' + name + '.yaml')],
                                check=True, stdout=subprocess.PIPE)
        config = yaml.safe_load(result.stdout)
        require(config['node'] == name and config['role'] == 'gateway', 'Unexpected gateway inventory')
        nodes[name] = config
    return dict(members(nodes))


def cluster(args, nodes):
    name = gateway(nodes)
    active_nodes = enabled_members(nodes, args.dry_run)
    if args.node:
        require(args.node in active_nodes, args.node + ' is outside the enabled inventory')
        active_nodes = {args.node: active_nodes[args.node]}
    if not active_nodes:
        print('No enabled nodes.')
    failures = []
    suite = getattr(args, 'suite', None)
    media_suite = suite and cluster_models()['modes'][args.profile]['runtime'] == 'comfyui'
    if suite and args.node != name:
        eligible = [n for n, role in active_nodes.items() if role != 'gateway'
                    and (not media_suite or nodes[n].get('runtime') == 'llama-swap')]
        require(eligible, f'No enabled worker can exercise {args.profile}')
    parallel = getattr(args, 'parallel', False)
    jobs = []
    outcomes = {}
    if parallel:
        from parallel_modes import display, run_group
    for node, role in active_nodes.items():
        if media_suite and nodes[node].get('runtime') in ('ollama', 'geniex'):
            if args.node:
                raise RuntimeError(f'{node} has no media runtime for {args.profile}')
            if parallel:
                outcomes[node] = ('SKIPPED', 'no media runtime')
            else:
                print(f'{node}: skip (no media runtime)')
            continue
        if args.profile and role == 'gateway' and not suite:
            if parallel:
                outcomes[node] = ('ROUTER', 'gateway')
            else:
                print(node + ': gateway router')
            continue
        action = 'general' if args.profile else 'status'
        if args.dry_run:
            if nodes[node].get('runtime') == 'llama-swap' and args.profile:
                selection = nodes[node]['modes'][args.profile]
                detail = f"{args.profile} | {selection['runtime']} | {', '.join(selection['models'])}"
            else:
                detail = f"{args.profile or action} | {role}"
            if parallel:
                outcomes[node] = ('PREVIEW', detail)
            else:
                print(f"{node}: {detail}")
            continue
        remote_args = argparse.Namespace(**{**vars(args), 'node': node, 'action': action,
                                            'quiesced': bool(args.profile)})
        if parallel:
            remote_args.local_gateway = role == 'gateway' and sys.platform == 'darwin'
            jobs.append(remote_args)
            continue
        print(f'{node}: {args.profile or action}', flush=True)
        try:
            if role == 'gateway' and sys.platform == 'darwin' and suite:
                subprocess.run(['bash', str(REPO / 'common/setup.sh'), '--modes', 'status', '--node', node,
                                '--profile', args.profile, '--suite', suite], check=True)
                continue
            if role == 'gateway' and sys.platform == 'darwin':
                gateway_status(node)
                continue
            remote(remote_args)
        except ReviewRequired as error:
            failures.append(f'{node}: {error}')
            print(f'{node}: skipped ({error})', flush=True)
        except (RuntimeError, OSError, KeyError, subprocess.CalledProcessError) as error:
            if args.profile and not suite:
                raise RuntimeError(f'{node}: {error}') from error
            failures.append(f'{node}: {error}')
    if jobs:
        # Gateway suites exercise worker routes after worker suites finish.
        outcomes.update(run_group([job for job in jobs if not suite or job.node != name]))
        outcomes.update(run_group([job for job in jobs if suite and job.node == name]))
    if outcomes:
        print('\nNode results', flush=True)
        for node in active_nodes:
            if node not in outcomes:
                continue
            status, detail = outcomes[node]
            if status == 'OK' and args.profile and not suite and nodes[node].get('runtime') == 'llama-swap':
                status, detail = 'SWITCHED', args.profile
            if status in ('FAILED', 'REVIEW'):
                failures.append(f'{node}: {detail}')
            display(node, status, detail)
    require(not failures, '\n'.join(failures))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['cluster', 'inventory', 'status', 'general', 'video', 'off', 'provision-catalog', 'validate-catalog', 'provision-router', 'router-start', 'provision-media', 'verify-media', 'download-media'])
    nodes = profiles()
    p.add_argument('--node', choices=nodes)
    p.add_argument('--suite', choices=['smoketest', 'calibrate'])
    p.add_argument('--parallel', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--roles', action='store_true', help='Include roles in inventory output')
    p.add_argument('--catalog', choices=['standard', 'abliterated'], default='standard')
    p.add_argument('--profile', choices=cluster_models()['modes'])
    p.add_argument('--remote', action='store_true', help='Use existing cluster.local.json SSH mappings; works on Mac or Windows')
    p.add_argument('--quiesced', action='store_true', help='Affirm all clients and tunnels have stopped submitting requests')
    p.add_argument('--storage', help='Dedicated private, non-synced directory outside repository')
    p.add_argument('--bundle', choices=sorted({bundle for item in manifest()['models'] for bundle in item['bundles']}))
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args()
    if (a.suite or a.action == 'validate-catalog') and not a.profile:
        p.error('Choose a mode for the requested suite')
    if a.action == 'cluster':
        return cluster(a, nodes)
    if a.action == 'inventory':
        a.node = a.node or gateway(nodes)
        require(a.node == gateway(nodes), 'Inventory belongs to the gateway')
        if a.remote:
            remote(a)
        else:
            for name, role in members(nodes):
                print(name + '\t' + role if a.roles else name)
        return
    if not a.node:
        p.error('--node is required for this action')
    role = nodes[a.node]['role']
    if a.suite:
        if a.dry_run:
            print(a.node, a.suite, a.profile)
            return
        if a.remote:
            return remote(a)
        from suites import locked_suite
        return locked_suite(a)
    if nodes[a.node].get('runtime') in ('ollama', 'geniex'):
        require(a.action == 'status' or a.profile, 'Choose a cluster mode or status for the edge runtime')
        profile = nodes[a.node]
        models = [m['id'] for m in profile['edge_models'].values() if m.get('enabled', True)]
        if a.remote and not a.dry_run:
            remote(a)
            return
        print(f"{a.node}: {a.profile or 'status'} | {profile['runtime']} | {', '.join(models)}")
        if not a.dry_run:
            subprocess.run(['bash', str(REPO / 'common/setup.sh'), a.node, '--health'], check=True)
        return
    if a.profile:
        selection = nodes[a.node]['modes'][a.profile]
        if a.action == 'validate-catalog':
            require(selection['runtime'] == 'llm', 'Catalog validation requires a language mode')
        else:
            a.action = {'llm': 'general', 'comfyui': 'video'}[selection['runtime']]
        a.catalog = selection.get('catalog', 'standard')
        print(a.node, a.profile, selection['runtime'], ', '.join(selection['models']), flush=True)
    if a.remote:
        remote(a)
        return
    if a.dry_run:
        print(json.dumps({'node': a.node, 'action': a.action, 'catalog': a.catalog, 'effects': 'none', 'switch_downloads': False, 'switch_deletions': False}))
        return
    if role == 'gateway':
        require(sys.platform == 'darwin' and a.action in ('status', 'provision-router', 'router-start'), 'Mac supports status/provision-router/router-start only; switch workers with --remote')
    else:
        require(sys.platform.startswith('linux'), 'Local actions require the Linux worker; use --remote from Mac/Windows')
    if a.action == 'status':
        if role == 'gateway':
            gateway_status(a.node)
            return
        state = ROOT / 'config/mode-state.json'
        print(json.dumps({'recorded': read(state) if state.exists() else None, 'llm_active': active(LLM), 'media_active': active(MEDIA)}))
        return
    import fcntl
    ROOT.mkdir(exist_ok=True)
    with (ROOT / '.manage.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if a.action == 'provision-router':
            require(role == 'gateway', 'Router is on Mac only')
            provision_router(a.node)
        elif a.action == 'router-start':
            require(role == 'gateway', 'Router is on Mac only')
            from manage import Cluster
            Cluster(argparse.Namespace(node=a.node, backend=None, dry_run=False)).start()
        elif a.action == 'provision-catalog':
            provision_catalog(a.node, a.catalog)
        elif a.action == 'validate-catalog':
            validate_catalog(a.node, a.catalog, a.quiesced, a.profile)
        elif a.action == 'provision-media':
            from manage import Cluster
            c = Cluster(argparse.Namespace(node=a.node, backend=None, dry_run=False))
            provision_media(a.node, a.storage, media_uv(c))
        elif a.action == 'verify-media':
            verify_media(a.node)
        elif a.action == 'download-media':
            require(a.bundle, 'Choose --bundle for download-media')
            download_media(a.bundle)
        else:
            switch(a.node, a.action, a.catalog, a.quiesced, a.profile)


if __name__ == '__main__':
    try:
        main()
    except ReviewRequired as error:
        print('ERROR: ' + str(error), file=sys.stderr)
        sys.exit(REVIEW_REQUIRED_EXIT)
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print('ERROR: ' + str(error), file=sys.stderr)
        sys.exit(1)
