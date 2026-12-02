import time
from collections import deque


class TrafficTracker:
    """Tracks in-flight active connections and sliding-window RPS for a plugin or proxy."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window_seconds = window_seconds
        self.active_connections = 0
        self._timestamps: deque[float] = deque()

    def enter_request(self) -> None:
        now = time.time()
        self.active_connections += 1
        self._timestamps.append(now)
        self._prune(now)

    def exit_request(self) -> None:
        self.active_connections = max(0, self.active_connections - 1)

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()

    def current_rps(self) -> float:
        now = time.time()
        self._prune(now)
        if not self._timestamps:
            return 0.0
        elapsed = max(1.0, min(self.window_seconds, now - self._timestamps[0]))
        return round(len(self._timestamps) / elapsed, 2)
