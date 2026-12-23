"""CLI entry point for bbchat-openhands."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

from .bridge import BotBrainOpenHandsBridge, BridgeConfig


def _load_dotenv_if_present(path: str | None = None) -> None:
    env_file = Path(path) if path else Path(".env")
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def main() -> None:
    logging.basicConfig(
        level=getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
    )
    _load_dotenv_if_present(os.environ.get("BBCHAT_ENV_FILE"))

    try:
        cfg = BridgeConfig.from_env()
    except Exception as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    bridge = BotBrainOpenHandsBridge(cfg)
    try:
        asyncio.run(bridge.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
