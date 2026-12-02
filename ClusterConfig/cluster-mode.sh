#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
mode=${1:-status}
case "$mode" in
  -*) mode=status ;;
  *) shift || true ;;
esac
if [[ $mode != status ]]; then set -- --profile "$mode" "$@"; fi
exec bash common/setup.sh --modes cluster --parallel "$@"
