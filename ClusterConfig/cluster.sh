#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
if [[ $# -eq 0 ]]; then set -- health; fi
case "$1" in
  health|setup) exec bash common/setup.sh --admin "$@" ;;
  SmokeTest|smoketest|validate) suite=smoketest ;;
  calibrate|benchmark) suite=calibrate ;;
  *) echo 'Usage: ./cluster.sh health|setup or SmokeTest|calibrate MODE [--node NAME] [--dry-run]' >&2; exit 2 ;;
esac
[[ -n ${2:-} && $2 != -* ]] || { echo "$1 requires a mode" >&2; exit 2; }
mode=$2
shift 2
exec bash common/setup.sh --modes cluster --parallel --suite "$suite" --profile "$mode" "$@"
