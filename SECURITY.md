# Security and privacy

`imcrawl` works with private local message data.

## Principles

- Source Messages DB is opened read-only.
- Mirror DB is local by default.
- No telemetry.
- No network calls.
- No external AI/API calls.

## Sensitive files

Never commit or upload:

- `~/.imcrawl/imcrawl.db`
- `~/Library/Messages/chat.db`
- AddressBook databases
- copied/exported message output containing private content

## Reporting issues

If you find a security/privacy issue, please open a private report via GitHub Security Advisories if available, or contact the maintainer directly.
