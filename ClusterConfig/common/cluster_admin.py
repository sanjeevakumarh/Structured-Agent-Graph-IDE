"""Run cluster health or ordered setup from either controller."""
import argparse
import base64
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace

from inventory import gateway, profiles
from modes import REPO, enabled_members, ssh_command
from parallel_modes import display, run_group
from release import fast_forward, version


def transport(node, router, command):
    if node == router and sys.platform == 'darwin':
        return [], 'cd ' + shlex.quote(str(REPO)) + ' && ' + command
    ssh, prefix = ssh_command(node)
    return ssh, prefix + command


def call(node, router, command, data=None):
    ssh, cmd = transport(node, router, command)
    argv = [*ssh, cmd] if ssh else ['bash', '-c', cmd]
    result = subprocess.run(argv, input=data or b'', capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors='replace').strip() or f'command exited {result.returncode}')
    return result.stdout


def pull_node(node, router, revision):
    # Use the controller's updater so older worker checkouts can bootstrap.
    call(node, router, shlex.join(['python3', '-', '--pull', revision]), (REPO / 'common/release.py').read_bytes())


def prepare(node, router, expected, catalog, revision=None):
    if revision and node != router:
        pull_node(node, router, revision)
    setup = shlex.join(['bash', 'common/setup.sh', node])
    if expected not in call(node, router, setup + ' --version').splitlines():
        raise ValueError('checkout version differs from controller; update this checkout')
    if catalog:
        blob, payload = catalog
        call(node, router, 'test -f config/cluster-models.yaml && bash common/setup.sh --receive-catalog ' + blob, payload)


def prepare_nodes(nodes, router, outcomes, sync_catalog, revision=None):
    expected = ('local-ai-cluster v' + version()).encode()
    catalog = None
    if sync_catalog:
        path = REPO / 'config/cluster-models.yaml'
        payload = path.read_bytes()
        blob = subprocess.check_output(['git', '-C', str(REPO), 'hash-object', '--stdin'], input=payload).decode().strip()
        catalog = blob, base64.b64encode(payload)
    def phase(items, task):
        if items:
            with ThreadPoolExecutor(max_workers=len(items)) as pool:
                pending = {pool.submit(task, name): name for name in items}
                for future in as_completed(pending):
                    try:
                        future.result()
                    except (OSError, ValueError, RuntimeError, KeyError) as error:
                        outcomes[pending[future]] = ('FAILED', str(error))

    phase(nodes, partial(prepare, router=router, expected=expected, catalog=catalog, revision=revision))
    if router not in nodes:
        phase([router], partial(prepare, router=router, expected=expected, catalog=None))
    workers = [n for n in nodes if n not in outcomes and nodes[n].get('runtime') == 'llama-swap']
    try:
        if router in outcomes:
            raise RuntimeError('gateway preflight failed')
        call(router, router, shlex.join(['bash', 'common/setup.sh', router, '--init-keys']))
        key = call(router, router, 'cat ~/inference/config/worker.key').strip()
        if not re.fullmatch(rb'sk-[A-Za-z0-9_-]{32,}', key):
            raise ValueError('invalid gateway worker key')
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        outcomes.setdefault(router, ('FAILED', str(error)))
        outcomes.update({n: ('SKIPPED', 'gateway key unavailable') for n in workers})
    else:
        # Atomic replacement preserves an existing key if a transfer is interrupted.
        digest = hashlib.sha256(key + b'\n').hexdigest()
        write_key = ('umask 077; mkdir -p ~/inference/config && cd ~/inference/config && chmod 700 . && '
                     'tmp=$(mktemp .worker.key.XXXXXX) && trap \'rm -f "$tmp"\' EXIT && '
                     'cat > "$tmp" && test "$(sha256sum < "$tmp" | cut -d\' \' -f1)" = '
                     + digest + ' && mv -f "$tmp" worker.key')
        phase(workers, lambda n: call(n, router, write_key, key + b'\n'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['health', 'setup'])
    parser.add_argument('--pull', action='store_true')
    parser.add_argument('--controller-revision', help=argparse.SUPPRESS)
    parser.add_argument('--yes', action='store_true')
    parser.add_argument('--sync-catalog', action='store_true')
    parser.add_argument('--node')
    args = parser.parse_args()
    if args.action == 'setup' and args.node:
        parser.error('use the node setup script for individual setup')
    if args.sync_catalog and args.action != 'setup':
        parser.error('--sync-catalog requires setup')
    if args.pull and args.action != 'setup':
        parser.error('--pull requires setup')
    if args.pull and not args.controller_revision:
        revision = fast_forward(REPO)
        # Load the updated controller code before discovering or contacting workers.
        return subprocess.call([sys.executable, str(REPO / 'common/cluster_admin.py'), *sys.argv[1:],
                                '--controller-revision', revision])
    specs = profiles()
    router = gateway(specs)
    if args.pull and sys.platform != 'darwin':
        pull_node(router, router, args.controller_revision)
    names = enabled_members(specs)
    if args.node:
        if args.node not in names:
            parser.error('node is outside the enabled inventory')
        names = {args.node: names[args.node]}
    outcomes = {}
    installing = args.action == 'setup'
    if installing and names:
        prepare_nodes({n: specs[n] for n in names}, router, outcomes, args.sync_catalog, args.controller_revision)
    jobs = []
    for node in names:
        if node in outcomes:
            continue
        args_list = ['bash', f'./setup-{node}.sh'] if installing else ['bash', 'common/setup.sh', node, '--health']
        if installing and args.yes:
            args_list.append('--yes')
        cmd = 'export LC_ALL=C SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat; ' + shlex.join(args_list)
        jobs.append(SimpleNamespace(node=node, profile=args.action, interactive=installing,
                                    command=partial(transport, node, router, cmd)))
    outcomes.update(run_group([j for j in jobs if not installing or j.node != router], degraded_nodes=[router]))
    for job in jobs:
        if installing and job.node == router:
            if sys.platform == 'darwin':
                # The router runs locally and last; its installer owns the terminal.
                display(router, 'CONNECTING', 'setup')
                code = subprocess.call(['bash', '-c', job.command()[1]])
                outcomes[router] = ('FAILED', f'exit {code}') if code else ('OK', 'setup')
            else:
                outcomes.update(run_group([job]))
    print('\nNode results')
    for node in dict.fromkeys([*names, *outcomes]):
        display(node, *outcomes[node])
    statuses = {status for status, _ in outcomes.values()}
    return 1 if statuses & {'FAILED', 'SKIPPED', 'REVIEW'} else 3 if 'DEGRADED' in statuses else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f'Cluster operation failed: {error}')
