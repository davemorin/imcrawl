import os
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

import imcrawl.cli as cli
from imcrawl.cli import (
    apple_timestamp_to_iso,
    extract_text_from_attributed_body,
    init_mirror_db,
    normalize_phone,
    parse_since_to_apple_timestamp,
    redact_text,
)


class CoreTests(unittest.TestCase):
    def test_normalize_phone(self):
        self.assertEqual(normalize_phone("+1 (415) 555-1212"), "4155551212")
        self.assertEqual(normalize_phone("555-1212"), "5551212")
        self.assertIsNone(normalize_phone(""))

    def test_apple_timestamp_zero(self):
        self.assertIsNone(apple_timestamp_to_iso(0))

    def test_apple_timestamp_epoch(self):
        self.assertEqual(apple_timestamp_to_iso(1_000_000_000), "2001-01-01 00:00:01")

    def test_parse_since_iso_date(self):
        self.assertEqual(parse_since_to_apple_timestamp("2001-01-01T00:00:01"), 1_000_000_000)

    def test_redact_text(self):
        self.assertEqual(redact_text("email me a@example.com or +1 (415) 555-1212"), "email me [email] or [phone]")

    def test_extract_longest_readable_fallback(self):
        blob = b"\x00\x01noise\x00This is the readable message\x00\xff"
        self.assertEqual(extract_text_from_attributed_body(blob), "This is the readable message")


class MirrorDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cli.MIRROR_DB_PATH
        cli.MIRROR_DB_PATH = Path(self.tmp.name) / "imcrawl.db"

    def tearDown(self):
        cli.MIRROR_DB_PATH = self.old_db
        self.tmp.cleanup()

    def test_init_mirror_db_creates_schema_and_fts(self):
        conn = init_mirror_db()
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            )
        }
        self.assertIn("messages", tables)
        self.assertIn("chats", tables)
        self.assertIn("contacts", tables)
        self.assertIn("messages_fts", tables)
        conn.close()

    def test_fts_round_trip(self):
        conn = init_mirror_db()
        conn.execute(
            """
            INSERT INTO messages
            (id, chat_id, chat_name, handle, contact_name, text, is_from_me, service, timestamp, apple_timestamp)
            VALUES (1, 'chat1', 'Test Chat', '+14155551212', 'Alice', 'hello denver friends', 0, 'iMessage', '2026-01-01 00:00:00', 0)
            """
        )
        conn.execute("INSERT INTO messages_fts(rowid, text) VALUES (1, 'hello denver friends')")
        conn.commit()
        rows = conn.execute(
            """
            SELECT m.text FROM messages_fts fts
            JOIN messages m ON m.id = fts.rowid
            WHERE messages_fts MATCH ?
            """,
            ("denver",),
        ).fetchall()
        self.assertEqual([r[0] for r in rows], ["hello denver friends"])
        conn.close()


class CliSmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cli.MIRROR_DB_PATH
        cli.MIRROR_DB_PATH = Path(self.tmp.name) / "imcrawl.db"

    def tearDown(self):
        cli.MIRROR_DB_PATH = self.old_db
        self.tmp.cleanup()

    def test_contacts_command_on_empty_db_does_not_crash(self):
        conn = init_mirror_db()
        conn.close()
        cli.cmd_contacts(Namespace(limit=5))


if __name__ == "__main__":
    unittest.main()
