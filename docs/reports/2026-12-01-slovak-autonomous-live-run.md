# Slovak autonomous live run — 2026-12-01

## Observed state

- The live `sk` policy was missing from Humanizer's default registry, so unknown language codes fell back to the generic Russian instruction. Added an explicit Slovak-only policy. The send guard also rejects Cyrillic, Czech-specific characters, and Latin output without Slovak-specific markers.
- After a fresh read-only scan, all 16 verified routed chats had an outgoing latest message; there were 0 new inbound messages and 0 due follow-ups. The autonomous service was enabled and its first post-fix cycle completed with 16 chats, 0 replies, 0 follow-ups, 16 skipped, and 0 errors. It remains active for future eligible messages.

- The owner-authenticated Work Chrome session matched the configured Avito account and opened the messenger inbox.
- A live scan capped at the first 50 inbox rows found all 17 exact enabled listing routes. Sixteen passed identity, direction, timestamp, ordering, and bounded-window checks. One remains blocked because its recent window contains an unsupported/deleted event; no data from that conversation is sent to generation.
- The durable autonomous outbox records 22 confirmed live UI sends: 8 replies and 14 follow-ups. Every confirmed send has one stable visible outgoing message ID. Eight follow-up messages were subsequently removed for all in Avito's UI. Three others were already absent from the UI; Avito did not offer deletion for three remaining messages. The outbox remains an audit of attempted/confirmed sends and is not rewritten when Avito messages are deleted.
- Eleven post-click outcomes were initially `unknown`; each was reconciled with fresh visible evidence showing exactly one new outgoing body match and stable ID before later sends. No uncertain send was retried.
- At the time of this initial report, the service was stopped pending language fixes. A script-level audit found Cyrillic in all 8 replies and 13 of 14 follow-ups, strongly indicating Russian text despite the `sk` setting. This was a script-ratio audit, not a full language detector; do not claim those messages were Slovak. VPS behavior is unverified.
- After the deletion work, a fresh read-only live scan ran under Xvfb: 50 unique inbox rows, 17 exact enabled routes attempted, 16 verified chats and 117 normalized messages (70 outgoing, 47 incoming; 2–17 per chat). One route remains blocked on a genuinely unsupported event. No provider generation or send occurred during this scan.

## Changes during the run

- Platform system rows with the explicit Avito marker are ignored when checking the latest conversational message. This fixed false stale-source failures while retaining fail-closed checks for ambiguous or unsupported conversation events.
- Post-click confirmation now polls the same visible, account- and route-verified source check used by reconciliation. It requires exactly one new outgoing body match and stable ID; it does not depend on the composer clearing.
- A one-time backlog option processes the latest verified unanswered inbound even if it predates bootstrap. It does not replay a source message already present in the unique outbox.
- The private Slovak persona and sales playbook specify that Ilya's username must not be disclosed, and the customer's Telegram username may be requested only after the first exchange. A deterministic sender guard blocks `@handles` and Telegram profile links.
- One previously sent follow-up contains a username-like token that does not appear in that customer's stored inbound messages. Its intent cannot be established from metadata alone. It was sent before the deterministic handle guard was in place. No handle or profile link appears in the 8 confirmed replies.
- Humanizer now accepts an explicit application-owned question decision, so its generic chat planner no longer rejects questions chosen by Avito's Sales Engine. This is pinned in the Avito project to commit `3b416fedad95d843b42dd7bcee926e43f0b96646`.
- The live list reader now stops after 50 unique conversation rows from the top of the inbox. A read-only live scan confirmed it found all 17 Slovak routes within that limit.
- The autonomous sender now rejects Cyrillic output on the Slovak route, more than one question, combined schedule/contact calls to action, and follow-up farewells. The Sales Engine asks for the learning goal, handles price objections with one next step, and keeps contact requests out of scheduling replies.
- Follow-up scheduling now treats a sent, sending or unknown follow-up as consumed for the whole chat. The private persona delay is now 24 hours rather than 10 minutes.
- Chrome launch uses `xvfb-run` with the same owner profile. The launcher omits `WAYLAND_DISPLAY`, adds an isolation marker, and refuses to attach to a desktop-visible Work Chrome when isolation is required. Live CDP/profile checks passed under Xvfb; the autonomous unit remains disabled pending language and generation checks.
- The reader normalizes only conversational events into `Chat.messages`; explicit `platformMessage/text` rows are filtered before database ingestion, follow-up state checks and model context construction. Explicit Avito deletion tombstones are checked for stable ID, direction, time, channel and ordering, then omitted from stored history and model context. Tests cover system events before and after the last conversational message and deleted-message filtering.

