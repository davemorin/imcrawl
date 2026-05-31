#!/usr/bin/env python3
"""
imcrawl — local-first iMessage mirror and search CLI.

Reads macOS iMessage database (~/Library/Messages/chat.db) read-only,
mirrors data into a local SQLite DB (~/.imcrawl/imcrawl.db) with FTS5
full-text search, resolves contact names from macOS AddressBook.
"""

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

# --- Constants ---
DEFAULT_CHAT_DB_PATH = Path.home() / "Library" / "Messages" / "chat.db"
CHAT_DB_PATH = Path(os.environ.get("IMCRAWL_CHAT_DB", DEFAULT_CHAT_DB_PATH))
DEFAULT_MIRROR_DB_PATH = Path.home() / ".imcrawl" / "imcrawl.db"
MIRROR_DB_PATH = Path(os.environ.get("IMCRAWL_DB", DEFAULT_MIRROR_DB_PATH))
DEFAULT_ADDRESSBOOK_PATH = Path.home() / "Library" / "Application Support" / "AddressBook" / "AddressBook-v22.abcddb"
ADDRESSBOOK_PATH = Path(os.environ.get("IMCRAWL_ADDRESSBOOK_DB", DEFAULT_ADDRESSBOOK_PATH))
APPLE_EPOCH = datetime(2001, 1, 1)
APPLE_EPOCH_UNIX = 978307200

# Chat styles
STYLE_GROUP = 43
STYLE_INDIVIDUAL = 45
SCHEMA_VERSION = "1"


def configure_paths(args):
    """Apply CLI path overrides to module-level paths."""
    global CHAT_DB_PATH, MIRROR_DB_PATH, ADDRESSBOOK_PATH
    if getattr(args, "chat_db", None):
        CHAT_DB_PATH = Path(args.chat_db).expanduser()
    if getattr(args, "db", None):
        MIRROR_DB_PATH = Path(args.db).expanduser()
    if getattr(args, "addressbook_db", None):
        ADDRESSBOOK_PATH = Path(args.addressbook_db).expanduser()


def row_to_dict(row):
    """Convert sqlite Row/tuple-ish rows to JSON-friendly dicts."""
    if isinstance(row, sqlite3.Row):
        return {k: row[k] for k in row.keys()}
    return dict(row)


def emit_json(data):
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def parse_since_to_apple_timestamp(value):
    """Parse YYYY-MM-DD or duration like 90d/12h into Apple nanosecond timestamp."""
    if not value:
        return None
    raw = str(value).strip().lower()
    m = re.fullmatch(r"(\d+)([dhwm])", raw)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        delta = {
            "d": timedelta(days=n),
            "h": timedelta(hours=n),
            "w": timedelta(weeks=n),
            "m": timedelta(days=30 * n),
        }[unit]
        dt = datetime.now() - delta
    else:
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            raise argparse.ArgumentTypeError(
                f"Invalid --since value '{value}'. Use YYYY-MM-DD or duration like 90d."
            )
    return int((dt - APPLE_EPOCH).total_seconds() * 1_000_000_000)


def has_fts5():
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE test_fts USING fts5(text)")
        conn.close()
        return True
    except sqlite3.Error:
        return False


# --- Privacy helpers ---

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\d)")


def redact_text(text):
    if text is None:
        return None
    redacted = EMAIL_RE.sub("[email]", str(text))
    redacted = PHONE_RE.sub("[phone]", redacted)
    return redacted


def redact_handle(handle):
    if not handle:
        return handle
    if "@" in str(handle):
        return "[email]"
    if normalize_phone(str(handle)):
        return "[phone]"
    return "[handle]"


def redact_row_dict(row):
    data = row_to_dict(row)
    for key in ("handle",):
        if key in data:
            data[key] = redact_handle(data[key])
    for key in ("contact_name", "display_name"):
        if key in data and data[key]:
            data[key] = "[contact]"
    for key in ("chat_name",):
        if key in data and data[key]:
            data[key] = "[chat]"
    if "text" in data:
        data["text"] = redact_text(data["text"])
    return data


def maybe_rows_json(rows, redact=False):
    if redact:
        return [redact_row_dict(r) for r in rows]
    return [row_to_dict(r) for r in rows]


# --- Contact Resolution ---

