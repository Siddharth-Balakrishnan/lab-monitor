"""In-memory browser sessions, CSRF protection, and login throttling."""

from __future__ import annotations

import secrets
import threading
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
        self.global_attempts: list[float] = []
        self.lock = threading.RLock()

    def login(self, token: str, address: str) -> tuple[str, BrowserSession] | None:
        with self.lock:
            now = self.clock()
            self.global_attempts = [stamp for stamp in self.global_attempts if now - stamp < 300]
            for old_address in list(self.attempts):
                if not self.attempts[old_address] or now - self.attempts[old_address][-1] >= 300:
                    self.attempts.pop(old_address, None)
            recent = [stamp for stamp in self.attempts.get(address, []) if now - stamp < 300]
            self.attempts[address] = recent
            if len(self.attempts) > 2048:
                oldest = sorted(self.attempts, key=lambda key: self.attempts[key][-1] if self.attempts[key] else 0)[:len(self.attempts) - 2048]
                for old_address in oldest:
                    self.attempts.pop(old_address, None)
            if len(recent) >= 5 or len(self.global_attempts) >= 20:
                return None
            if not self.verify(token):
                recent.append(now)
                self.global_attempts.append(now)
                return None
            recent.clear()
            return self.issue()

    def issue(self) -> tuple[str, BrowserSession]:
        now = self.clock()
        identifier = secrets.token_urlsafe(32)
        session = BrowserSession(secrets.token_urlsafe(32), now + self.lifetime)
        with self.lock:
            self.sessions[identifier] = session
        return identifier, session

    def get(self, identifier: str | None) -> BrowserSession | None:
        with self.lock:
            if not identifier:
                return None
            session = self.sessions.get(identifier)
            if session and session.expires_at > self.clock():
                return session
            self.sessions.pop(identifier, None)
            return None

    def logout(self, identifier: str | None) -> None:
        with self.lock:
            if identifier:
                self.sessions.pop(identifier, None)

    def revoke_all(self) -> None:
        with self.lock:
            self.sessions.clear()
