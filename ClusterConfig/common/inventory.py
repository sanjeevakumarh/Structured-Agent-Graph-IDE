"""Discover node identities and the gateway from YAML; the configured runtime drives dispatch."""
from pathlib import Path
import re

import yaml

CONFIG = Path(__file__).resolve().parents[1] / 'config'


def runtime_name(profile):
    if profile.get('role') == 'gateway':
        provider = profile.get('gateway_provider', 'bifrost')
        if provider not in ('bifrost', 'litellm'):
            raise ValueError('gateway_provider must be bifrost or litellm')
        return provider
    # Older llama-swap profiles selected the runtime through role: worker.
    return profile.get('runtime', 'llama-swap' if profile.get('role') == 'worker' else None)


def cluster_models(directory=CONFIG):
    return yaml.safe_load((directory / 'cluster-models.yaml').read_text(encoding='utf-8'))


def model_settings(profile, catalog):
    node = profile['node']
    runtime = runtime_name(profile)
    if runtime != 'llama-swap':
        section = 'local_models' if profile.get('role') == 'gateway' else 'edge_models'
        profile[section] = {k: v for k, v in catalog[section].items() if k.startswith(node + '/')}
        if profile.get('role') == 'gateway':
            profile['catalog_overlays'] = catalog.get('catalog_overlays', [])
        return
    profile['models'] = {}
    profile['modes'] = {}
    for name, mode in catalog['modes'].items():
        selection = mode['nodes'].get(node)
        if mode['runtime'] == 'comfyui':
            assets = [m['destination'] for m in catalog['media_models'] if selection in m['bundles']]
            if not assets or not isinstance(selection, str):
                raise ValueError(f'{name}/{node}: expected a defined video bundle, got {selection!r}')
            resolved = dict(runtime='comfyui', bundles=[selection], models=assets)
        else:
            if isinstance(selection, str):
                selection = [selection]
            if mode['runtime'] != 'llm' or not isinstance(selection, list) or not selection:
                raise ValueError(f'{name}/{node}: expected a language model list')
            aliases = [node + '/' + key for key in selection]
            standard = mode['catalog'] == 'standard'
            library = catalog['models'] if standard else catalog[mode['catalog']]['models']
            if any(key not in library or not library[key].get('enabled', True) for key in selection):
                raise ValueError(f'{name}/{node}: unknown or disabled language model in {selection}')
            if standard:
                profile['models'].update({alias: library[key] for alias, key in zip(aliases, selection)})
            resolved = dict(runtime='llm', catalog=mode['catalog'], models=aliases)
        profile['modes'][name] = resolved


def load_profile(path, catalog=None):
    data = yaml.safe_load(path.read_text(encoding='utf-8'))
    if isinstance(data, dict) and 'profile' in data.get('hardware', {}):
        hardware = data['hardware'].copy()
        key = hardware.pop('profile')
        mapping = yaml.safe_load((path.parent / 'hardware-mapping.yaml').read_text(encoding='utf-8'))
        if key not in mapping:
            raise ValueError(f'{path.name}: unknown hardware profile {key!r}')
        data['hardware'] = {**mapping[key], **hardware}
    if isinstance(data, dict) and 'node' in data and data.get('role') in ('node', 'worker', 'edge'):
        runtime = runtime_name(data)
        if runtime not in ('llama-swap', 'ollama', 'geniex'):
            raise ValueError(f'Unknown node runtime in {path.name}: {runtime}')
        data.update(role='node', runtime=runtime)
    if isinstance(data, dict) and 'node' in data:
        model_settings(data, catalog if catalog is not None else cluster_models(path.parent))
    return data


def check_gpu(hardware, drm=Path('/sys/class/drm')):
    vendor, device = hardware['vendor'], hardware.get('pci_device')
    visible = []
    for card in sorted(drm.glob('card[0-9]*')):
        if not re.fullmatch(r'card\d+', card.name):
            continue
        try:
            detected = tuple((card / 'device' / key).read_text().strip() for key in ('vendor', 'device'))
        except FileNotFoundError:
            continue
        if detected[0] == vendor and (not device or detected[1] == device):
            return
        visible.append(':'.join(detected))
    raise RuntimeError(f"Expected DRM GPU {vendor}:{device or 'any'}, visible: {', '.join(visible) or 'none'}")


def profiles(directory=CONFIG):
    result = {}
    catalog = cluster_models(directory)
    for path in sorted(directory.glob('*.yaml')):
        if path.name == 'cluster-models.yaml':
            continue
        data = load_profile(path, catalog)
        if not isinstance(data, dict) or 'node' not in data:
            continue
        name = data['node']
        if name != path.stem or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', name):
            raise ValueError(f'Invalid node identity in {path.name}')
        if data.get('role') not in ('gateway', 'node'):
            raise ValueError(f'Unknown role in {path.name}')
        result[name] = data
    return result


def gateway(nodes):
    found = [name for name, spec in nodes.items() if spec['role'] == 'gateway']
    if len(found) != 1:
        raise ValueError('Expected exactly one gateway YAML profile')
    return found[0]


def routes_for(config, nodes):
    """Expand the active names using each node's API port. Accept older URL maps."""
    from urllib.parse import urlsplit
    active = config['nodes']
    if isinstance(active, dict):
        return active
    if not isinstance(active, list) or any(not isinstance(n, str) or n not in nodes for n in active):
        raise ValueError('nodes must list known node names')
    if len(set(active)) != len(active):
        raise ValueError('Duplicate gateway inventory entry')
    routes = {}
    for name in active:
        profile = nodes[name]
        if profile['role'] == 'gateway':
            url = profile['endpoint'].rstrip('/') + '/v1'
        else:
            port = profile.get('port') or urlsplit(profile['endpoint']).port
            url = f'http://{name}:{port}/v1'
        routes[name] = {'enabled': True, 'url': profile.get('gateway_url', url)}
    return routes


def members(nodes):
    for name, spec in routes_for(nodes[gateway(nodes)], nodes).items():
        if name not in nodes or type(spec.get('enabled')) is not bool:
            raise ValueError(f'Invalid gateway inventory entry: {name}')
        if spec['enabled']:
            yield name, nodes[name]['role']


if __name__ == '__main__':
    import argparse
    import sys

    from release import version
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', action='version', version='local-ai-cluster v' + version())
    parser.add_argument('--gateway-yaml', action='store_true', help='Read active gateway YAML from stdin')
    parser.add_argument('--runtimes', action='store_true', help='Include runtime in gateway inventory output')
    args = parser.parse_args()
    nodes = profiles()
    name = gateway(nodes)
    if args.gateway_yaml:
        config = yaml.safe_load(sys.stdin.buffer.read())
        if not isinstance(config, dict) or config.get('node') != name or config.get('role') != 'gateway':
            parser.error('Remote YAML does not match the configured gateway')
        nodes[name] = config
        for node, role in members(nodes):
            print(node, role, *([runtime_name(nodes[node])] if args.runtimes else []), sep='\t')
    else:
        print(name)
