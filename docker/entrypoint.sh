#!/usr/bin/env bash
set -euo pipefail

cd /workspace/livepeer

command="${1:-help}"
if [[ $# -gt 0 ]]; then
  shift
fi

case "${command}" in
  help|-h|--help)
    cat <<'EOF'
Livepeer + Roboflow media workbench

Commands:
  run-workflow WORKFLOW [args...] Run arbitrary Roboflow workflow JSON with runtime parameters
  test [pytest args...]          Run local tests
  shell                          Start bash

Examples:
  livepeer-poc run-workflow /path/to/workflow.json --runtime-param source=stream_av53zc79i
  livepeer-poc test -q
EOF
    ;;
  run-workflow)
    workflow_json="${1:-}"
    if [[ -z "${workflow_json}" ]]; then
      echo "usage: livepeer-poc run-workflow WORKFLOW_JSON [runtime args...]" >&2
      exit 2
    fi
    shift
    exec python3 scripts/run_livepeer_workflow_runtime.py "${workflow_json}" "$@"
    ;;
  test)
    if [[ $# -eq 0 ]]; then
      exec python3 -m pytest tests
    fi
    exec python3 -m pytest tests "$@"
    ;;
  shell)
    exec /bin/bash
    ;;
  *)
    exec "${command}" "$@"
    ;;
esac
