"""Opt-in, metadata-only passive WebSocket diagnostics; never triggers a poll."""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from .browser_session import local_cdp_playwright
from .conversation_list import _LIST_SNAPSHOT_JS, normalize_conversation_rows
from .guards import ReconRequired, cdp_endpoint

_FIELDS = frozenset({'jsonrpc', 'id', 'method', 'event', 'result', 'params', 'error'})
# Keep only static-looking RPC/event identifiers; never log IDs, params or results.
_RPC_LABEL = re.compile(r"^(?:[a-z][a-z0-9_-]{0,31}[.][A-Za-z][A-Za-z0-9_.:-]{0,79}|subscribeV2)$")
_MAX_BYTES = 256 * 1024
_MAX_FILES = 10


def frame_summary(direction: str, response: dict) -> dict:
    """Summarize bounded structure; retain only validated method/event labels, never payload values."""
    if direction not in ('received', 'sent'):
        raise ValueError('invalid frame direction')
    payload = response.get('payloadData', '')
    if not isinstance(payload, str):
        payload = ''
    result = {'kind': 'frame', 'direction': direction,
              'payload_characters': len(payload), 'json_fields': [], 'json_object': False}
    if len(payload) <= 1024 * 1024:
        try:
            obj = json.loads(payload)
        except (ValueError, RecursionError):
            obj = None
        if isinstance(obj, dict):
            result['json_object'] = True
            result['json_fields'] = sorted(_FIELDS.intersection(obj))
            method = obj.get('method')
            event = obj.get('event')
            if isinstance(method, str) and _RPC_LABEL.fullmatch(method):
                result['rpc_method'] = method
            if isinstance(event, str) and _RPC_LABEL.fullmatch(event):
                result['event_type'] = event
    return result


class DiagnosticLog:
    def __init__(self, directory: Path, retention_hours: int = 24):
        if type(retention_hours) is not int or not 1 <= retention_hours <= 168:
            raise ValueError('retention must be 1..168 hours')
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError('diagnostic directory must be private and owned by the user')
        self.directory = directory
        files = []
        for path in directory.glob('socket-*.jsonl'):
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                continue
            if st.st_mtime < time.time() - retention_hours * 3600:
                path.unlink()
            else:
                files.append((st.st_mtime, path))
        for _, path in sorted(files)[:max(0, len(files) - (_MAX_FILES - 1))]:
            path.unlink()
        self.path = directory / f"socket-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}.jsonl"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        self.file = os.fdopen(os.open(self.path, flags, 0o600), 'w', encoding='utf-8')
        self.bytes = 0
        self.dropped = 0

    def write(self, record: dict) -> None:
        line = json.dumps({'at_utc': datetime.now(UTC).isoformat(), **record}, ensure_ascii=True, separators=(',', ':')) + '\n'
        size = len(line.encode('utf-8'))
        if self.bytes + size > _MAX_BYTES:
            self.dropped += 1
            return
        self.file.write(line)
        self.file.flush()
        self.bytes += size

    def close(self) -> None:
        self.file.close()


async def observe_sockets(url: str, expected_account_name: str, directory: Path,
                          duration: int = 30, retention_hours: int = 24) -> dict:
    if type(duration) is not int or not 1 <= duration <= 300:
        raise ValueError('duration must be 1..300 seconds')
    endpoint = cdp_endpoint(url)
    counts = {'created': 0, 'received': 0, 'sent': 0, 'closed': 0}
    async with local_cdp_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(endpoint, timeout=10000)
        try:
            pages = [p for c in browser.contexts for p in c.pages if urlparse(p.url).hostname == 'www.avito.ru']
            if len(pages) != 1:
                raise ReconRequired('Expected one Avito tab for diagnostics')
            page = pages[0]
            normalize_conversation_rows(await page.evaluate(_LIST_SNAPSHOT_JS, expected_account_name))
            session = await page.context.new_cdp_session(page)
            log = DiagnosticLog(directory, retention_hours)
            try:
                # IDs only map callbacks during this in-memory observation; never logged.
                sockets = {}
                def created(event):
                    counts['created'] += 1
                    parsed = urlparse(event.get('url', ''))
                    host = 'socket.avito.ru' if parsed.hostname == 'socket.avito.ru' else 'other'
                    path = '/' if parsed.path == '/' else 'redacted'
                    sockets[event.get('requestId')] = (host, path)
                    log.write({'kind': 'connected', 'host': host, 'path': path})
                def frame(direction, event):
                    counts[direction] += 1
                    host, path = sockets.get(event.get('requestId'), ('unknown', 'unknown'))
                    log.write({**frame_summary(direction, event.get('response', {})), 'host': host, 'path': path})
                def closed(event):
                    counts['closed'] += 1
                    host, path = sockets.pop(event.get('requestId'), ('unknown', 'unknown'))
                    log.write({'kind': 'closed', 'host': host, 'path': path})
                session.on('Network.webSocketCreated', created)
                session.on('Network.webSocketFrameReceived', lambda e: frame('received', e))
                session.on('Network.webSocketFrameSent', lambda e: frame('sent', e))
                session.on('Network.webSocketClosed', closed)
                disconnected = asyncio.Event()
                browser.on('disconnected', lambda *_: disconnected.set())
                page.on('close', lambda *_: disconnected.set())
                await session.send('Network.enable')
                log.write({'kind': 'observation_started'})
                try:
                    await asyncio.wait_for(disconnected.wait(), timeout=duration)
                except TimeoutError:
                    pass
                if disconnected.is_set():
                    log.write({'kind': 'observation_interrupted'})
                    raise ReconRequired('Browser or Avito tab disconnected during socket observation')
                log.write({'kind': 'observation_finished', 'dropped_records': log.dropped})
                return {'status': 'ok', 'counts': counts, 'log_file': str(log.path),
                        'dropped_records': log.dropped, 'wakeups_enabled': False}
            finally:
                await session.detach()
                log.close()
        finally:
            await browser.close()
