#!/usr/bin/env bash
set -euo pipefail

mkdir -p "${OPENHANDS_WORKSPACE:-/agent-data/workspace}" \
         "${OPENHANDS_PERSISTENCE_DIR:-/agent-data/conversations}"

cd "${OPENHANDS_WORKSPACE:-/agent-data/workspace}"

exec bbchat-openhands
