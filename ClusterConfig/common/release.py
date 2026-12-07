"""Version the release commit at its baseline and count subsequent first-parent commits."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def version(root=ROOT):
    baseline = (root / 'VERSION').read_text().strip()
    major, minor, patch = map(int, baseline.split('.'))

    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], text=True, capture_output=True)

    try:
        head = git('rev-parse', '--verify', 'HEAD')
    except FileNotFoundError:
        return baseline
    if head.returncode:
        return baseline
    recorded = git('show', 'HEAD:./VERSION')
    if recorded.returncode or recorded.stdout.strip() != baseline:
        return baseline  # First checkout preparing a new release.
    # A shallow boundary can otherwise be mistaken for a version change.
    base = git('log', '-1', '--first-parent', '--format=%H', '--', 'VERSION').stdout.strip()
    if git('rev-parse', '--is-shallow-repository').stdout.strip() == 'true':
        shallow_path = git('rev-parse', '--path-format=absolute', '--git-path', 'shallow').stdout.strip()
        if base in Path(shallow_path).read_text().splitlines():
            raise RuntimeError('Fetch history through the VERSION change to compute the release revision')
    count = git('rev-list', '--first-parent', '--count', base + '..HEAD')
    count.check_returncode()
    return f'{major}.{minor}.{patch + int(count.stdout)}'


def fast_forward(root, expected=None):
    """Fast-forward the current tracking branch, preserving ignored and local files."""
    def git(*args):
        result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)
        if result.returncode:
            raise ValueError(result.stderr.strip() or 'git ' + args[0] + ' failed')
        return result.stdout.strip()

    git('fetch')
    upstream = git('rev-parse', '--verify', '@{upstream}')
    if expected and upstream != expected:
        raise ValueError('upstream commit differs from controller; check the tracked branch and retry')
    git('merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', upstream)
    if git('rev-parse', 'HEAD') != upstream:
        raise ValueError('checkout has local commits ahead of upstream')
    return upstream


if __name__ == '__main__':
    if sys.argv[1:2] == ['--pull']:
        try:
            print(fast_forward(Path.cwd(), *sys.argv[2:]))
        except ValueError as error:
            sys.exit(str(error))
    else:
        print('local-ai-cluster v' + version())
