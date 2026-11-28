#!/usr/bin/env bash
# Set up this node for its configured modes. Use --dry-run to preview.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
node=$(basename -- "${BASH_SOURCE[0]}" .sh)
exec bash "$HERE/common/setup.sh" "${node#setup-}" "$@"
