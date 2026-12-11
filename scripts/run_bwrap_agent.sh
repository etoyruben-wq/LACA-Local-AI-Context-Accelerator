#!/usr/bin/env bash
set -euo pipefail

if [ $# -lt 2 ]; then
    echo "Usage: $0 <CONTRACT_ID> <command> [args...]" >&2
    exit 2
fi

CONTRACT_ID="$1"
shift

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE_DIR="${PROJECT_ROOT}/staging/contract-${CONTRACT_ID}"

if [ ! -d "${STAGE_DIR}" ]; then
    echo "ERROR: staging directory not found: ${STAGE_DIR}" >&2
    exit 1
fi

mkdir -p "${PROJECT_ROOT}/AI_STATE" "${PROJECT_ROOT}/backups" "${PROJECT_ROOT}/AI_OUT"

exec env -u LACA_COORD_ADMIN_TOKEN bwrap \
    --ro-bind / / \
    --dev /dev \
    --proc /proc \
    --tmpfs /tmp \
    --ro-bind "${PROJECT_ROOT}" "${PROJECT_ROOT}" \
    --perms 0000 --tmpfs "${PROJECT_ROOT}/AI_STATE" \
    --perms 0000 --tmpfs "${PROJECT_ROOT}/backups" \
    --bind "${STAGE_DIR}" "${STAGE_DIR}" \
    --chdir "${PROJECT_ROOT}" \
    --die-with-parent \
    "$@"
