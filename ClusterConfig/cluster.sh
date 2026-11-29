#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
case "${1:-}" in
  SmokeTest|smoketest|validate) suite=smoketest ;;
  calibrate|benchmark) suite=calibrate ;;
  *) echo 'Usage: ./cluster.sh SmokeTest|calibrate MODE [--node NAME] [--dry-run]' >&2; exit 2 ;;
esac
[[ -n ${2:-} && $2 != -* ]] || { echo "$1 requires a mode" >&2; exit 2; }
mode=$2
shift 2
exec bash common/setup.sh --modes cluster --suite "$suite" --profile "$mode" "$@"
