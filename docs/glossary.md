# Project glossary

Use these terms consistently in project discussions and deployment notes.

| Term | Meaning in this project |
|---|---|
| **Worker** | The single process that reads Avito through the owner's authenticated Chrome profile and stores verified state in SQLite. |
| **Listing route** | A verified Avito listing ID/title mapped to one private persona. A title alone is not enough when the match is ambiguous. |
| **Persona** | Private, approved facts and voice settings for one business/listing. Its `language` field controls customer-facing output. |
| **Subject language** | The language being taught or discussed in the ad. It does not choose the reply language. |
| **Reply language** | The language used in messages to customers. This deployment requires Russian (`language=ru`), including for Slovak lessons. |
| **Sales Playbook** | Private shared strategy input. The Sales Engine still decides whether a reply or follow-up is allowed. |
| **Monitor / watch mode** | Reads and stores verified Avito messages and sends Telegram alerts; it does not send Avito replies. |
| **Full / autonomous mode** | Monitor plus Sales Engine decisions, Russian-only generation checks, durable single-use outbox, and visible Avito sending. Telegram monitoring continues in this mode. |
| **Telegram subscriber** | A private Telegram chat that sent `/start`. Any person can opt in; `/stop` opts out. Notifications are sent only to active subscribers. |
| **Telegram acknowledgement** | A short bot reply to an incoming Telegram message. The bot does not retain the message text. |
| **Bootstrap** | Historical snapshot import used as context. It does not trigger replies or notifications for old messages. |
| **Verified new message** | A first-seen Avito event with stable message ID, direction, order and verified conversation context. Preview text is not a message. |
| **Unknown send outcome** | A send may have reached Avito but visible confirmation is missing. The worker never retries it automatically. |
| **Recon required** | Identity, page state or message evidence is incomplete or ambiguous. Processing stops until the browser state can be verified. |

## Operational shorthand

- “Check Telegram” means check bot polling, acknowledgements, active `/start` subscribers, notification outbox and delivery status without printing chat IDs or message bodies.
- “Everyone can get alerts” means any person can open the bot and send `/start`; it does not make buyer messages public.
- “Always Russian” means every generated reply and follow-up is checked before the send attempt. A failed language check blocks sending.
- “Full mode” means one Worker owns the Chrome profile and database; do not start a second Worker against either one.
