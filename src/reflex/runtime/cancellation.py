"""Cancellation tokens and revision-bound invalidation primitives."""

from __future__ import annotations

import threading
from typing import Callable, Optional


CancelCallback = Callable[[str], None]


class CancellationToken:
    """Read-only view of a cancellation signal tied to an intent/screen revision."""

    def __init__(self, source: CancellationTokenSource) -> None:
        self._source = source

    @property
    def request_id(self) -> str:
        return self._source.request_id

    @property
    def intent_revision(self) -> int:
        return self._source.intent_revision

    @property
    def screen_revision(self) -> int:
        return self._source.screen_revision

    @property
    def is_cancelled(self) -> bool:
        return self._source.is_cancelled

    @property
    def reason(self) -> Optional[str]:
        return self._source.reason

    def on_cancel(self, callback: CancelCallback) -> None:
        self._source.add_callback(callback)

    def raise_if_cancelled(self) -> None:
        if self._source.is_cancelled:
            raise CancelledOperationError(
                f"Operation {self.request_id} cancelled: {self._source.reason or 'unspecified'}"
            )


class CancelledOperationError(RuntimeError):
    """Raised when a cancellable operation observes its token has been tripped."""


class CancellationTokenSource:
    """Thread-safe controller that trips cancellation tokens synchronously."""

    def __init__(
        self,
        request_id: str,
        intent_revision: int = 0,
        screen_revision: int = 0,
    ) -> None:
        if not request_id:
            raise ValueError("request_id must be non-empty")
        self.request_id = request_id
        self.intent_revision = intent_revision
        self.screen_revision = screen_revision
        self._lock = threading.RLock()
        self._cancelled = False
        self._reason: Optional[str] = None
        self._callbacks: list[CancelCallback] = []
        self._token = CancellationToken(self)

    @property
    def token(self) -> CancellationToken:
        return self._token

    @property
    def is_cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    @property
    def reason(self) -> Optional[str]:
        with self._lock:
            return self._reason

    def add_callback(self, callback: CancelCallback) -> None:
        invoke_now = False
        reason = ""
        with self._lock:
            if self._cancelled:
                invoke_now = True
                reason = self._reason or "cancelled"
            else:
                self._callbacks.append(callback)
        if invoke_now:
            callback(reason)

    def cancel(self, reason: str = "cancelled") -> bool:
        """Trip cancellation synchronously. Returns True only on first transition."""
        with self._lock:
            if self._cancelled:
                return False
            self._cancelled = True
            self._reason = reason
            callbacks = tuple(self._callbacks)
            self._callbacks.clear()
        for callback in callbacks:
            callback(reason)
        return True
