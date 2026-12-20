"""In-memory browser sessions, CSRF protection, and login throttling."""

from __future__ import annotations

import secrets
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable


@dataclass
class BrowserSession:
    csrf: str
    expires_at: float


class BrowserAuth:
    def __init__(self, verify: Callable[[str], bool], *, clock: Callable[[], float] = time.monotonic, lifetime: int = 3600):
        self.verify = verify
        self.clock = clock
        self.lifetime = lifetime
        self.sessions: dict[str, BrowserSession] = {}
        self.attempts: dict[str, list[float]] = defaultdict(list)

    def login(self, token: str, address: str) -> tuple[str, BrowserSession] | None:
        now = self.clock()
        recent = [stamp for stamp in self.attempts[address] if now - stamp < 300]
        self.attempts[address] = recent
        if len(recent) >= 5:
            return None
        if not self.verify(token):
            recent.append(now)
            return None
        recent.clear()
        identifier = secrets.token_urlsafe(32)
        session = BrowserSession(secrets.token_urlsafe(32), now + self.lifetime)
        self.sessions[identifier] = session
        return identifier, session

    def get(self, identifier: str | None) -> BrowserSession | None:
        if not identifier:
            return None
        session = self.sessions.get(identifier)
        if session and session.expires_at > self.clock():
            return session
        self.sessions.pop(identifier, None)
        return None

    def logout(self, identifier: str | None) -> None:
        if identifier:
            self.sessions.pop(identifier, None)
