"""Stage one private project, render it on one enabled worker, and retrieve its MP4."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import shlex
import subprocess
import sys
from uuid import uuid4

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'common'))
from inventory import gateway, members, profiles
from modes import ssh_command
from parallel_modes import display

MODE = 'video-abliterated'


def project_files(folder):
    source = folder / 'source'
    photos = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff'}
    videos = {'.mov', '.mp4', '.m4v', '.webm', '.mkv', '.avi'}
    media = sorted((p for p in source.iterdir() if p.is_file() and p.suffix.lower() in photos | videos),
                   key=lambda p: (p.name.casefold(), p.name)) if source.is_dir() else []
    if not media:
        raise ValueError('no source')
    if HERE.parent in (folder, *folder.parents):
        raise ValueError('Choose a project folder outside the cluster checkout.')
    prompt = folder / 'prompt.txt'
    if not prompt.is_file() or not prompt.read_text(encoding='utf-8-sig').strip():
        raise ValueError('Write your video prompt in prompt.txt first.')
    files = {'prompt.txt': prompt}
    for index, path in enumerate(media):
        kind = 'photo' if path.suffix.lower() in photos else 'video'
        files[f'{index:012d}-{kind}{path.suffix.lower()}'] = path
    return files


def choose_worker(requested):
    configs = profiles()
    router = gateway(configs)
    ssh, cd = ssh_command(router)
    spec = subprocess.check_output([*ssh, cd + 'cat ' + shlex.quote(f'config/{router}.yaml')])
    configs[router] = yaml.safe_load(spec)
    for node, _ in members(configs):
        if requested and requested != node:
            continue
        if configs[node].get('modes', {}).get(MODE, {}).get('runtime') != 'comfyui':
            continue
        try:
            ssh, cd = ssh_command(node)
            probe = subprocess.run([*ssh, 'systemctl is-active --quiet local-ai-media.service && '
                                    'cat ~/inference/config/mode-state.json ~/inference/config/media-verified.json'],
                                   capture_output=True, text=True)
            if probe.returncode:
                display(node, 'SKIPPED', probe.stderr.strip() or 'media service unavailable')
                continue
            state, end = json.JSONDecoder().raw_decode(probe.stdout.lstrip())
            if state.get('mode') == MODE:
                base = Path(json.loads(probe.stdout.lstrip()[end:])['base']).as_posix()
                return node, ssh, cd, base
            display(node, 'SKIPPED', 'different mode')
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            display(node, 'FAILED', str(error))
    raise ValueError(f'No eligible worker serving {MODE}. Check cluster-mode status.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--node')
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    folder = args.folder.resolve()
    files = project_files(folder)
    print(f'{len(files) - 1} source file(s)', flush=True)
    node, ssh, cd, base = choose_worker(args.node)
    run_id = datetime.now().strftime('film-%Y%m%d-%H%M%S-') + uuid4().hex[:8]
    remote = f'{base}/projects/{run_id}'
    local = folder / f'{run_id}.mp4'
    print(f'Worker: {node}\nWorker movie: {remote}/final-21s.mp4\nWindows movie: {local}', flush=True)
    if args.preview:
        display(node, 'PREVIEW', 'render')
        return
    try:
        render_project(files, ssh, cd, base, remote, local)
    except (OSError, subprocess.CalledProcessError) as error:
        display(node, 'FAILED', str(error))
        raise
    display(node, 'OK', str(local))


def render_project(files, ssh, cd, base, remote, local):
    subprocess.run([*ssh, 'umask 077 && mkdir -p ' + shlex.quote(base + '/projects') +
                    ' && mkdir ' + shlex.quote(remote)], check=True)
    scp = ['scp', *ssh[1:-1]]
    for staged_name, path in files.items():
        dest = remote + '/' + staged_name
        subprocess.run([*scp, str(path), ssh[-1] + ':' + dest], check=True)
    cmd = cd + 'umask 077 && ' + shlex.join([base + '/venv/bin/python', '-u', '-', remote])
    with (HERE / 'worker.py').open('rb') as program:
        subprocess.run([*ssh, cmd], stdin=program, check=True)
    partial = local.with_suffix('.mp4.part')
    subprocess.run([*scp, ssh[-1] + ':' + remote + '/final-21s.mp4', str(partial)], check=True)
    partial.rename(local)
    print(f'Finished: {local}')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'Video project failed: {error}')
