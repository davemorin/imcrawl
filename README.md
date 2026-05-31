# imcrawl

`imcrawl` is a local-first command-line tool that turns your macOS Messages database into a private, searchable SQLite mirror.

It reads `~/Library/Messages/chat.db` **read-only**, resolves names from Apple Contacts when possible, and writes to `~/.imcrawl/imcrawl.db` by default.

## Why

Apple Messages contains useful personal context, but the source database is private, brittle, and protected by macOS permissions. `imcrawl` gives you a safer working copy:

- read-only access to the source Messages database
- local SQLite mirror
- FTS5 full-text search
- contact name resolution from AddressBook
- no cloud service, no telemetry, no external API

## Install

From source:

```bash
git clone https://github.com/davemorin/imcrawl.git
cd imcrawl
python3 -m pip install -e .
```

Or run without installing:

```bash
python3 -m imcrawl --help
```

## macOS permissions

You will likely need Full Disk Access for your terminal app:

1. Open **System Settings → Privacy & Security → Full Disk Access**
2. Enable Terminal / iTerm / your shell host
3. Restart the terminal
4. Run `imcrawl doctor`

## Usage

```bash
# Check source + mirror status
imcrawl stats

# Diagnose paths, permissions, and SQLite support
imcrawl doctor

# Import Messages into local mirror
imcrawl import

# Import only recent history
imcrawl import --since 90d

# Incremental refresh after an initial import
imcrawl import --incremental

# List active chats
imcrawl chats --limit 25

# List contacts by message volume
imcrawl contacts --limit 25

# Search messages
imcrawl search "see you in Denver" --limit 10

# JSON for downstream tools
imcrawl search "Denver" --json
imcrawl contacts --json

# Redacted output for safer sharing/debugging
imcrawl search "Denver" --redact
imcrawl export --after 2026-01-01 --limit 100 --redact

# Show messages by contact/date
imcrawl messages --contact "Alice" --after 2026-01-01 --limit 20

# Query the mirror directly
imcrawl sql "SELECT display_name, message_count FROM contacts ORDER BY message_count DESC LIMIT 10;"
```

## Data locations

Defaults:

- Source Messages DB: `~/Library/Messages/chat.db`
- Source Contacts DB: `~/Library/Application Support/AddressBook/**/AddressBook-v22.abcddb`
- Mirror DB: `~/.imcrawl/imcrawl.db`

CLI flags:

```bash
imcrawl --chat-db /path/to/chat.db --db /path/to/imcrawl.db import
```

Environment overrides:

```bash
IMCRAWL_CHAT_DB=/path/to/chat.db \
IMCRAWL_ADDRESSBOOK_DB=/path/to/AddressBook-v22.abcddb \
IMCRAWL_DB=/path/to/imcrawl.db \
imcrawl import
```

## Mirror schema

Tables:

- `messages` — normalized message rows
- `chats` — chat summaries
- `contacts` — handle/contact summaries
- `messages_fts` — FTS5 index over message text
- `metadata` — schema metadata including `schema_version`

`imcrawl` intentionally keeps the schema simple so downstream tools can query it directly.

## Development

Run checks locally:

```bash
make check
python3 -m unittest discover -s tests -v
```

The test suite uses temporary SQLite databases and does **not** require access to your real Messages database.

## Privacy

`imcrawl` is local-only. It does not send data anywhere.

Still, the mirror database contains private message text. Treat `~/.imcrawl/imcrawl.db` like sensitive personal data:

- do not commit it
- do not upload it casually
- encrypt backups if you make them
- be careful when pasting search output into other tools

## Limitations

- macOS only
- iMessage schema can change across macOS releases
- message extraction from `attributedBody` is heuristic
- contact resolution is best-effort
- group chat naming is best-effort
- redaction is best-effort, not a formal anonymization guarantee

## Downstream use

`imcrawl` keeps the mirror schema intentionally simple so you can build your own local tools on top of it: search, analytics, backups, dashboards, automations, or personal AI workflows.

Use `--json` or `export --format jsonl` for programmatic access.

## License

MIT
