# Contributing to imcrawl

Thanks for helping improve `imcrawl`.

## Ground rules

`imcrawl` touches private local message data. Please keep changes local-first and privacy-preserving:

- no telemetry
- no network calls
- no external AI/API calls
- source `chat.db` must remain read-only
- tests must not require a real Messages database

## Development

```bash
python3 -m pip install -e .
make check
python3 -m unittest discover -s tests -v
```

## Testing with fixtures

Use synthetic SQLite fixtures in `tests/`. Do not commit real `chat.db`, AddressBook databases, or output containing private messages.

## Pull requests

Good PRs include:

- a short explanation of the change
- tests for new behavior
- notes on privacy/security implications
- before/after CLI output when useful
