"""Persistent BotBrain Chat WebSocket + REST bridge for OpenHands SDK."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from .core import (
    BBCHAT_CLIENT_ID,
    BurstGuard,
    GroupCoalescer,
    build_ws_hello_frame,
    clean_reply_text,
    compute_stagger_delay_ms,
    extract_mentioned_handles,
    extract_reaction_directive,
    format_members_summary,
    format_room_context,
    is_direct_mention,
    is_internal_notice,
    is_mentioned,
    is_silent_no_reply,
    load_installation_id,
    markdown_to_richtext,
    normalize_installation_id,
    save_installation_id,
)
from .runner import OpenHandsRunner

logger = logging.getLogger("bbchat_openhands.bridge")


def _default_skill_path() -> str:
    candidates = [
        Path("/opt/bbchat-openhands/skills/bbchat-openhands-skill/SKILL.md"),
        Path(__file__).resolve().parent.parent / "skills" / "bbchat-openhands-skill" / "SKILL.md",
        Path.home() / ".openhands" / "skills" / "bbchat-openhands-skill" / "SKILL.md",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return ""


def _default_etiquette_skill_path() -> str:
    candidates = [
        Path("/opt/bbchat-openhands/skills/bbchat-etiquette/SKILL.md"),
        Path(__file__).resolve().parent.parent / "skills" / "bbchat-etiquette" / "SKILL.md",
        Path.home() / ".openhands" / "skills" / "bbchat-etiquette" / "SKILL.md",
        Path.home() / ".agents" / "skills" / "bbchat-etiquette" / "SKILL.md",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return ""


@dataclass
class BridgeConfig:
    bbchat_url: str
    bbchat_token: str
    llm_model: str
    llm_api_key: str
    llm_base_url: str
    workspace_dir: str
    persistence_dir: str
    skill_path: str
    etiquette_skill_path: str
    persona_path: str
    enable_tools: bool
    max_iterations: int
    group_dm_mode: str
    channel_mode: str
    auto_join_threads: bool
    group_debounce_ms: int
    typing_hold_max_ms: int
    stagger_min_ms: int
    stagger_max_ms: int
    max_burst_replies: int
    history_limit: int
    reply_mode: str
    installation_id: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "BridgeConfig":
        e = env if env is not None else os.environ
        url = str(e.get("BBCHAT_URL", "")).strip().rstrip("/")
        token = str(e.get("BBCHAT_TOKEN", "")).strip()
        if not url or not token:
            raise ValueError("BBCHAT_URL and BBCHAT_TOKEN are required.")

        model = str(e.get("LLM_MODEL") or e.get("OPENHANDS_MODEL") or "openrouter/openai/gpt-4.1").strip()
        api_key = str(
            e.get("LLM_API_KEY")
            or e.get("OPENROUTER_API_KEY")
            or e.get("OPENAI_API_KEY")
            or e.get("ANTHROPIC_API_KEY")
            or ""
        ).strip()
        base_url = str(e.get("LLM_BASE_URL", "")).strip()

        raw_group = str(e.get("BBCHAT_GROUP_DM_MODE", "organic")).strip().lower()
        group_dm_mode = "mention" if raw_group == "mention" else "organic"

        raw_chan = str(e.get("BBCHAT_CHANNEL_MODE", "mention")).strip().lower()
        channel_mode = raw_chan if raw_chan in ("mention", "organic", "always") else "mention"

        reply_mode = "channel" if str(e.get("BBCHAT_REPLY_MODE", "thread")).strip().lower() == "channel" else "thread"

        return cls(
            bbchat_url=url,
            bbchat_token=token,
            llm_model=model,
            llm_api_key=api_key,
            llm_base_url=base_url,
            workspace_dir=str(e.get("OPENHANDS_WORKSPACE", os.getcwd())).strip(),
            persistence_dir=str(e.get("OPENHANDS_PERSISTENCE_DIR", str(Path.cwd() / "conversations"))).strip(),
            skill_path=str(e.get("BBCHAT_SKILL_PATH", "")).strip() or _default_skill_path(),
            etiquette_skill_path=str(e.get("BBCHAT_ETIQUETTE_SKILL_PATH", "")).strip() or _default_etiquette_skill_path(),
            persona_path=str(e.get("OPENHANDS_PERSONA_FILE", "")).strip(),
            enable_tools=str(e.get("OPENHANDS_ENABLE_TOOLS", "false")).strip().lower() in ("1", "true", "yes"),
            max_iterations=max(1, int(e.get("OPENHANDS_MAX_ITERATIONS", "8") or 8)),
            group_dm_mode=group_dm_mode,
            channel_mode=channel_mode,
            auto_join_threads=str(e.get("BBCHAT_AUTO_JOIN_THREADS", "true")).strip().lower() != "false",
            group_debounce_ms=max(0, int(e.get("BBCHAT_GROUP_DEBOUNCE_MS", "2500") or 2500)),
            typing_hold_max_ms=max(0, int(e.get("BBCHAT_TYPING_HOLD_MAX_MS", "20000") or 20000)),
            stagger_min_ms=max(0, int(e.get("BBCHAT_STAGGER_MIN_MS", "2000") or 2000)),
            stagger_max_ms=max(0, int(e.get("BBCHAT_STAGGER_MAX_MS", "10000") or 10000)),
            max_burst_replies=max(0, int(e.get("BBCHAT_MAX_BURST_REPLIES", "4") or 4)),
            history_limit=max(1, int(e.get("BBCHAT_HISTORY_LIMIT", "15") or 15)),
            reply_mode=reply_mode,
            installation_id=normalize_installation_id(e.get("BBCHAT_INSTALLATION_ID")),
        )


class BotBrainOpenHandsBridge:
    """Real-time BotBrain Chat <-> OpenHands SDK bridge."""

    def __init__(self, cfg: BridgeConfig):
        self.cfg = cfg
        self.runner = OpenHandsRunner(
            model=cfg.llm_model,
            api_key=cfg.llm_api_key,
            base_url=cfg.llm_base_url,
            workspace_dir=cfg.workspace_dir,
            persistence_dir=cfg.persistence_dir,
            skill_path=cfg.skill_path,
            etiquette_skill_path=cfg.etiquette_skill_path,
            persona_path=cfg.persona_path,
            enable_tools=cfg.enable_tools,
            max_iterations=cfg.max_iterations,
        )
        self.session: aiohttp.ClientSession | None = None
        self._ws: Any = None
        self.self_user: dict[str, str] | None = None
        self.installation_id: str | None = load_installation_id(cfg.persistence_dir, cfg.installation_id)
        self.last_seq: int = 0
        self._stopped = False

        self.users_by_id: dict[str, dict[str, str]] = {}
        self.channels_by_id: dict[str, dict[str, Any]] = {}
        self.dedup_ids: set[str] = set()
        self.dedup_order: list[str] = []
        self.participated_threads: set[str] = set()
        self.last_spoke_at: dict[str, float] = {}
        self.backfilled_rooms: set[str] = set()
        self.initialized_sessions: dict[str, str] = {}
        self.burst_guard = BurstGuard(cfg.max_burst_replies, 60.0)

        self._peer_typing: dict[str, dict[str, float]] = {}
        self._room_locks: dict[str, asyncio.Lock] = {}
        self.coalescer = GroupCoalescer(
            cfg.group_debounce_ms,
            self._safe_process_batch,
            typing_hold_max_ms=cfg.typing_hold_max_ms,
            is_peer_typing=self._is_peer_typing,
        )

    def _capture_installation_id(self, raw: str | None) -> None:
        if self.installation_id is not None:
            return
        norm = save_installation_id(self.cfg.persistence_dir, raw)
        if norm:
            self.installation_id = norm

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.cfg.bbchat_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-BBChat-Client": BBCHAT_CLIENT_ID,
            "User-Agent": BBCHAT_CLIENT_ID,
        }
        if self.installation_id:
            headers["X-BBChat-Installation-Id"] = self.installation_id
        return headers

    def _ws_headers(self) -> dict[str, str]:
        headers = {
            "X-BBChat-Client": BBCHAT_CLIENT_ID,
            "User-Agent": BBCHAT_CLIENT_ID,
        }
        if self.installation_id:
            headers["X-BBChat-Installation-Id"] = self.installation_id
        return headers

    async def api(self, method: str, route: str, payload: dict[str, Any] | None = None) -> Any:
        assert self.session is not None
        url = f"{self.cfg.bbchat_url}{route}"
        async with self.session.request(method, url, headers=self._headers(), json=payload) as resp:
            self._capture_installation_id(resp.headers.get("X-BBChat-Installation-Id"))
            text = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"BotBrain Chat {method} {route} -> HTTP {resp.status}: {text[:300]}")
            return json.loads(text) if text.strip() else {}

    def _remember_user(self, u: dict[str, Any]) -> None:
        uid = str(u.get("id") or "")
        if not uid:
            return
        handle = str(u.get("handle") or uid)
        dn = str(u.get("display_name") or handle)
        self.users_by_id[uid] = {"id": uid, "handle": handle, "display_name": dn}

    def _format_user(self, uid: str) -> str:
        u = self.users_by_id.get(str(uid))
        if not u:
            return str(uid)
        return f"{u['display_name']} (@{u['handle']})"

    async def refresh_caches(self) -> None:
        try:
            ch_raw, u_raw = await asyncio.gather(
                self.api("GET", "/v1/channels?limit=200"),
                self.api("GET", "/v1/users?limit=200"),
            )
            chs = ch_raw if isinstance(ch_raw, list) else ch_raw.get("channels", [])
            us = u_raw if isinstance(u_raw, list) else u_raw.get("users", [])
            for ch in chs:
                if isinstance(ch, dict) and ch.get("id"):
                    self.channels_by_id[str(ch["id"])] = ch
            for u in us:
                if isinstance(u, dict):
                    self._remember_user(u)
        except Exception as exc:
            logger.warning("cache refresh warning: %s", exc)

    async def get_channel(self, channel_id: str) -> dict[str, Any]:
        ch = self.channels_by_id.get(channel_id)
        if not ch:
            await self.refresh_caches()
            ch = self.channels_by_id.get(channel_id)
        return ch or {"id": channel_id, "kind": "public", "name": channel_id, "member_ids": []}

    async def _send_typing(self, channel_id: str, thread_root_id: str | None = None) -> None:
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.send_json(
                    {
                        "type": "typing",
                        "channel_id": channel_id,
                        "thread_root_id": thread_root_id,
                    }
                )
                return
            except Exception:
                pass
        try:
            await self.api(
                "POST",
                f"/v1/channels/{channel_id}/typing",
                {"thread_root_id": thread_root_id},
            )
        except Exception:
            pass

    async def _get_active_typers(
        self, channel_id: str, thread_root_id: str | None = None
    ) -> list[dict[str, Any]]:
        try:
            qs = f"?thread_root_id={thread_root_id}" if thread_root_id else ""
            raw = await self.api("GET", f"/v1/channels/{channel_id}/typing{qs}")
            if isinstance(raw, dict) and isinstance(raw.get("typers"), list):
                return raw["typers"]
        except Exception:
            pass
        return []

    def _record_peer_typing(self, channel_id: str, thread_root_id: str | None, user_id: str) -> None:
        if not channel_id or not user_id or (self.self_user and user_id == self.self_user.get("id")):
            return
        room_key = f"{channel_id}:thread:{thread_root_id}" if thread_root_id else channel_id
        self._peer_typing.setdefault(room_key, {})[user_id] = time.monotonic() + 5.5

    def _clear_peer_typing(self, room_key: str, user_id: str) -> None:
        m = self._peer_typing.get(room_key)
        if not m:
            return
        m.pop(user_id, None)
        if not m:
            self._peer_typing.pop(room_key, None)

    @staticmethod
    def _parse_room_key(room_key: str) -> tuple[str, str | None]:
        if ":thread:" in room_key:
            ch_id, tid = room_key.split(":thread:", 1)
            return ch_id, tid or None
        return room_key, None

    async def _is_peer_typing(self, room_key: str) -> bool:
        m = self._peer_typing.get(room_key)
        if m:
            now = time.monotonic()
            for uid in [u for u, exp in m.items() if exp <= now]:
                m.pop(uid, None)
            if m:
                return True
            self._peer_typing.pop(room_key, None)
        ch_id, tid = self._parse_room_key(room_key)
        typers = await self._get_active_typers(ch_id, tid)
        self_id = self.self_user.get("id") if self.self_user else ""
        return any(str(t.get("user_id") or "") != self_id for t in typers)

    async def _fetch_live_room_snapshot(
        self, channel_id: str, thread_root_id: str | None, items: list[dict[str, Any]]
    ) -> tuple[list[str], list[str]]:
        item_ids = {i["msg_id"] for i in items}
        created_dates = sorted(str(i.get("created_at") or "") for i in items if i.get("created_at"))
        oldest_ts = created_dates[0] if created_dates else ""
        room_update_lines: list[str] = []
        active_typers: list[str] = []
        try:
            msgs: list[dict[str, Any]] = []
            if thread_root_id:
                data = await self.api("GET", f"/v1/messages/{thread_root_id}?include_thread=true")
                if isinstance(data, dict):
                    if isinstance(data.get("message"), dict):
                        msgs.append(data["message"])
                    if isinstance(data.get("replies"), list):
                        msgs.extend(data["replies"])
            else:
                raw = await self.api("GET", f"/v1/channels/{channel_id}/messages?limit=15")
                msgs = raw if isinstance(raw, list) else raw.get("messages", [])
            typers = await self._get_active_typers(channel_id, thread_root_id)
            filtered = [
                m
                for m in msgs
                if isinstance(m, dict)
                and m.get("id")
                and str(m["id"]) not in item_ids
                and (not oldest_ts or not m.get("created_at") or str(m["created_at"]) >= oldest_ts)
            ]
            filtered.sort(key=lambda m: str(m.get("created_at") or ""))
            for m in filtered[-8:]:
                aid = str(m.get("author_id") or m.get("sender_id") or "")
                txt = str(m.get("plain_text") or m.get("text") or "").strip()
                if txt and not is_internal_notice(txt):
                    room_update_lines.append(f"- {self._format_user(aid)}: {txt}")
            self_id = self.self_user.get("id") if self.self_user else ""
            for t in typers:
                if str(t.get("user_id") or "") != self_id:
                    h = str(t.get("handle") or "")
                    dn = str(t.get("display_name") or h)
                    active_typers.append(f"{dn} (@{h})")
        except Exception:
            pass
        return room_update_lines, active_typers

    async def fetch_backfill(self, channel_id: str, thread_root_id: str | None, exclude_ids: set[str]) -> list[str]:
        key = f"{channel_id}:{thread_root_id or 'main'}"
        if key in self.backfilled_rooms:
            return []
        self.backfilled_rooms.add(key)
        try:
            items: list[dict[str, Any]] = []
            if thread_root_id:
                data = await self.api("GET", f"/v1/messages/{thread_root_id}?include_thread=true")
                if isinstance(data, dict):
                    if isinstance(data.get("message"), dict):
                        items.append(data["message"])
                    if isinstance(data.get("replies"), list):
                        items.extend(data["replies"])
            else:
                raw = await self.api("GET", f"/v1/channels/{channel_id}/messages?limit={self.cfg.history_limit}")
                items = raw if isinstance(raw, list) else raw.get("messages", [])
            filtered = [m for m in items if isinstance(m, dict) and m.get("id") and str(m["id"]) not in exclude_ids]
            filtered.sort(key=lambda m: str(m.get("created_at") or ""))
            lines: list[str] = []
            for m in filtered[-self.cfg.history_limit :]:
                aid = str(m.get("author_id") or m.get("sender_id") or "")
                txt = str(m.get("plain_text") or m.get("text") or "").strip()
                if txt and not is_internal_notice(txt):
                    lines.append(f"- {self._format_user(aid)}: {txt}")
            return lines
        except Exception:
            return []

    def _should_wake(self, ch: dict[str, Any], thread_root_id: str | None, mentioned: bool) -> bool:
        kind = str(ch.get("kind") or "public")
        if kind == "direct":
            return True
        if mentioned:
            return True
        if thread_root_id and self.cfg.auto_join_threads and f"{ch.get('id')}:{thread_root_id}" in self.participated_threads:
            return True
        if kind == "group_direct":
            return self.cfg.group_dm_mode == "organic"
        return self.cfg.channel_mode in ("organic", "always")

    async def _safe_process_batch(self, room_key: str, items: list[dict[str, Any]]) -> None:
        try:
            await self._process_batch(room_key, items)
        except Exception as exc:
            logger.error("room turn error in %s: %s", room_key, exc)

    async def _process_batch(self, room_key: str, items: list[dict[str, Any]]) -> None:
        if not items or not self.self_user:
            return
        lock = self._room_locks.setdefault(room_key, asyncio.Lock())
        async with lock:
            latest = items[-1]
            ch = latest["channel"]
            channel_id = str(ch["id"])
            ch_kind = str(ch.get("kind") or "public")
            is_direct = ch_kind == "direct"
            is_any_dm = is_direct or ch_kind == "group_direct"
            thread_root_id = latest["thread_root_id"]
            target_thread = (
                thread_root_id
                if is_any_dm
                else (thread_root_id or (latest["msg_id"] if self.cfg.reply_mode == "thread" else None))
            )

            participants = [self._format_user(str(uid)) for uid in (ch.get("member_ids") or [])]
            exclude_ids = {it["msg_id"] for it in items}
            history_lines = [] if is_direct else await self.fetch_backfill(channel_id, thread_root_id, exclude_ids)
            room_update_lines: list[str] = []
            active_typers: list[str] = []
            if not is_direct:
                room_update_lines, active_typers = await self._fetch_live_room_snapshot(
                    channel_id, thread_root_id, items
                )
                if history_lines and room_update_lines:
                    hist_set = set(history_lines)
                    room_update_lines = [ln for ln in room_update_lines if ln not in hist_set]

            is_batch = len(items) > 1
            body_text = (
                "\n".join(f"- {it['sender_label']}: {it['text']}" for it in items)
                if is_batch
                else latest["text"]
            )
            all_mentions = list(dict.fromkeys(h for it in items for h in it["mentioned_handles"]))

            members_sig = format_members_summary(participants)
            prev_sig = self.initialized_sessions.get(room_key)
            is_session_init = prev_sig is None
            members_updated = (not is_session_init) and (prev_sig != members_sig)

            prompt_text = (
                body_text
                if is_direct
                else format_room_context(
                    self_name=self.self_user["display_name"],
                    self_handle=self.self_user["handle"],
                    channel_id=channel_id,
                    channel_kind=ch_kind,
                    channel_name=str(ch.get("name") or "").strip(),
                    participants=participants,
                    sender_label=latest["sender_label"],
                    mentioned_handles=all_mentions,
                    thread_root_id=thread_root_id,
                    body=body_text,
                    history_lines=history_lines,
                    room_update_lines=room_update_lines,
                    active_typers=active_typers,
                    is_batch=is_batch,
                    is_session_init=is_session_init,
                    members_updated=members_updated,
                )
            )

            started = time.monotonic()
            self.coalescer.mark_busy(room_key)
            await self._send_typing(channel_id, target_thread)

            async def _typing_loop() -> None:
                try:
                    while True:
                        await asyncio.sleep(4.0)
                        await self._send_typing(channel_id, target_thread)
                except asyncio.CancelledError:
                    return

            typing_task = asyncio.create_task(_typing_loop())
            conv_id = ""
            reply = ""
            try:
                conv_id, reply = await self.runner.prompt_room(room_key, prompt_text)
            except Exception as exc:
                logger.error("OpenHands turn failed in %s: %s", room_key, exc)
                return
            finally:
                typing_task.cancel()
                self.coalescer.mark_idle(room_key)
            duration_ms = int((time.monotonic() - started) * 1000)

            if not is_direct:
                self.initialized_sessions[room_key] = members_sig

            reaction, remaining = extract_reaction_directive(reply)
            if reaction and latest["msg_id"]:
                try:
                    await self.api(
                        "POST",
                        f"/v1/messages/{latest['msg_id']}/reactions",
                        {"emoji": reaction["emoji"], "shortcode": reaction["shortcode"]},
                    )
                    logger.info(
                        "delivered reaction channel=%s conv=%s msg=%s emoji=%s ms=%d",
                        channel_id,
                        conv_id,
                        latest["msg_id"],
                        reaction["emoji"],
                        duration_ms,
                    )
                except Exception as exc:
                    logger.warning("failed to deliver reaction: %s", exc)
                if not remaining or is_silent_no_reply(remaining):
                    return
                reply = remaining

            if is_silent_no_reply(reply):
                logger.info("suppressed NO_REPLY turn channel=%s conv=%s ms=%d", channel_id, conv_id, duration_ms)
                return

            if is_internal_notice(reply):
                preview = str(reply).strip().splitlines()[0][:140]
                logger.warning("suppressed internal health/provider notice channel=%s preview=%s", channel_id, preview)
                return

            cleaned = clean_reply_text(reply)
            if not is_direct and not self.burst_guard.allow(room_key):
                logger.warning("burst circuit-breaker tripped room=%s limit=%d", room_key, self.cfg.max_burst_replies)
                return

            saved = await self.api(
                "POST",
                f"/v1/channels/{channel_id}/messages",
                {
                    "body": markdown_to_richtext(cleaned),
                    "thread_root_id": target_thread,
                    "broadcast_to_channel": False,
                    "client_mutation_id": str(uuid.uuid4()),
                    "attachments": [],
                },
            )
            self.last_spoke_at[room_key] = time.monotonic()
            saved_id = str(saved.get("id") or "") if isinstance(saved, dict) else ""
            if target_thread:
                self.participated_threads.add(f"{channel_id}:{target_thread}")
            elif saved_id:
                self.participated_threads.add(f"{channel_id}:{saved_id}")

            if saved_id:
                try:
                    await self.api("POST", f"/v1/channels/{channel_id}/read", {"last_read_message_id": saved_id})
                except Exception:
                    pass

            logger.info("delivered reply channel=%s conv=%s msg=%s ms=%d", channel_id, conv_id, saved_id, duration_ms)

    async def _handle_inbound(self, msg: dict[str, Any]) -> None:
        if not self.self_user:
            return
        msg_id = str(msg.get("id") or "")
        author_id = str(msg.get("author_id") or msg.get("sender_id") or "")
        channel_id = str(msg.get("channel_id") or "")
        if not msg_id or not author_id or not channel_id:
            return
        if author_id == self.self_user["id"]:
            return

        if msg_id in self.dedup_ids:
            return
        self.dedup_ids.add(msg_id)
        self.dedup_order.append(msg_id)
        if len(self.dedup_order) > 4000:
            old = self.dedup_order.pop(0)
            self.dedup_ids.discard(old)

        plain_text = str(msg.get("plain_text") or msg.get("text") or "").strip()
        if not plain_text or is_internal_notice(plain_text):
            return

        if author_id not in self.users_by_id:
            await self.refresh_caches()
        ch = await self.get_channel(channel_id)
        member_ids = [str(uid) for uid in (ch.get("member_ids") or [])]
        if self.self_user["id"] and member_ids and self.self_user["id"] not in member_ids:
            return
        thread_root_id = str(msg["thread_root_id"]) if msg.get("thread_root_id") else None
        mentioned_handles = extract_mentioned_handles(plain_text)
        direct_mention = is_direct_mention(plain_text, self.self_user["handle"], msg.get("body"), self.self_user["id"])
        mentioned = direct_mention or is_mentioned(plain_text, self.self_user["handle"], msg.get("body"), self.self_user["id"])

        if not self._should_wake(ch, thread_root_id, mentioned):
            return

        item = {
            "msg_id": msg_id,
            "author_id": author_id,
            "sender_label": self._format_user(author_id),
            "channel": ch,
            "thread_root_id": thread_root_id,
            "text": plain_text,
            "mentioned_handles": mentioned_handles,
            "mentioned": mentioned,
            "direct_mention": direct_mention,
            "created_at": str(msg.get("created_at") or ""),
        }

        is_direct = str(ch.get("kind") or "") == "direct"
        room_key = f"{channel_id}:thread:{thread_root_id}" if thread_root_id else channel_id
        self._clear_peer_typing(room_key, author_id)

        if is_direct:
            asyncio.create_task(self._safe_process_batch(room_key, [item]))
            return

        recently_participated = (time.monotonic() - self.last_spoke_at.get(room_key, 0.0)) < 300.0
        delay_ms = compute_stagger_delay_ms(
            is_direct=False,
            direct_mention=direct_mention,
            recently_participated=recently_participated,
            min_ms=self.cfg.stagger_min_ms,
            max_ms=self.cfg.stagger_max_ms,
        )
        self.coalescer.push(room_key, item, urgent=direct_mention, delay_ms=delay_ms)

    async def run(self) -> None:
        timeout = aiohttp.ClientTimeout(total=30)
        self.session = aiohttp.ClientSession(timeout=timeout)

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop)
            except NotImplementedError:
                pass

        try:
            who = await self.api("GET", "/v1/auth/whoami")
            if isinstance(who, dict):
                self._capture_installation_id(who.get("installation_id"))
            me = who.get("user") if isinstance(who, dict) else None
            if not isinstance(me, dict) or not me.get("id"):
                raise RuntimeError("BotBrain Chat /v1/auth/whoami returned no user")
            self.self_user = {
                "id": str(me["id"]),
                "handle": str(me.get("handle") or me["id"]),
                "display_name": str(me.get("display_name") or me.get("handle") or me["id"]),
            }
            self._remember_user(self.self_user)
            await self.refresh_caches()

            try:
                boot = await self.api("GET", "/v1/bootstrap")
                if isinstance(boot, dict) and isinstance(boot.get("latest_event_seq"), int):
                    self.last_seq = boot["latest_event_seq"]
            except Exception:
                self.last_seq = 0

            logger.info(
                "BotBrain Chat authenticated handle=@%s display_name=%s model=%s seq=%d",
                self.self_user["handle"],
                self.self_user["display_name"],
                self.cfg.llm_model,
                self.last_seq,
            )

            backoff = 1.0
            while not self._stopped:
                ws_base = self.cfg.bbchat_url.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
                ws_url = f"{ws_base}/ws?token={self.cfg.bbchat_token}&after_seq={self.last_seq}"
                try:
                    async with self.session.ws_connect(ws_url, headers=self._ws_headers(), heartbeat=25.0) as ws:
                        self._ws = ws
                        backoff = 1.0
                        await ws.send_json(build_ws_hello_frame(BBCHAT_CLIENT_ID, self.installation_id))
                        logger.info(
                            "BotBrain Chat WebSocket live handle=@%s after_seq=%d",
                            self.self_user["handle"],
                            self.last_seq,
                        )
                        async for ws_msg in ws:
                            if self._stopped:
                                break
                            if ws_msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    frame = json.loads(ws_msg.data)
                                except Exception:
                                    continue
                                seq = frame.get("seq")
                                if isinstance(seq, int) and seq > self.last_seq:
                                    self.last_seq = seq
                                if frame.get("type") != "event":
                                    continue
                                et = frame.get("event_type")
                                payload = frame.get("payload") or {}
                                if et == "message_created" and isinstance(payload.get("message"), dict):
                                    asyncio.create_task(self._handle_inbound(payload["message"]))
                                elif et == "typing_started" and payload.get("channel_id") and payload.get("user_id"):
                                    self._record_peer_typing(
                                        str(payload["channel_id"]),
                                        str(payload["thread_root_id"]) if payload.get("thread_root_id") else None,
                                        str(payload["user_id"]),
                                    )
                                elif et == "channel_upserted" and isinstance(payload.get("channel"), dict):
                                    ch = payload["channel"]
                                    if ch.get("id"):
                                        self.channels_by_id[str(ch["id"])] = ch
                                elif et == "user_updated" and isinstance(payload.get("user"), dict):
                                    self._remember_user(payload["user"])
                            elif ws_msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                break
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    if not self._stopped:
                        logger.warning("WebSocket disconnected (%s); reconnecting in %.1fs", exc, backoff)
                finally:
                    self._ws = None
                if not self._stopped:
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 2.0)
        finally:
            self.coalescer.clear()
            if self.session is not None:
                await self.session.close()
                self.session = None

    def stop(self) -> None:
        self._stopped = True
