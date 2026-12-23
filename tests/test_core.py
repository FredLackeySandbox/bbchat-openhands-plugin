import unittest

from bbchat_openhands.core import (
    BurstGuard,
    clean_reply_text,
    extract_mentioned_handles,
    format_room_context,
    is_internal_notice,
    is_mentioned,
    is_silent_no_reply,
    markdown_to_richtext,
    room_conversation_uuid,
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


if __name__ == "__main__":
    unittest.main()
