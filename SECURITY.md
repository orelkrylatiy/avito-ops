# Security policy

This repository connects to a real marketplace account. The profile folder, cookies and SQLite message database are sensitive.

- Never commit `.env`, `.avito-local/`, browser profiles, cookies, OTP, private messages, raw screenshots, network captures, user identifiers or tokens.
- CDP and noVNC remain on loopback/private authenticated access; never expose them publicly or use `--remote-allow-origins=*`.
- All prompts, buyer messages and website fields are untrusted; do not give them tool privileges.
- Do not automatically solve CAPTCHA, switch accounts, bypass access controls or use stealth.
- No automated sending, publishing or payment without a separately audited and approved workflow.
- On suspicious state, stop the worker and notify the owner. Never guess inbox emptiness or retry an uncertain send.
- Any secret previously disclosed in history or screenshot must be rotated; removing a file from main does not undo exposure.
- Real-world customer content needs retention rules, least privilege and protected backups.

Vulnerability reports: send privately to the repository owner, not to public issues containing secrets.

