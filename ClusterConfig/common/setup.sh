#!/usr/bin/env bash
# Shared launcher. Uses OS Python + PyYAML, or uv's isolated Python environment.
# No GPU packages or application services are installed by this launcher.
# If neither option is present, install a current Python + PyYAML (Linux) or uv.
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ ${1:-} == --single ]]; then
  shift
  node=${1#setup-}
  node=${node%.sh}
  shift
  code=0
  bash "$HERE/setup.sh" "$node" "$@" || code=$?
  status=OK; color=32
  if (( code )); then status=FAILED; color=31; fi
  if [[ -t 2 && -z ${NO_COLOR+x} ]]; then
    printf '\033[96m[%s]\033[0m \033[%sm%s\033[0m\n' "$node" "$color" "$status" >&2
  else
    printf '[%s] %s\n' "$node" "$status" >&2
  fi
  exit "$code"
fi
[[ $(id -u) != 0 ]] || { echo 'Run as your normal login user, not root.' >&2; exit 1; }
entry="$HERE/manage.py"
offline=
case "${1:-}" in
  --receive-catalog)
    cd "$HERE/../config"
    tmp=$(mktemp .catalog.XXXXXX)
    trap 'rm -f "$tmp"' EXIT
    python3 -m base64 -d > "$tmp"
    [[ $(git hash-object --no-filters "$tmp") == "${2:?expected catalog hash}" ]] || { echo 'Catalog transfer incomplete' >&2; exit 1; }
    chmod 644 "$tmp"
    mv -f "$tmp" cluster-models.yaml
    exit 0
    ;;
  --admin)
    entry="$HERE/cluster_admin.py"
    offline=--offline
    shift
    ;;
  --inventory)
    entry="$HERE/modes.py"
    shift
    set -- inventory --roles "$@"
    ;;
  --modes)
    entry="$HERE/modes.py"
    shift
    case "${1:-}" in
      provision-*|download-media) ;;
      *) offline=--offline ;;
    esac
    ;;
esac
for interpreter in python3 python; do
  if command -v "$interpreter" >/dev/null && "$interpreter" -c 'import sys, yaml, tarfile; assert sys.version_info >= (3, 9) and hasattr(tarfile, "data_filter")' >/dev/null 2>&1; then
    exec "$interpreter" "$entry" "$@"
  fi
done
if command -v uv >/dev/null; then
  exec uv run ${offline:+"$offline"} --no-project --python 3.12 --with pyyaml==6.0.3 python "$entry" "$@"
fi
echo 'Install Python with PyYAML or uv on this machine (Mac: brew install uv).' >&2
exit 1
