"""Per-account login throttling (temporary lockout after repeated failures).

Per-IP rate limiting is applied at the edge (nginx `limit_req`, or Front Door/WAF in Azure), where the real
client address is known. This module adds the account dimension so a password cannot be guessed by spreading
attempts across addresses. State is per process; with several replicas the effective limit is
``MAX_FAILURES x replicas`` per window, which still bounds online guessing.
"""
from __future__ import annotations

import time
from collections import deque
from threading import Lock

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
LOCKOUT_SECONDS = 15 * 60


class LoginThrottle:
    def __init__(self, max_failures: int = MAX_FAILURES, window: float = WINDOW_SECONDS, lockout: float = LOCKOUT_SECONDS) -> None:
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self._failures: dict[str, deque[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = Lock()

    def retry_after(self, key: str) -> int:
        """Seconds until the account may try again (0 = allowed)."""
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            remaining = until - time.monotonic()
            if remaining <= 0:
                self._locked_until.pop(key, None)
                return 0
            return int(remaining) + 1

    def failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._failures.setdefault(key, deque())
            q.append(now)
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.max_failures:
                self._locked_until[key] = now + self.lockout
                q.clear()

    def success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


login_throttle = LoginThrottle()
