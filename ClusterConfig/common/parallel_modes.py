"""Concurrent controller-side SSH with serialized terminal output and sudo input."""
from contextlib import ExitStack
import getpass
import os
from queue import Empty, Queue
import secrets
import shlex
import subprocess
import sys
from threading import Thread

from modes import REVIEW_REQUIRED_EXIT, remote_command


def display(node, status, detail=''):
    colors = {'CONNECTING': '33', 'OK': '32', 'SWITCHED': '32', 'FAILED': '31', 'REVIEW': '33',
              'SKIPPED': '33', 'ROUTER': '34', 'PREVIEW': '34', 'DEGRADED': '33'}
    name = f'[{node}]'
    label = status
    if sys.stdout.isatty() and 'NO_COLOR' not in os.environ:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.windll.kernel32
            handle = wintypes.HANDLE(kernel.GetStdHandle(-11))
            mode = wintypes.DWORD()
            color = kernel.GetConsoleMode(handle, ctypes.byref(mode)) and kernel.SetConsoleMode(handle, mode.value | 4)
        else:
            color = True
        if color:
            name = f'\033[96m{name}\033[0m'
            if status:
                label = f'\033[{colors[status]}m{status}\033[0m'
    print(' '.join(part for part in (name, label, detail) if part), flush=True)


def read_output(process, node, token, events):
    try:
        pending = b''
        while True:
            chunk = process.stdout.read1(65536)
            if not chunk:
                break
            lines = (pending + chunk).split(b'\n')
            pending = lines.pop()
            for raw in lines:
                line = raw.decode('utf-8', errors='replace').rstrip('\r')
                if token and line == token:
                    events.put(('password', node, None))
                elif line:
                    events.put(('line', node, line))
            # Existing worker setup confirmations use Python input() without a newline.
            if token and pending.endswith((b' [y/N] ', b'Type yes to approve: ')):
                events.put(('confirm', node, pending.decode('utf-8', errors='replace')))
                pending = b''
        if pending:
            events.put(('line', node, pending.decode('utf-8', errors='replace')))
    finally:
        events.put(('closed', node, None))


def run_group(jobs, degraded_nodes=()):
    events = Queue()
    processes = {}
    results = {}
    with ExitStack() as stack:
        try:
            for job in jobs:
                display(job.node, 'CONNECTING', job.profile or 'status')
                try:
                    ssh, command = job.command() if hasattr(job, 'command') else remote_command(job)
                    interactive = bool(getattr(job, 'interactive', job.profile) and sys.stdin.isatty())
                    token = None
                    if interactive:
                        # sudo disables tty echo before emitting its prompt. Keep each
                        # response on that SSH session; only the main thread reads input.
                        token = 'CLUSTER_SUDO_' + secrets.token_hex(16)
                        command = 'export SUDO_PROMPT=' + shlex.quote('\n' + token + '\n') + '; ' + command
                    process = stack.enter_context(subprocess.Popen(
                        ([ssh[0], '-tt' if interactive else '-T', *ssh[1:], command] if ssh else ['bash', '-c', command]),
                        stdin=subprocess.PIPE if interactive else subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    results[job.node] = ('FAILED', str(exc))
                    continue
                processes[job.node] = process
                Thread(target=read_output, args=(process, job.node, token, events), daemon=True).start()
            while processes:
                try:
                    kind, node, line = events.get(timeout=0.25)
                except Empty:
                    continue  # Let the Windows main thread handle Ctrl+C.
                process = processes[node]
                if kind in ('password', 'confirm'):
                    if process.poll() is None:
                        answer = getpass.getpass(f'[{node}] sudo password: ') if kind == 'password' else input(f'[{node}] {line}')
                        try:
                            process.stdin.write(answer.encode('utf-8') + b'\n')
                            process.stdin.flush()
                        except OSError:
                            pass  # SSH closed; its exit code follows.
                        finally:
                            del answer
                elif kind == 'line':
                    display(node, '', line)
                else:
                    code = process.wait()
                    del processes[node]
                    if code == 0:
                        results[node] = ('OK', '')
                    elif code == 3 and node in degraded_nodes:
                        results[node] = ('DEGRADED', 'gateway health')
                    elif code == 255:
                        results[node] = ('FAILED', 'SSH connection failed')
                    elif code == REVIEW_REQUIRED_EXIT:
                        results[node] = ('REVIEW', 'workflow review required')
                    else:
                        results[node] = ('FAILED', f'remote command exited {code}')
        finally:
            for process in processes.values():
                if process.poll() is None:
                    process.terminate()
    return results
