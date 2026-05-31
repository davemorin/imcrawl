import os
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

import imcrawl.cli as cli


class ImportFixtureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.chat_db = root / "chat.db"
        self.mirror_db = root / "mirror.db"
        self.old_chat = cli.CHAT_DB_PATH
        self.old_mirror = cli.MIRROR_DB_PATH
        self.old_addressbook = cli.ADDRESSBOOK_PATH
        cli.CHAT_DB_PATH = self.chat_db
        cli.MIRROR_DB_PATH = self.mirror_db
        cli.ADDRESSBOOK_PATH = root / "missing-addressbook.db"
        self._create_chat_fixture()

    def tearDown(self):
        cli.CHAT_DB_PATH = self.old_chat
        cli.MIRROR_DB_PATH = self.old_mirror
        cli.ADDRESSBOOK_PATH = self.old_addressbook
        self.tmp.cleanup()

    def _create_chat_fixture(self):
        conn = sqlite3.connect(self.chat_db)
        conn.executescript(
            """
            CREATE TABLE message (
                ROWID INTEGER PRIMARY KEY,
                text TEXT,
                attributedBody BLOB,
                is_from_me INTEGER,
                date INTEGER,
                service TEXT,
                handle_id INTEGER
            );
            CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
            CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, display_name TEXT, style INTEGER);
            CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
            CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
            """
        )
        conn.execute("INSERT INTO handle VALUES (1, '+14155551212')")
        conn.execute("INSERT INTO handle VALUES (2, '+14155559876')")
        conn.execute("INSERT INTO chat VALUES (1, 'chat-1', 'Fixture Chat', 45)")
        conn.execute("INSERT INTO chat VALUES (2, 'group-1', NULL, 43)")
        conn.execute("INSERT INTO chat_handle_join VALUES (2, 1)")
        conn.execute("INSERT INTO chat_handle_join VALUES (2, 2)")
        conn.execute(
            "INSERT INTO message VALUES (1, 'hello fixture denver', NULL, 0, ?, 'iMessage', 1)",
            (1_000_000_000,),
        )
        conn.execute(
            "INSERT INTO message VALUES (2, 'older fixture', NULL, 0, ?, 'iMessage', 1)",
            (500_000_000,),
        )
        conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
        conn.execute("INSERT INTO chat_message_join VALUES (1, 2)")
        conn.execute(
            "INSERT INTO message VALUES (4, 'group fixture', NULL, 0, ?, 'iMessage', 2)",
            (1_500_000_000,),
        )
        conn.execute("INSERT INTO chat_message_join VALUES (2, 4)")
        conn.commit()
        conn.close()

    def test_import_from_minimal_chat_fixture(self):
        cli.cmd_import(Namespace(since=None, incremental=False, json=False))
        conn = sqlite3.connect(self.mirror_db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0], 2)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 2)
        texts = {r[0] for r in conn.execute("SELECT text FROM messages").fetchall()}
        self.assertIn("hello fixture denver", texts)
        group = conn.execute("SELECT display_name, style FROM chats WHERE chat_id='group-1'").fetchone()
        self.assertIn("+14155551212", group[0])
        self.assertEqual(group[1], 43)
        rows = conn.execute(
            "SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'denver'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        conn.close()

    def test_since_filters_import(self):
        cli.cmd_import(Namespace(since="2001-01-01T00:00:00.750000", incremental=False, json=False))
        conn = sqlite3.connect(self.mirror_db)
        texts = {r[0] for r in conn.execute("SELECT text FROM messages").fetchall()}
        self.assertEqual(texts, {"hello fixture denver", "group fixture"})
        conn.close()

    def test_incremental_import_adds_new_messages_only(self):
        cli.cmd_import(Namespace(since=None, incremental=False, json=False))
        conn = sqlite3.connect(self.chat_db)
        conn.execute(
            "INSERT INTO message VALUES (3, 'new incremental message', NULL, 0, ?, 'iMessage', 1)",
            (2_000_000_000,),
        )
        conn.execute("INSERT INTO chat_message_join VALUES (1, 3)")
        conn.commit()
        conn.close()

        cli.cmd_import(Namespace(since=None, incremental=True, json=False))
        mirror = sqlite3.connect(self.mirror_db)
        texts = {r[0] for r in mirror.execute("SELECT text FROM messages").fetchall()}
        self.assertIn("new incremental message", texts)
        self.assertEqual(len(texts), 4)
        mirror.close()


if __name__ == "__main__":
    unittest.main()
