"""Version the release commit at its baseline and count subsequent first-parent commits."""
from pathlib import Path
import subprocess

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


if __name__ == '__main__':
    print('local-ai-cluster v' + version())
