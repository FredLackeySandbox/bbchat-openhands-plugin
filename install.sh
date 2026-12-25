#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_ROOT="${OPENHANDS_SKILLS_DIR:-$HOME/.openhands/skills}"
SKILL_DEST="${SKILL_ROOT}/bbchat-openhands-skill"

echo "[bbchat-openhands] Installing Python package..."
if command -v uv >/dev/null 2>&1; then
  uv pip install -e "$REPO_DIR"
else
  python3 -m pip install -e "$REPO_DIR"
fi

echo "[bbchat-openhands] Installing bbchat-openhands-skill -> $SKILL_DEST"
mkdir -p "$SKILL_DEST"
cp "$REPO_DIR/skills/bbchat-openhands-skill/SKILL.md" "$SKILL_DEST/SKILL.md"

if [[ -f "$REPO_DIR/skills/bbchat-etiquette/SKILL.md" ]]; then
  ETIQUETTE_DEST="${SKILL_ROOT}/bbchat-etiquette"
  echo "[bbchat-openhands] Installing bbchat-etiquette -> $ETIQUETTE_DEST"
  mkdir -p "$ETIQUETTE_DEST"
  cp "$REPO_DIR/skills/bbchat-etiquette/SKILL.md" "$ETIQUETTE_DEST/SKILL.md"
fi

echo "[bbchat-openhands] Done! Run 'bbchat-openhands' with BBCHAT_URL, BBCHAT_TOKEN, and LLM_API_KEY."
