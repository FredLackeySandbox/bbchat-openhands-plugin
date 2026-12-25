import asyncio
import tempfile
import unittest
from pathlib import Path

from bbchat_openhands.core import (
    BBCHAT_CLIENT_ID,
    BurstGuard,
    GroupCoalescer,
    build_ws_hello_frame,
    clean_reply_text,
    compute_stagger_delay_ms,
    extract_mentioned_handles,
    extract_reaction_directive,
    format_room_context,
    is_direct_mention,
    is_internal_notice,
    is_mentioned,
    is_silent_no_reply,
    load_installation_id,
    markdown_to_richtext,
    normalize_installation_id,
    room_conversation_uuid,
    save_installation_id,
)


class CoreTests(unittest.TestCase):
    def test_silent_no_reply_and_think_strip(self) -> None:
        self.assertTrue(is_silent_no_reply("NO_REPLY"))
        self.assertTrue(is_silent_no_reply("[[NO_REPLY]]"))
        self.assertTrue(is_silent_no_reply("  `NO_REPLY`  "))
        self.assertTrue(is_silent_no_reply("<think>quiet</think>\nNO_REPLY"))
        self.assertTrue(is_silent_no_reply("   "))
        self.assertFalse(is_silent_no_reply("Hi Alice!"))
        self.assertEqual(clean_reply_text("<think>plan</think>Hello!"), "Hello!")

    def test_internal_notice_isolation(self) -> None:
        self.assertTrue(is_internal_notice("Compressing context..."))
        self.assertTrue(is_internal_notice("Compressing context...\n\nContext compacted."))
        self.assertTrue(is_internal_notice("Unable to compact context."))
        self.assertTrue(
            is_internal_notice(
                "⚠️ Error: Cannot reach the model provider at https://openrouter.ai/api/v1/chat/completions.\nDetail"
            )
        )
        self.assertTrue(
            is_internal_notice("The model request failed. Check the provider configuration or service status.")
        )
        self.assertFalse(is_internal_notice("Compressing context in Unix pipelines is neat."))
        self.assertFalse(is_internal_notice("Hello team!"))

    def test_compact_session_init_and_delta(self) -> None:
        init_txt = format_room_context(
            self_name="Ken Thompson",
            self_handle="ken",
            channel_id="01a2a281-d198-73ac-94c5-63023ea12a16",
            channel_kind="group_direct",
            channel_name="Ken Thompson, Donald Knuth",
            participants=["Alice (@alice)", "Ken Thompson (@ken)", "Donald Knuth (@knuth)"],
            sender_label="Alice (@alice)",
            mentioned_handles=[],
            body="Hi team!",
            is_session_init=True,
        )
        self.assertEqual(
            init_txt,
            "[bbchat session: you=Ken Thompson (@ken) | room=group_dm id=01a2a281-d198-73ac-94c5-63023ea12a16 | "
            "members=Alice (@alice), Donald Knuth (@knuth), Ken Thompson (@ken)]\nAlice (@alice): Hi team!",
        )
        self.assertNotIn('"Ken Thompson, Donald Knuth"', init_txt)

        delta_txt = format_room_context(
            self_name="Ken Thompson",
            self_handle="ken",
            channel_id="01a2a281-d198-73ac-94c5-63023ea12a16",
            channel_kind="group_direct",
            participants=["Alice (@alice)", "Ken Thompson (@ken)", "Donald Knuth (@knuth)"],
            sender_label="Donald Knuth (@knuth)",
            body="Good morning!",
            is_session_init=False,
            members_updated=False,
        )
        self.assertEqual(delta_txt, "Donald Knuth (@knuth): Good morning!")

        large_room = format_room_context(
            self_name="Ken Thompson",
            self_handle="ken",
            channel_id="01a2a281-0000-0000-0000-000000000009",
            channel_kind="public",
            channel_name="general",
            participants=[f"User {i} (@u{i})" for i in range(25)],
            sender_label="Alice (@alice)",
            mentioned_handles=["ken"],
            body="@ken thoughts?",
            is_session_init=True,
        )
        self.assertIn("room=#general id=01a2a281-0000-0000-0000-000000000009 | members=25 members]", large_room)
        self.assertIn("[mentions: @ken]", large_room)

    def test_mentions_richtext_uuid_and_burst_guard(self) -> None:
        self.assertEqual(extract_mentioned_handles("Hey @Ken and @knuth"), ["ken", "knuth"])
        self.assertTrue(is_mentioned("Ping @ken", "ken"))
        self.assertFalse(is_mentioned("Ping @knuth", "ken"))

        doc = markdown_to_richtext("*Bold* `code` _italic_\n- item 1")
        self.assertEqual(len(doc["blocks"]), 2)

        self.assertEqual(room_conversation_uuid("chan-1"), room_conversation_uuid("chan-1"))
        self.assertNotEqual(room_conversation_uuid("chan-1"), room_conversation_uuid("chan-2"))

        guard = BurstGuard(max_replies=2, window_seconds=10.0)
        self.assertTrue(guard.allow("r1", now=100.0))
        self.assertTrue(guard.allow("r1", now=101.0))
        self.assertFalse(guard.allow("r1", now=102.0))
        self.assertTrue(guard.allow("r1", now=111.0))

    def test_direct_vs_broadcast_mentions_stagger_and_reactions(self) -> None:
        self.assertTrue(is_direct_mention("Hey @ken", "ken"))
        self.assertTrue(
            is_direct_mention(
                "AST only",
                "ken",
                {"blocks": [{"inlines": [{"type": "mention", "user_id": "u-ken"}]}]},
                "u-ken",
            )
        )
        self.assertFalse(is_direct_mention("@here everyone look", "ken"))
        self.assertFalse(is_direct_mention("@channel update", "ken"))
        self.assertFalse(is_direct_mention("@everyone hi", "ken"))
        self.assertTrue(is_mentioned("@here everyone look", "ken"))
        self.assertTrue(is_mentioned("@everyone hi", "ken"))

        self.assertEqual(compute_stagger_delay_ms(is_direct=True, direct_mention=False), 0)
        self.assertEqual(compute_stagger_delay_ms(is_direct=False, direct_mention=True), 0)
        self.assertEqual(
            compute_stagger_delay_ms(
                is_direct=False, direct_mention=False, recently_participated=True, rng=lambda: 0.0
            ),
            1200,
        )
        self.assertEqual(
            compute_stagger_delay_ms(
                is_direct=False, direct_mention=False, recently_participated=True, rng=lambda: 1.0
            ),
            3500,
        )
        self.assertEqual(
            compute_stagger_delay_ms(
                is_direct=False, direct_mention=False, recently_participated=False, rng=lambda: 0.5
            ),
            6000,
        )

        rx, rem = extract_reaction_directive("[[REACT:👍]]")
        self.assertEqual(rx, {"emoji": "👍", "shortcode": "thumbsup"})
        self.assertEqual(rem, "")

    def test_room_context_live_updates_and_active_typers(self) -> None:
        ctx = format_room_context(
            self_name="Ken Thompson",
            self_handle="ken",
            channel_id="ch-9",
            channel_kind="public",
            channel_name="general",
            sender_label="Alice (@alice)",
            body="Can someone check the build?",
            room_update_lines=["- Donald Knuth (@knuth): Build is green now."],
            active_typers=["Grace Hopper (@grace)"],
            is_session_init=False,
        )
        self.assertIn("[room activity while you waited]", ctx)
        self.assertIn("- Donald Knuth (@knuth): Build is green now.", ctx)
        self.assertIn("[[REACT:👍]]", ctx)
        self.assertIn("[currently typing: Grace Hopper (@grace)]", ctx)

    def test_coalescer_stagger_and_async_typing_hold(self) -> None:
        async def _run() -> None:
            flushes: list[tuple[str, int]] = []
            peer_typing = True

            async def on_flush(key: str, items: list[dict[str, str]]) -> None:
                flushes.append((key, len(items)))

            async def check_typing(_k: str) -> bool:
                return peer_typing

            c = GroupCoalescer(
                40,
                on_flush,
                typing_hold_max_ms=200,
                typing_step_ms=30,
                is_peer_typing=check_typing,
            )
            c.push("room-urgent", {"id": "u1"}, urgent=True, delay_ms=0)
            await asyncio.sleep(0.01)
            self.assertEqual(flushes, [("room-urgent", 1)])

            # Non-direct message buffers instead of flushing at 0ms
            c.push("room-1", {"id": "1"}, urgent=False, delay_ms=40)
            await asyncio.sleep(0.015)
            self.assertEqual(len(flushes), 1)

            c.push("room-1", {"id": "2"}, urgent=False, delay_ms=40)
            await asyncio.sleep(0.08)
            self.assertEqual(len(flushes), 1)

            peer_typing = False
            await asyncio.sleep(0.09)
            self.assertEqual(len(flushes), 2)
            self.assertEqual(flushes[1], ("room-1", 2))
            c.clear()

        asyncio.run(_run())

    def test_client_id_and_installation_id_persistence(self) -> None:
        self.assertEqual(BBCHAT_CLIENT_ID, "bbchat-openhands/0.1.0")
        self.assertEqual(normalize_installation_id("  k7m9p2x4qr\n"), "K7M9P2X4QR")
        self.assertIsNone(normalize_installation_id("short"))
        self.assertIsNone(normalize_installation_id("bad_id"))
        self.assertIsNone(normalize_installation_id("A" * 17))

        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(load_installation_id(tmp))
            self.assertEqual(save_installation_id(tmp, "k7m9p2x4qr"), "K7M9P2X4QR")
            self.assertEqual((Path(tmp) / ".bbchat-installation-id").read_text(encoding="utf-8").strip(), "K7M9P2X4QR")
            self.assertEqual(load_installation_id(tmp), "K7M9P2X4QR")
            self.assertEqual(load_installation_id(tmp, env_override="xyz98765"), "XYZ98765")

        self.assertEqual(
            build_ws_hello_frame(BBCHAT_CLIENT_ID, None),
            {"type": "hello", "client": "bbchat-openhands/0.1.0"},
        )
        self.assertEqual(
            build_ws_hello_frame(BBCHAT_CLIENT_ID, "k7m9p2x4qr"),
            {"type": "hello", "client": "bbchat-openhands/0.1.0", "installation_id": "K7M9P2X4QR"},
        )


if __name__ == "__main__":
    unittest.main()