## Follow-up validation — image event

The remaining route was failing because its bounded message window contained an
image event with stable ID, sender, channel, side and timestamp, but no text node.
The reader now preserves only a fixed “image content not inspected” marker for
that event. The Sales Engine directs the reply to ask the customer to describe
the image; it does not claim to view or interpret it. A subsequent read-only
live scan verified 17 of 17 routes and one image marker across 50 inbox rows.
No generation provider or sender was called during that scan. The systemd unit
is enabled and is temporarily stopped during the current source update.
- To inspect real model input without transmitting customer text, `CommunicationFramework.prepare()` was run on one freshly parsed live chat; the provider was not called. It produced 2 system messages, 7 verified conversation turns (3 seller, 4 customer), and a final one-message instruction. The prompt had the SalesPlan context sections `sales_decision`, `offer`, `conversation_state`, scheduling/timezone fields, `listing`, and `approved_facts`; system/deleted events were absent.

### Redacted request shape

```json
{
  "channel": "avito",
  "domain": "<configured listing domain>",
  "message_type": "<SalesPlan message type>",
  "language": "sk",
  "profile": "<configured voice profile>",
  "conversation": [
    {"role": "assistant", "content": "<verified seller turn>"},
    {"role": "user", "content": "<verified customer turn>"},
    {"role": "assistant", "content": "<remaining verified turns, in order>"}
  ],
  "context": {
    "sales_decision": "<action and rationale>",
    "offer": "<approved offer terms>",
    "conversation_state": "<typed state for this chat>",
    "confirmed_trial_slot": "<verified value or empty>",
    "client_timezone": "<verified value or empty>",
    "listing_timezone": "<configured value>",
    "listing": "<approved listing facts>",
    "approved_facts": "<allowlisted facts>"
  },
  "business_rules": ["<configured sales and safety rules>"],
  "voice": "<configured preferences, avoid-list, examples>",
  "ask_question_override": true,
  "limits": {"messages": 50, "characters": 24000}
}
```

This is the observed request shape, with all customer/seller text and account
identifiers redacted. In the live inspection the provider was `None`, so no
customer text was sent to an LLM.

## Verification

- Avito Worker: `.venv/bin/python -m unittest discover -s tests -p 'test_*.py'` — **140 passed**.
- Listing Harness: `node --test harness/*.test.mjs` — **15 passed**.
- Humanizer: `uv run --with pytest pytest -q` — **all tests passed** (100%).
- `python3 -m py_compile src/avito_worker/*.py`, `bash -n scripts/run-worker.sh`, and `git diff --check` — passed.
- Live service cycle after the platform-row fix: **16 chats read, 1 reply sent, 0 follow-ups sent, 15 skipped, 0 errors**. A later read-only scan capped at 50 inbox rows again read 16 routes and blocked one unsupported route.

## Limits

The list-depth cap, Xvfb isolation, and fresh read-only parsing are live-verified. The Slovak policy and language guard have offline tests; no eligible live inbound existed to exercise generation after the fix. The first autonomous cycle was clean but sent nothing because all verified chats already ended with a seller message and no follow-up was due. One unsupported dialog, other listings, and VPS behavior remain unverified.
