# Security Policy

WireMend handles API contracts, source context, runtime evidence, and optional
GitHub publication. Please treat reports that include credentials, private API
payloads, customer data, or repository internals with care.

## Reporting a Vulnerability

Please open a GitHub issue only for non-sensitive security hardening requests.

For anything that includes secrets, private runtime payloads, tokens, or
vulnerable repository details, do not post the data publicly. Instead, open a
minimal issue that says you have a sensitive report and include only a safe
high-level description.

## Sensitive Data Guidelines

- Do not include API keys, tokens, cookies, or authorization headers.
- Do not include raw production request or response bodies.
- Prefer minimal local reproductions or sanitized fixtures.
- Redact provider account IDs, customer identifiers, and internal URLs.
- Include the WireMend version, Python version, operating system, and exact safe
  command shape when possible.

## Security Design Notes

- Runtime capture is opt-in.
- WireMend has no raw runtime capture mode.
- Credentials and secret-like fields are redacted before persistence.
- Replay does not reuse captured credentials.
- Remote replay requires explicit host allowlisting.
- PR publication requires explicit user flags and GitHub credentials.
- WireMend does not auto-merge, auto-deploy, or submit changes to production.
