"""Fingerprints of successfully staged worker components. No weight reads on a cache hit."""
import hashlib
import json
import subprocess
from pathlib import Path


def file_stamp(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def fingerprint(settings, paths):
    try:
        stamps = [(str(p), file_stamp(p), str(p.resolve())) for p in paths]
    except FileNotFoundError:
        return None
    return hashlib.sha256(json.dumps([settings, stamps], sort_keys=True).encode()).hexdigest()


def components(c, catalogs, bundles):
    from manage import MARK, model_id
    from modes import LLM, MEDIA, REPO, bundle_hash, catalog_models, digest, manifest
    units = Path('/etc/systemd/system')
    state = {}
    for catalog in catalogs:
        specs = c.desired if catalog == 'standard' else catalog_models(c)
        paths = [c.cfg / 'catalogs' / (catalog + '.yaml'), c.service_path(),
                 units / (LLM + '.d') / '50-mode-ownership.conf', c.cfg / 'modes-enabled.json']
        for spec in specs.values():
            folder = c.models / model_id(spec)
            source = spec['source']
            paths.extend([folder / MARK, folder / 'weights.json'])
            paths.extend(folder / f for f in source['files'] + source.get('projector', {}).get('files', []))
        settings = [specs, [mode for mode in c.c['modes'].values() if mode.get('catalog') == catalog], c.backend, c.c.get('resident_groups'), c.c.get('disable_swap_monitor'),
                    c.v, c.endpoint, digest(c.cfg / 'worker.key')]
        for root, binary in ((c.runtime, 'llama-server'), (c.swap, 'llama-swap')):
            paths.extend([root / MARK, *sorted(root.rglob(binary))])
        state[catalog] = fingerprint(settings, paths)
    if bundles:
        base = Path(c.c['media_storage']).expanduser().resolve()
        spec = manifest()
        paths = [units / MEDIA, c.cfg / 'media-install.json', c.cfg / 'media-verified.json',
                 base / 'venv/bin/python', base / 'installed-packages.txt',
                 base / ('comfy-' + spec['comfyui']['revision']) / 'main.py']
        state['media-runtime'] = fingerprint([digest(REPO / 'config/profiles/media.yaml'), c.c['media_backend']], paths)
        for bundle in bundles:
            view = base / 'bundles' / bundle
            paths = [view / '.verified.json']
            for asset in spec['models']:
                if bundle in asset['bundles']:
                    paths.extend([base / 'models' / asset['destination'], view / asset['destination']])
            state['bundle/' + bundle] = fingerprint(bundle_hash(bundle), paths)
    return state


def checkout_stamp(root):
    result = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True)
    # The catalog and settings are fingerprinted after resolving YAML. Include local
    # edits to setup code too, even when the checkout still has the recorded HEAD.
    source = hashlib.sha256()
    for name in ('VERSION', 'common/manage.py', 'common/modes.py', 'common/setup_state.py',
                 'common/setup.sh', 'common/inventory.py', 'common/release.py', 'common/edge.py', 'common/seed.py'):
        source.update((root / name).read_bytes())
    return dict(commit=result.stdout.strip() if result.returncode == 0 else None,
                setup_code=source.hexdigest())


def native_receipt(c, paths):
    from manage import REPO
    stamp = checkout_stamp(REPO)
    if c.role == 'gateway':
        paths = [*paths, REPO / 'common/gateway.py', REPO / 'common/gateway_http.py']
    stamp['files'] = fingerprint([c.c, c.v], paths)
    return stamp
