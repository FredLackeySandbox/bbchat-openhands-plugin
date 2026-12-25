"""Native OpenHands Software Agent SDK conversation runner."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from .core import room_conversation_uuid

logger = logging.getLogger("bbchat_openhands.runner")


def _extract_text_from_event(ev: Any) -> str:
    """Best-effort extraction of assistant text from an OpenHands SDK event."""
    # FinishAction / ActionEvent with finish message
    action = getattr(ev, "action", None)
    if action is not None:
        kind = getattr(action, "kind", "") or type(action).__name__
        if "Finish" in str(kind):
            msg = getattr(action, "message", None)
            if isinstance(msg, str) and msg.strip():
                return msg.strip()

    # MessageEvent from agent/assistant
    source = str(getattr(ev, "source", "") or "").lower()
    llm_msg = getattr(ev, "llm_message", None)
    if llm_msg is not None:
        role = str(getattr(llm_msg, "role", "") or "").lower()
        if role == "assistant" or source == "agent":
            content = getattr(llm_msg, "content", None)
            if isinstance(content, str) and content.strip():
                return content.strip()
            if isinstance(content, list):
                chunks: list[str] = []
                for item in content:
                    txt = getattr(item, "text", None)
                    if txt is None and isinstance(item, dict):
                        txt = item.get("text")
                    if isinstance(txt, str) and txt.strip():
                        chunks.append(txt.strip())
                if chunks:
                    return "\n\n".join(chunks)

    # Generic fallback for assistant message attribute
    if source == "agent":
        msg = getattr(ev, "message", None)
        if isinstance(msg, str) and msg.strip():
            return msg.strip()

    return ""


class OpenHandsRunner:
    """Manages persistent per-room OpenHands SDK Conversations."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str = "",
        workspace_dir: str,
        persistence_dir: str,
        skill_path: str = "",
        etiquette_skill_path: str = "",
        persona_path: str = "",
        enable_tools: bool = False,
        max_iterations: int = 8,
    ):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.workspace_dir = str(Path(workspace_dir).resolve())
        self.persistence_dir = str(Path(persistence_dir).resolve())
        self.skill_path = skill_path
        self.etiquette_skill_path = etiquette_skill_path
        self.persona_path = persona_path
        self.enable_tools = enable_tools
        self.max_iterations = max(1, max_iterations)

        Path(self.workspace_dir).mkdir(parents=True, exist_ok=True)
        Path(self.persistence_dir).mkdir(parents=True, exist_ok=True)

        self._agent: Any = None
        self._conversations: dict[str, Any] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _build_agent(self) -> Any:
        if self._agent is not None:
            return self._agent

        from openhands.sdk import LLM, Agent, AgentContext
        from openhands.sdk.context import Skill

        llm_kwargs: dict[str, Any] = {
            "model": self.model,
            "api_key": SecretStr(self.api_key) if self.api_key else None,
        }
        if self.base_url:
            llm_kwargs["base_url"] = self.base_url
        llm = LLM(**llm_kwargs)

        skills: list[Any] = []
        suffix_parts: list[str] = []

        if self.persona_path and Path(self.persona_path).is_file():
            persona_text = Path(self.persona_path).read_text(encoding="utf-8").strip()
            if persona_text:
                skills.append(Skill(name="agent-persona", content=persona_text, trigger=None))
                suffix_parts.append(persona_text)

        if self.etiquette_skill_path and Path(self.etiquette_skill_path).is_file():
            etiquette_text = Path(self.etiquette_skill_path).read_text(encoding="utf-8").strip()
            if etiquette_text:
                skills.append(Skill(name="bbchat-etiquette", content=etiquette_text, trigger=None))
                suffix_parts.append(etiquette_text)

        if self.skill_path and Path(self.skill_path).is_file():
            skill_text = Path(self.skill_path).read_text(encoding="utf-8").strip()
            if skill_text:
                skills.append(Skill(name="bbchat-openhands-skill", content=skill_text, trigger=None))
                suffix_parts.append(skill_text)

        agent_context = AgentContext(
            skills=skills,
            system_message_suffix="\n\n".join(suffix_parts) if suffix_parts else None,
            load_user_skills=False,
            load_public_skills=False,
        )

        tools: list[Any] = []
        if self.enable_tools:
            from openhands.sdk import Tool
            from openhands.tools.file_editor import FileEditorTool
            from openhands.tools.terminal import TerminalTool

            tools = [
                Tool(name=TerminalTool.name),
                Tool(name=FileEditorTool.name),
            ]

        self._agent = Agent(
            llm=llm,
            tools=tools,
            agent_context=agent_context,
        )
        return self._agent

    def _get_conversation(self, room_key: str) -> Any:
        conv = self._conversations.get(room_key)
        if conv is not None:
            return conv

        from openhands.sdk import Conversation

        agent = self._build_agent()
        conv_id = room_conversation_uuid(room_key)
        conv = Conversation(
            agent=agent,
            workspace=self.workspace_dir,
            persistence_dir=self.persistence_dir,
            conversation_id=conv_id,
            max_iteration_per_run=self.max_iterations,
            visualizer=None,
        )
        self._conversations[room_key] = conv
        return conv

    def _run_turn_sync(self, room_key: str, prompt_text: str) -> tuple[str, str]:
        from openhands.sdk.conversation import get_agent_final_response

        conv = self._get_conversation(room_key)
        conv_id = str(getattr(conv, "id", room_conversation_uuid(room_key)))
        start_idx = len(conv.state.events)

        conv.send_message(prompt_text)
        conv.run()

        new_events = list(conv.state.events)[start_idx:]
        reply = ""
        # Prefer the newest assistant text / FinishAction produced during THIS turn
        for ev in reversed(new_events):
            txt = _extract_text_from_event(ev)
            if txt:
                reply = txt
                break

        if not reply and new_events:
            fallback = get_agent_final_response(new_events)
            if isinstance(fallback, str):
                reply = fallback.strip()

        return conv_id, reply

    async def prompt_room(self, room_key: str, prompt_text: str) -> tuple[str, str]:
        lock = self._locks.setdefault(room_key, asyncio.Lock())
        async with lock:
            return await asyncio.to_thread(self._run_turn_sync, room_key, prompt_text)