def load_contacts():
    """Load contacts from macOS AddressBook database."""
    phone_lookup = {}
    email_lookup = {}

    # Try main AddressBook DB
    ab_paths = [ADDRESSBOOK_PATH]

    # Also check Sources subdirectories
    sources_dir = ADDRESSBOOK_PATH.parent / "Sources"
    if sources_dir.exists():
        for source in sources_dir.iterdir():
            candidate = source / "AddressBook-v22.abcddb"
            if candidate.exists():
                ab_paths.append(candidate)

    for ab_path in ab_paths:
        if not ab_path.exists():
            continue
        try:
            conn = sqlite3.connect(f"file:{ab_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            # Get phone numbers
            try:
                cursor.execute("""
                    SELECT r.ZFIRSTNAME, r.ZLASTNAME, r.ZNICKNAME, r.ZORGANIZATION,
                           p.ZFULLNUMBER
                    FROM ZABCDRECORD r
                    JOIN ZABCDPHONENUMBER p ON p.ZOWNER = r.Z_PK
                    WHERE p.ZFULLNUMBER IS NOT NULL
                """)
                for row in cursor.fetchall():
                    name = _format_contact_name(row["ZFIRSTNAME"], row["ZLASTNAME"],
                                                row["ZNICKNAME"], row["ZORGANIZATION"])
                    if name and row["ZFULLNUMBER"]:
                        normalized = normalize_phone(row["ZFULLNUMBER"])
                        if normalized:
                            phone_lookup[normalized] = name
            except sqlite3.OperationalError:
                pass

            # Get email addresses
            try:
                cursor.execute("""
                    SELECT r.ZFIRSTNAME, r.ZLASTNAME, r.ZNICKNAME, r.ZORGANIZATION,
                           e.ZADDRESS
                    FROM ZABCDRECORD r
                    JOIN ZABCDEMAILADDRESS e ON e.ZOWNER = r.Z_PK
                    WHERE e.ZADDRESS IS NOT NULL
                """)
                for row in cursor.fetchall():
                    name = _format_contact_name(row["ZFIRSTNAME"], row["ZLASTNAME"],
                                                row["ZNICKNAME"], row["ZORGANIZATION"])
                    if name and row["ZADDRESS"]:
                        email_lookup[row["ZADDRESS"].lower()] = name
            except sqlite3.OperationalError:
                pass

            conn.close()
        except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
            # Can't read AddressBook — gracefully degrade
            continue

    return phone_lookup, email_lookup


def normalize_phone(number):
    """Normalize phone number to last 10 digits for matching."""
    digits = re.sub(r'\D', '', number)
    if len(digits) >= 10:
        return digits[-10:]
    return digits if digits else None


def _format_contact_name(first, last, nickname, org):
    """Build display name from contact record fields."""
    parts = []
    if first:
        parts.append(first)
    if last:
        parts.append(last)
    if parts:
        return " ".join(parts)
    if nickname:
        return nickname
    if org:
        return org
    return None


def resolve_handle(handle, phone_lookup, email_lookup):
    """Resolve a handle (phone/email) to a contact name."""
    if not handle:
        return None

    # Try email lookup
    if "@" in handle:
        return email_lookup.get(handle.lower())

    # Try phone lookup
    normalized = normalize_phone(handle)
    if normalized:
        return phone_lookup.get(normalized)

    return None


# --- AttributedBody Extraction ---

def extract_text_from_attributed_body(blob):
    """
    Extract text from NSAttributedString binary blob (attributedBody column).
    Port of Trinity's imessage.ts extraction logic.
    """
    if not blob:
        return None

    try:
        # Strategy 1: Find NSString marker, then look for text
        text = _extract_nsstring_method(blob)
        if text:
            return text

        # Strategy 2: Find longest readable text segment
        text = _extract_longest_readable(blob)
        if text:
            return text

        # Strategy 3: Try UTF-16LE decode
        text = _extract_utf16le(blob)
        if text:
            return text

    except Exception:
        pass

    return None


def _extract_nsstring_method(blob):
    """Find NSString marker, scan for '+' marker, read length + text."""
    # Look for NSString marker
    marker = b"NSString"
    idx = blob.find(marker)
    if idx == -1:
        # Also try NSMutableString
        marker = b"NSMutableString"
        idx = blob.find(marker)
    if idx == -1:
        return None

    # Scan forward for 0x2b ('+') marker after NSString
    search_start = idx + len(marker)
    search_end = min(search_start + 100, len(blob))

    for i in range(search_start, search_end):
        if blob[i] == 0x2b:  # '+' marker
            # Next byte(s) should be the length
            if i + 1 >= len(blob):
                continue

            length_byte = blob[i + 1]

            # Check if length uses multi-byte encoding
            if length_byte == 0x81 and i + 2 < len(blob):
                # Two-byte length
                length = blob[i + 2]
                text_start = i + 3
            elif length_byte == 0x82 and i + 3 < len(blob):
                # Three-byte length (big-endian)
                length = (blob[i + 2] << 8) | blob[i + 3]
                text_start = i + 4
            elif length_byte < 0x80:
                length = length_byte
                text_start = i + 2
            else:
                continue

            if text_start + length > len(blob):
                continue

            try:
                text = blob[text_start:text_start + length].decode("utf-8")
                # Validate it looks like real text
                if text and len(text.strip()) > 0:
                    return text.strip()
            except UnicodeDecodeError:
                continue

    return None


def _extract_longest_readable(blob):
    """Find the longest readable ASCII/UTF-8 segment in the blob."""
    best = ""
    current = bytearray()

    for byte in blob:
        if 32 <= byte < 127 or byte in (10, 13, 9):  # printable + whitespace
            current.append(byte)
        else:
            if len(current) > len(best):
                candidate = current.decode("ascii", errors="ignore").strip()
                # Filter out metadata-looking strings
                if (candidate and len(candidate) > 5 and
                        not candidate.startswith("NS") and
                        not candidate.startswith("bplist")):
                    best = candidate
            current = bytearray()

    # Check final segment
    if len(current) > len(best):
        candidate = current.decode("ascii", errors="ignore").strip()
        if (candidate and len(candidate) > 5 and
                not candidate.startswith("NS") and
                not candidate.startswith("bplist")):
            best = candidate

    return best if best else None


def _extract_utf16le(blob):
    """Try to decode as UTF-16LE and extract meaningful text."""
    try:
        text = blob.decode("utf-16-le", errors="ignore")
        # Find longest non-null segment
        segments = [s.strip() for s in text.split("\x00") if s.strip()]
        if segments:
            longest = max(segments, key=len)
            if len(longest) > 3:
                return longest
    except Exception:
        pass
    return None


# --- Apple Timestamp Conversion ---

def apple_timestamp_to_iso(ts):
    """Convert Apple nanosecond timestamp to ISO 8601 string."""
    if ts is None or ts == 0:
        return None
    try:
        seconds = ts / 1_000_000_000
        dt = APPLE_EPOCH + timedelta(seconds=seconds)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


# --- Mirror DB Setup ---

def init_mirror_db():
    """Initialize the local mirror database."""
    MIRROR_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(MIRROR_DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY,
            chat_id TEXT,
            chat_name TEXT,
            handle TEXT,
            contact_name TEXT,
            text TEXT,
            is_from_me INTEGER,
            service TEXT,
            timestamp TEXT,
            apple_timestamp INTEGER
        );

        CREATE TABLE IF NOT EXISTS chats (
            chat_id TEXT PRIMARY KEY,
            display_name TEXT,
            last_message_at TEXT,
            message_count INTEGER,
            style INTEGER
        );

        CREATE TABLE IF NOT EXISTS contacts (
            handle TEXT PRIMARY KEY,
            display_name TEXT,
            message_count INTEGER,
            last_message_at TEXT
        );

        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(timestamp);
        CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages(chat_id);
        CREATE INDEX IF NOT EXISTS idx_messages_handle ON messages(handle);
    """)

    # Create FTS5 table if not exists
    try:
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
            USING fts5(text, content='messages', content_rowid='id')
        """)
    except sqlite3.OperationalError:
        pass

    conn.execute(
        "INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    conn.commit()
    return conn


# --- Import Command ---

def cmd_import(args):
    """Import messages from chat.db into local mirror."""
    since_ts = parse_since_to_apple_timestamp(getattr(args, "since", None))
    incremental = bool(getattr(args, "incremental", False))

    if not CHAT_DB_PATH.exists():
        print(f"Error: iMessage database not found at {CHAT_DB_PATH}")
        print("Make sure iMessage is set up on this Mac.")
        sys.exit(1)

    # Try to open chat.db
    try:
        src = sqlite3.connect(f"file:{CHAT_DB_PATH}?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
        # Test that we can actually query
        src.execute("SELECT 1 FROM message LIMIT 1")
    except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
        if "unable to open" in str(e).lower() or "authorization denied" in str(e).lower() or "authorization" in str(e).lower():
            print("Error: Cannot access iMessage database.")
            print("Full Disk Access is required for Terminal/Python.")
            print("")
            print("To fix:")
            print("  1. Open System Settings → Privacy & Security → Full Disk Access")
            print("  2. Enable access for Terminal (or your terminal app)")
            print("  3. Restart Terminal and try again")
            sys.exit(1)
        raise

    # Load contacts
    print("Loading contacts...")
    phone_lookup, email_lookup = load_contacts()
    contact_count = len(phone_lookup) + len(email_lookup)
    print(f"  Loaded {contact_count} contact entries")
    chat_participants = load_chat_participant_names(src, phone_lookup, email_lookup)

    # Initialize mirror DB
    dst = init_mirror_db()

    if incremental:
        latest = dst.execute("SELECT MAX(apple_timestamp) FROM messages").fetchone()[0]
        if latest is not None:
            since_ts = max(since_ts or 0, int(latest))
    else:
        # Clear existing data for fresh import
        dst.executescript("""
            DELETE FROM messages;
            DELETE FROM chats;
            DELETE FROM contacts;
        """)

        # Rebuild FTS
        try:
            dst.execute("DELETE FROM messages_fts")
        except sqlite3.OperationalError:
            pass

    print("Importing messages...")
    if since_ts:
        print(f"  Since Apple timestamp: {since_ts}")
    if incremental:
        print("  Mode: incremental")

    where = ""
    params = []
    if since_ts:
        where = "WHERE m.date > ?"
        params.append(since_ts)

    # Query messages from chat.db
    cursor = src.execute(f"""
        SELECT
            m.ROWID as msg_id,
            m.text as text,
            m.attributedBody as attributed_body,
            m.is_from_me,
            m.date as apple_date,
            m.service,
            h.id as handle_id,
            c.chat_identifier,
            c.display_name as chat_display_name,
            c.style as chat_style
        FROM message m
        LEFT JOIN handle h ON m.handle_id = h.ROWID
        LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
        LEFT JOIN chat c ON cmj.chat_id = c.ROWID
        {where}
        ORDER BY m.date ASC
    """, params)

    msg_count = 0
    batch = []
    batch_size = 5000

    for row in cursor:
        record = normalize_message_row(row, phone_lookup, email_lookup, chat_participants)
        if not record:
            continue
        batch.append(record)
        msg_count += 1

        if len(batch) >= batch_size:
            _flush_batch(dst, batch)
            batch = []
            print(f"  Imported {msg_count:,} messages...", end="\r")

    # Flush remaining
    if batch:
        _flush_batch(dst, batch)

    print(f"  Imported {msg_count:,} messages total    ")

    print("Rebuilding summaries...")
    rebuild_summaries(dst, src)

    # Rebuild FTS index
    print("Building search index...")
    dst.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")

    stats = {
        "messages_imported": msg_count,
        "chats": dst.execute("SELECT COUNT(*) FROM chats").fetchone()[0],
        "contacts": dst.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
        "database": str(MIRROR_DB_PATH),
        "incremental": incremental,
        "since": getattr(args, "since", None),
    }

    dst.commit()
    dst.close()
    src.close()

    if getattr(args, "json", False):
        emit_json(stats)
        return

    print(f"\nDone!")
    print(f"  Messages imported: {msg_count:,}")
    print(f"  Chats:             {stats['chats']:,}")
    print(f"  Contacts:          {stats['contacts']:,}")
    print(f"  Database:          {MIRROR_DB_PATH}")


def load_chat_participant_names(src, phone_lookup, email_lookup, max_names=4):
    """Best-effort group chat names from chat_handle_join participants."""
    try:
        rows = src.execute("""
            SELECT c.chat_identifier, h.id as handle_id
            FROM chat c
            JOIN chat_handle_join chj ON chj.chat_id = c.ROWID
            JOIN handle h ON h.ROWID = chj.handle_id
            ORDER BY c.chat_identifier, h.id
        """).fetchall()
    except sqlite3.Error:
        return {}

    grouped = {}
    for row in rows:
        chat_id = row["chat_identifier"] or ""
        handle = row["handle_id"] or ""
        name = resolve_handle(handle, phone_lookup, email_lookup) or handle
        if chat_id and name:
            grouped.setdefault(chat_id, []).append(name)

    out = {}
    for chat_id, names in grouped.items():
        unique = []
        seen = set()
        for name in names:
            if name not in seen:
                unique.append(name)
                seen.add(name)
        shown = unique[:max_names]
        extra = len(unique) - len(shown)
        label = ", ".join(shown)
        if extra > 0:
            label += f" +{extra}"
        if label:
            out[chat_id] = label
    return out


def normalize_message_row(row, phone_lookup, email_lookup, chat_participants=None):
    """Convert a source chat.db row into a mirror DB tuple."""
    text = row["text"]
    if not text and row["attributed_body"]:
        text = extract_text_from_attributed_body(row["attributed_body"])

    if not text:
        return None

    timestamp = apple_timestamp_to_iso(row["apple_date"])
    if not timestamp:
        return None

    handle = row["handle_id"] or ""
    contact_name = resolve_handle(handle, phone_lookup, email_lookup)

    chat_id = row["chat_identifier"] or ""
    chat_style = row["chat_style"]
    chat_display_name = row["chat_display_name"] or ""
    if not chat_display_name and chat_style == STYLE_GROUP and chat_participants:
        chat_display_name = chat_participants.get(chat_id, "")
    if not chat_display_name and chat_style == STYLE_INDIVIDUAL:
        chat_display_name = contact_name or handle
    chat_name = chat_display_name or chat_id

    return (
        row["msg_id"], chat_id, chat_name, handle, contact_name or "",
        text, row["is_from_me"], row["service"] or "", timestamp, row["apple_date"]
    )


def rebuild_summaries(conn, source_conn=None):
    """Rebuild chats and contacts summary tables from messages.

    If source_conn is supplied, refresh chat style/display metadata from chat.db.
    """
    conn.executescript("""
        DELETE FROM chats;
        DELETE FROM contacts;

        INSERT OR REPLACE INTO chats (chat_id, display_name, last_message_at, message_count, style)
        SELECT chat_id, COALESCE(NULLIF(MAX(chat_name), ''), chat_id), MAX(timestamp), COUNT(*), NULL
        FROM messages
        WHERE chat_id IS NOT NULL AND chat_id != ''
        GROUP BY chat_id;

        INSERT OR REPLACE INTO contacts (handle, display_name, message_count, last_message_at)
        SELECT handle, COALESCE(NULLIF(MAX(contact_name), ''), handle), COUNT(*), MAX(timestamp)
        FROM messages
        WHERE handle IS NOT NULL AND handle != ''
        GROUP BY handle;
    """)

    if source_conn is not None:
        try:
            for row in source_conn.execute("SELECT chat_identifier, display_name, style FROM chat"):
                conn.execute(
                    """
                    UPDATE chats
                    SET style = ?, display_name = COALESCE(NULLIF(?, ''), display_name)
                    WHERE chat_id = ?
                    """,
                    (row["style"], row["display_name"] or "", row["chat_identifier"]),
                )
        except sqlite3.Error:
            pass


def _flush_batch(conn, batch):
    """Insert a batch of messages into the mirror DB."""
    conn.executemany("""
        INSERT OR REPLACE INTO messages
        (id, chat_id, chat_name, handle, contact_name, text, is_from_me, service, timestamp, apple_timestamp)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, batch)

    # Also insert into FTS
    fts_batch = [(row[0], row[5]) for row in batch if row[5]]  # (id, text)
    conn.executemany("""
        INSERT OR REPLACE INTO messages_fts(rowid, text) VALUES (?, ?)
    """, fts_batch)


# --- Chats Command ---

def cmd_chats(args):
    """List chats sorted by most recent activity."""
    conn = _open_mirror()
    limit = args.limit or 25

    rows = conn.execute("""
        SELECT chat_id, display_name, message_count, last_message_at, style
        FROM chats
        ORDER BY last_message_at DESC
        LIMIT ?
    """, (limit,)).fetchall()

    if getattr(args, "json", False):
        emit_json(maybe_rows_json(rows, getattr(args, "redact", False)))
        conn.close()
        return

    if not rows:
        print("No chats found. Run 'imcrawl import' first.")
        conn.close()
        return

    print(f"{'Chat':<40} {'Messages':>8} {'Last Activity':<20} {'Type':<6}")
    print("-" * 78)

    for row in rows:
        name = (row["display_name"] or row["chat_id"])[:39]
        chat_type = "Group" if row["style"] == STYLE_GROUP else "DM"
        last = row["last_message_at"] or ""
        print(f"{name:<40} {row['message_count']:>8} {last:<20} {chat_type:<6}")

    conn.close()


# --- Messages Command ---

def cmd_messages(args):
    """Show messages with optional filters."""
    conn = _open_mirror()
    limit = args.limit or 50

    conditions = []
    params = []

    if args.after:
        conditions.append("timestamp >= ?")
        params.append(args.after)

    if args.before:
        conditions.append("timestamp <= ?")
        params.append(args.before + " 23:59:59")

    if args.contact:
        conditions.append("(contact_name LIKE ? OR handle LIKE ?)")
        params.extend([f"%{args.contact}%", f"%{args.contact}%"])

    if args.chat:
        conditions.append("(chat_name LIKE ? OR chat_id LIKE ?)")
        params.extend([f"%{args.chat}%", f"%{args.chat}%"])

    where = ""
    if conditions:
        where = "WHERE " + " AND ".join(conditions)

    query = f"""
        SELECT timestamp, chat_name, contact_name, handle, text, is_from_me, service
        FROM messages
        {where}
        ORDER BY timestamp DESC
        LIMIT ?
    """
    params.append(limit)

    rows = conn.execute(query, params).fetchall()

    if getattr(args, "json", False):
        emit_json(maybe_rows_json(rows, getattr(args, "redact", False)))
        conn.close()
        return

    if not rows:
        print("No messages found.")
        conn.close()
        return

    for row in reversed(rows):
        print_message_row(row, getattr(args, "redact", False))

    conn.close()


# --- Search Command ---

def cmd_search(args):
    """Full-text search across messages."""
    if not args.query:
        print("Usage: imcrawl search <query> [--limit N]")
        sys.exit(1)

    conn = _open_mirror()
    limit = args.limit or 25

    rows = conn.execute("""
        SELECT m.timestamp, m.chat_name, m.contact_name, m.handle, m.text, m.is_from_me, m.service
        FROM messages_fts fts
        JOIN messages m ON m.id = fts.rowid
        WHERE messages_fts MATCH ?
        ORDER BY m.timestamp DESC
        LIMIT ?
    """, (args.query, limit)).fetchall()

    if getattr(args, "json", False):
        emit_json(maybe_rows_json(rows, getattr(args, "redact", False)))
        conn.close()
        return

    if not rows:
        print(f"No messages matching '{args.query}'.")
        conn.close()
        return

    print(f"Found {len(rows)} result(s) for '{args.query}':\n")

    for row in reversed(rows):
        print_message_row(row, getattr(args, "redact", False))

    conn.close()


# --- Contacts Command ---

def cmd_contacts(args):
    """List contacts with message counts."""
    conn = _open_mirror()
    limit = args.limit or 25

    rows = conn.execute("""
        SELECT handle, display_name, message_count, last_message_at
        FROM contacts
        ORDER BY message_count DESC
        LIMIT ?
    """, (limit,)).fetchall()

    if getattr(args, "json", False):
        emit_json(maybe_rows_json(rows, getattr(args, "redact", False)))
        conn.close()
        return

    if not rows:
        print("No contacts found. Run 'imcrawl import' first.")
        conn.close()
        return

    print(f"{'Contact':<30} {'Handle':<30} {'Messages':>8} {'Last Message':<20}")
    print("-" * 92)

    for row in rows:
        name = (row["display_name"] or "")[:29]
        handle = (row["handle"] or "")[:29]
        last = row["last_message_at"] or ""
        print(f"{name:<30} {handle:<30} {row['message_count']:>8} {last:<20}")

    conn.close()


def print_message_row(row, redact=False):
    ts = row["timestamp"] or ""
    chat = row["chat_name"] or ""
    sender = row["contact_name"] or row["handle"] or ""
    if row["is_from_me"]:
        sender = "Me"
    text = row["text"] or ""
    if redact:
        chat = "[chat]" if chat else chat
        sender = "Me" if row["is_from_me"] else "[contact]"
        text = redact_text(text)

    print(f"[{ts}] {chat} / {sender}")
    print(f"{text}")
    print()



# --- Export Command ---

def cmd_export(args):
    """Export messages as JSON/JSONL for downstream local tools."""
    conn = _open_mirror()
    conditions = []
    params = []
    if args.after:
        conditions.append("timestamp >= ?")
        params.append(args.after)
    if args.before:
        conditions.append("timestamp <= ?")
        params.append(args.before + " 23:59:59")
    if args.contact:
        conditions.append("(contact_name LIKE ? OR handle LIKE ?)")
        params.extend([f"%{args.contact}%", f"%{args.contact}%"])
    if args.chat:
        conditions.append("(chat_name LIKE ? OR chat_id LIKE ?)")
        params.extend([f"%{args.chat}%", f"%{args.chat}%"])
    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    limit = ""
    if args.limit:
        limit = "LIMIT ?"
        params.append(args.limit)
    rows = conn.execute(f"""
        SELECT id, timestamp, chat_id, chat_name, contact_name, handle, text, is_from_me, service
        FROM messages
        {where}
        ORDER BY timestamp ASC
        {limit}
    """, params).fetchall()
    data = maybe_rows_json(rows, args.redact)
    if args.format == "jsonl":
        for row in data:
            print(json.dumps(row, ensure_ascii=False, default=str))
    else:
        emit_json(data)
    conn.close()

# --- SQL Command ---

def cmd_sql(args):
    """Run raw SQL query against the mirror database."""
    if not args.query:
        print("Usage: imcrawl sql <query>")
        sys.exit(1)

    conn = _open_mirror()

    try:
        cursor = conn.execute(args.query)
        rows = cursor.fetchall()

        if not rows:
            print("(no results)")
            return

        # Print column headers
        cols = [desc[0] for desc in cursor.description]
        print("\t".join(cols))
        print("-" * (len("\t".join(cols)) + 10))

        for row in rows:
            print("\t".join(str(v) if v is not None else "" for v in row))

    except sqlite3.Error as e:
        print(f"SQL Error: {e}")
        sys.exit(1)

    conn.close()


# --- Stats Command ---

def cmd_stats(args):
    """Show import stats."""
    stats = collect_stats()
    if getattr(args, "json", False):
        emit_json(stats)
        return

    print("Source Database:")
    print(f"  Path: {stats['source']['path']}")
    print(f"  Status: {stats['source']['status']}")
    if stats["source"].get("message_count") is not None:
        print(f"  Messages in chat.db: {stats['source']['message_count']:,}")
    if stats["source"].get("error"):
        print(f"  Error: {stats['source']['error']}")

    print()
    print("Mirror Database:")
    print(f"  Path: {stats['mirror']['path']}")
    print(f"  Status: {stats['mirror']['status']}")
    if stats["mirror"].get("message_count") is not None:
        print(f"  Messages:  {stats['mirror']['message_count']:,}")
        print(f"  Chats:     {stats['mirror']['chat_count']:,}")
        print(f"  Contacts:  {stats['mirror']['contact_count']:,}")
        if stats["mirror"].get("earliest"):
            print(f"  Earliest:  {stats['mirror']['earliest']}")
            print(f"  Latest:    {stats['mirror']['latest']}")
    if stats["mirror"].get("error"):
        print(f"  Error: {stats['mirror']['error']}")

    print()
    print("AddressBook:")
    print(f"  Path: {stats['addressbook']['path']}")
    print(f"  Status: {stats['addressbook']['status']}")


def collect_stats():
    stats = {
        "source": {"path": str(CHAT_DB_PATH), "status": "Not found"},
        "mirror": {"path": str(MIRROR_DB_PATH), "status": "Not yet created"},
        "addressbook": {"path": str(ADDRESSBOOK_PATH), "status": "Found" if ADDRESSBOOK_PATH.exists() else "Not found"},
    }

    if CHAT_DB_PATH.exists():
        stats["source"]["status"] = "Found"
        try:
            src = sqlite3.connect(f"file:{CHAT_DB_PATH}?mode=ro", uri=True)
            stats["source"]["message_count"] = src.execute("SELECT COUNT(*) FROM message").fetchone()[0]
            src.close()
        except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
            stats["source"]["status"] = "Cannot access"
            stats["source"]["error"] = str(e)

    if MIRROR_DB_PATH.exists():
        stats["mirror"]["status"] = "Found"
        try:
            conn = sqlite3.connect(str(MIRROR_DB_PATH))
            conn.row_factory = sqlite3.Row
            stats["mirror"]["message_count"] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            stats["mirror"]["chat_count"] = conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
            stats["mirror"]["contact_count"] = conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
            try:
                stats["mirror"]["schema_version"] = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0]
            except Exception:
                stats["mirror"]["schema_version"] = None
            date_range = conn.execute("""
                SELECT MIN(timestamp) as earliest, MAX(timestamp) as latest
                FROM messages
            """).fetchone()
            stats["mirror"]["earliest"] = date_range["earliest"] if date_range else None
            stats["mirror"]["latest"] = date_range["latest"] if date_range else None
            conn.close()
        except sqlite3.Error as e:
            stats["mirror"]["status"] = "Cannot read"
            stats["mirror"]["error"] = str(e)

    return stats


# --- Doctor Command ---

def cmd_doctor(args):
    """Check whether imcrawl can run on this machine."""
    checks = []

    checks.append({
        "name": "macos_messages_path",
        "ok": CHAT_DB_PATH.exists(),
        "path": str(CHAT_DB_PATH),
        "message": "Messages database found" if CHAT_DB_PATH.exists() else "Messages database not found",
    })

    source_ok = False
    source_error = None
    if CHAT_DB_PATH.exists():
        try:
            src = sqlite3.connect(f"file:{CHAT_DB_PATH}?mode=ro", uri=True)
            src.execute("SELECT 1 FROM message LIMIT 1")
            src.close()
            source_ok = True
        except sqlite3.Error as e:
            source_error = str(e)
    checks.append({
        "name": "messages_read_access",
        "ok": source_ok,
        "message": "Can read Messages DB" if source_ok else "Cannot read Messages DB; Full Disk Access may be required",
        "error": source_error,
    })

    checks.append({
        "name": "sqlite_fts5",
        "ok": has_fts5(),
        "message": "SQLite FTS5 available" if has_fts5() else "SQLite FTS5 not available",
    })

    try:
        MIRROR_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        test_path = MIRROR_DB_PATH.parent / ".imcrawl-write-test"
        test_path.write_text("ok")
        test_path.unlink()
        mirror_writable = True
        mirror_error = None
    except OSError as e:
        mirror_writable = False
        mirror_error = str(e)
    checks.append({
        "name": "mirror_dir_writable",
        "ok": mirror_writable,
        "path": str(MIRROR_DB_PATH.parent),
        "message": "Mirror directory writable" if mirror_writable else "Mirror directory not writable",
        "error": mirror_error,
    })

    checks.append({
        "name": "addressbook_path",
        "ok": ADDRESSBOOK_PATH.exists(),
        "path": str(ADDRESSBOOK_PATH),
        "message": "AddressBook found" if ADDRESSBOOK_PATH.exists() else "AddressBook not found; raw handles will be used",
    })

    ok = all(c["ok"] for c in checks if c["name"] != "addressbook_path")
    result = {"ok": ok, "checks": checks}

    if getattr(args, "json", False):
        emit_json(result)
    else:
        print("imcrawl doctor")
        for c in checks:
            mark = "✓" if c["ok"] else "✗"
            print(f"{mark} {c['name']}: {c['message']}")
            if c.get("path"):
                print(f"  {c['path']}")
            if c.get("error"):
                print(f"  Error: {c['error']}")
    if not ok:
        sys.exit(1)


# --- Helpers ---

def _open_mirror():
    """Open the mirror database for reading."""
    if not MIRROR_DB_PATH.exists():
        print(f"Error: Mirror database not found at {MIRROR_DB_PATH}")
        print("Run 'imcrawl import' first.")
        sys.exit(1)

    conn = sqlite3.connect(str(MIRROR_DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


# --- CLI ---

def main():
    parser = argparse.ArgumentParser(
        prog="imcrawl",
        description="Local-first iMessage mirror — read, search, and analyze your own Messages database"
    )
    parser.add_argument("--db", help="Mirror database path (default: ~/.imcrawl/imcrawl.db or IMCRAWL_DB)")
    parser.add_argument("--chat-db", help="Source Messages chat.db path (default: ~/Library/Messages/chat.db or IMCRAWL_CHAT_DB)")
    parser.add_argument("--addressbook-db", help="AddressBook database path (default: macOS AddressBook or IMCRAWL_ADDRESSBOOK_DB)")
    subparsers = parser.add_subparsers(dest="command")

    # import
    p_import = subparsers.add_parser("import", help="Import from chat.db → local mirror DB")
    p_import.add_argument("--since", help="Only import messages after YYYY-MM-DD or duration like 90d")
    p_import.add_argument("--incremental", action="store_true", help="Only import messages newer than the mirror's latest message")
    p_import.add_argument("--json", action="store_true", help="Output import stats as JSON")

    # chats
    p_chats = subparsers.add_parser("chats", help="List chats sorted by most recent activity")
    p_chats.add_argument("--limit", type=int, default=25, help="Number of chats to show")
    p_chats.add_argument("--json", action="store_true", help="Output JSON")
    p_chats.add_argument("--redact", action="store_true", help="Redact chat names in output")

    # messages
    p_messages = subparsers.add_parser("messages", help="Show messages")
    p_messages.add_argument("--after", help="Only messages after this date (YYYY-MM-DD)")
    p_messages.add_argument("--before", help="Only messages before this date (YYYY-MM-DD)")
    p_messages.add_argument("--limit", type=int, default=50, help="Number of messages to show")
    p_messages.add_argument("--contact", help="Filter by contact name or handle")
    p_messages.add_argument("--chat", help="Filter by chat name or identifier")
    p_messages.add_argument("--json", action="store_true", help="Output JSON")
    p_messages.add_argument("--redact", action="store_true", help="Redact names, handles, phones, and emails in output")

    # search
    p_search = subparsers.add_parser("search", help="Full-text search messages")
    p_search.add_argument("query", nargs="?", help="Search query")
    p_search.add_argument("--limit", type=int, default=25, help="Max results")
    p_search.add_argument("--json", action="store_true", help="Output JSON")
    p_search.add_argument("--redact", action="store_true", help="Redact names, handles, phones, and emails in output")

    # contacts
    p_contacts = subparsers.add_parser("contacts", help="List contacts with message counts")
    p_contacts.add_argument("--limit", type=int, default=25, help="Number of contacts to show")
    p_contacts.add_argument("--json", action="store_true", help="Output JSON")
    p_contacts.add_argument("--redact", action="store_true", help="Redact names and handles in output")

    # export
    p_export = subparsers.add_parser("export", help="Export messages as JSON/JSONL")
    p_export.add_argument("--after", help="Only messages after this date (YYYY-MM-DD)")
    p_export.add_argument("--before", help="Only messages before this date (YYYY-MM-DD)")
    p_export.add_argument("--limit", type=int, help="Maximum messages to export")
    p_export.add_argument("--contact", help="Filter by contact name or handle")
    p_export.add_argument("--chat", help="Filter by chat name or identifier")
    p_export.add_argument("--format", choices=["json", "jsonl"], default="jsonl", help="Export format")
    p_export.add_argument("--redact", action="store_true", help="Redact names, handles, phones, and emails")

    # sql
    p_sql = subparsers.add_parser("sql", help="Raw SQL query against local DB")
    p_sql.add_argument("query", nargs="?", help="SQL query")

    # stats
    p_stats = subparsers.add_parser("stats", help="Show import stats")
    p_stats.add_argument("--json", action="store_true", help="Output JSON")

    # doctor
    p_doctor = subparsers.add_parser("doctor", help="Check paths, permissions, and SQLite capabilities")
    p_doctor.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args()
    configure_paths(args)

    if not args.command:
        parser.print_help()
        sys.exit(0)

    commands = {
        "import": cmd_import,
        "chats": cmd_chats,
        "messages": cmd_messages,
        "search": cmd_search,
        "contacts": cmd_contacts,
        "export": cmd_export,
        "sql": cmd_sql,
        "stats": cmd_stats,
        "doctor": cmd_doctor,
    }

    cmd_func = commands.get(args.command)
    if cmd_func:
        cmd_func(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
