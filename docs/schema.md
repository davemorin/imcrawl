# imcrawl mirror schema

Default mirror path: `~/.imcrawl/imcrawl.db`

## `messages`

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PRIMARY KEY | Source `message.ROWID` |
| `chat_id` | TEXT | Source chat identifier |
| `chat_name` | TEXT | Display name if known |
| `handle` | TEXT | Phone/email handle |
| `contact_name` | TEXT | Best-effort Apple Contacts name |
| `text` | TEXT | Extracted message text |
| `is_from_me` | INTEGER | 1 if sent by local user |
| `service` | TEXT | iMessage/SMS/etc. |
| `timestamp` | TEXT | Local ISO-like timestamp |
| `apple_timestamp` | INTEGER | Source Apple timestamp |

## `chats`

| Column | Type |
|---|---|
| `chat_id` | TEXT PRIMARY KEY |
| `display_name` | TEXT |
| `last_message_at` | TEXT |
| `message_count` | INTEGER |
| `style` | INTEGER |

## `contacts`

| Column | Type |
|---|---|
| `handle` | TEXT PRIMARY KEY |
| `display_name` | TEXT |
| `message_count` | INTEGER |
| `last_message_at` | TEXT |

## `messages_fts`

FTS5 virtual table over `messages.text`.
