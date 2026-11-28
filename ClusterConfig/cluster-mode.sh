#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
mode=${1:-status}
case "$mode" in
  general|general-abliterated|video|video-abliterated|status) shift || true ;;
  --dry-run|--node|--help|-h) mode=status ;;
  *) echo "Usage: bash cluster-mode.sh [general|general-abliterated|video|video-abliterated|status] [--dry-run] [--node NAME]" >&2; exit 2 ;;
esac
if [[ $mode != status ]]; then set -- --profile "$mode" "$@"; fi
exec bash common/setup.sh --modes cluster "$@"
