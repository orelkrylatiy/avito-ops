"""Durable single-use follow-up approval state; no browser sender exists here."""
from __future__ import annotations

import hashlib
import hmac

from .guards import OperationBlocked
from .store import Store, utc_now


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


class FollowupOutbox:
    """Stage only existing review drafts; caller must hold the Store lock.

    Claiming is not authorization to send: all live sender and browser evidence
    gates remain mandatory. There is deliberately no success/retry transition
    until an independently verified live sender exists.
    """
    def __init__(self, store: Store):
        self.store = store

    def stage(self, chat_id: str, outbound_message_id: str) -> int:
        with self.store.db:
            row = self.store.db.execute(
                "SELECT d.text FROM followup_drafts d JOIN followup_plans p "
                "ON p.chat_id=d.chat_id AND p.outbound_message_id=d.outbound_message_id "
                "JOIN chats c ON c.chat_id=p.chat_id "
                "WHERE d.chat_id=? AND d.outbound_message_id=? AND p.status='pending' "
                "AND c.listing_id=p.listing_id AND c.last_observed_message_id=p.outbound_message_id",
                (chat_id, outbound_message_id),
            ).fetchone()
            if not row or not row[0].strip():
                raise OperationBlocked('Active follow-up draft not available')
            body = row[0]
            self.store.db.execute(
                "INSERT OR IGNORE INTO followup_outbox(chat_id,outbound_message_id,body,body_sha256,status,created_at_utc) "
                "VALUES(?,?,?,?,'needs_review',?)",
                (chat_id, outbound_message_id, body, _digest(body), utc_now()),
            )
            item = self.store.db.execute(
                'SELECT id,body_sha256 FROM followup_outbox WHERE chat_id=? AND outbound_message_id=?',
                (chat_id, outbound_message_id),
            ).fetchone()
            if not item or not hmac.compare_digest(item[1], _digest(body)):
                raise OperationBlocked('A different follow-up was already staged')
            return item[0]

    def approve(self, item_id: int, reviewed_body: str) -> bool:
        """Approve exactly the body reviewed by a human, never a modified copy."""
        if not isinstance(reviewed_body, str):
            raise ValueError('reviewed body must be text')
        with self.store.db:
            item = self.store.db.execute(
                "SELECT body,body_sha256 FROM followup_outbox WHERE id=? AND status='needs_review'",
                (item_id,),
            ).fetchone()
            if not item or not hmac.compare_digest(item[1], _digest(reviewed_body)) or not hmac.compare_digest(item[1], _digest(item[0])):
                return False
            return self.store.db.execute(
                "UPDATE followup_outbox SET status='approved',approved_at_utc=? WHERE id=? AND status='needs_review'",
                (utc_now(), item_id),
            ).rowcount == 1

    def claim_once(self, item_id: int) -> bool:
        """Atomically record an attempt before any future UI action."""
        with self.store.db:
            row = self.store.db.execute(
                "SELECT o.body,o.body_sha256 FROM followup_outbox o "
                "JOIN followup_plans p ON p.chat_id=o.chat_id AND p.outbound_message_id=o.outbound_message_id "
                "JOIN chats c ON c.chat_id=o.chat_id "
                "WHERE o.id=? AND o.status='approved' AND p.status='pending' "
                "AND c.listing_id=p.listing_id AND c.last_observed_message_id=o.outbound_message_id",
                (item_id,),
            ).fetchone()
            if not row or not hmac.compare_digest(row[1], _digest(row[0])):
                return False
            return self.store.db.execute(
                "UPDATE followup_outbox SET status='sending',attempted_at_utc=? WHERE id=? AND status='approved'",
                (utc_now(), item_id),
            ).rowcount == 1

    def mark_unknown(self, item_id: int) -> bool:
        with self.store.db:
            return self.store.db.execute(
                "UPDATE followup_outbox SET status='unknown' WHERE id=? AND status='sending'",
                (item_id,),
            ).rowcount == 1
