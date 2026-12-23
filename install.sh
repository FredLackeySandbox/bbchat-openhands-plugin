#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DEST="${OPENHANDS_SKILLS_DIR:-$HOME/.openhands/skills}/bbchat-openhands-skill"

echo "[bbchat-openhands] Installing Python package..."
if command -v uv >/dev/null 2>&1; then
  uv pip install -e "$REPO_DIR"
else
  python3 -m pip install -e "$REPO_DIR"
fi

echo "[bbchat-openhands] Installing bbchat-openhands-skill -> $SKILL_DEST"
mkdir -p "$SKILL_DEST"
cp "$REPO_DIR/skills/bbchat-openhands-skill/SKILL.md" "$SKILL_DEST/SKILL.md"

echo "[bbchat-openhands] Done! Run 'bbchat-openhands' with BBCHAT_URL, BBCHAT_TOKEN, and LLM_API_KEY."
