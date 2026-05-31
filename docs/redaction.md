# Redaction

`imcrawl` includes basic redaction for safer sharing/debugging.

```bash
imcrawl search "Denver" --redact
imcrawl search "Denver" --json --redact
imcrawl export --after 2026-01-01 --limit 100 --redact
```

Redaction replaces:

- contact names → `[contact]`
- chat names → `[chat]`
- phone-like handles/text → `[phone]`
- email-like handles/text → `[email]`

This is best-effort, not a formal anonymization guarantee. Review output before sharing.
