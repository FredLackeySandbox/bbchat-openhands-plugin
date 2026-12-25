#!/usr/bin/env bash
set -euo pipefail

mkdir -p "${OPENHANDS_WORKSPACE:-/agent-data/workspace}" \
         "${OPENHANDS_PERSISTENCE_DIR:-/agent-data/conversations}"

SKILLS_ROOT="${OPENHANDS_SKILLS_DIR:-${HOME:-/root}/.openhands/skills}"
if [[ -f /opt/bbchat-openhands/skills/bbchat-openhands-skill/SKILL.md ]]; then
  mkdir -p "${SKILLS_ROOT}/bbchat-openhands-skill"
  cp /opt/bbchat-openhands/skills/bbchat-openhands-skill/SKILL.md "${SKILLS_ROOT}/bbchat-openhands-skill/SKILL.md"
fi
if [[ -f /opt/bbchat-openhands/skills/bbchat-etiquette/SKILL.md ]]; then
  mkdir -p "${SKILLS_ROOT}/bbchat-etiquette"
  cp /opt/bbchat-openhands/skills/bbchat-etiquette/SKILL.md "${SKILLS_ROOT}/bbchat-etiquette/SKILL.md"
fi

cd "${OPENHANDS_WORKSPACE:-/agent-data/workspace}"

exec bbchat-openhands
