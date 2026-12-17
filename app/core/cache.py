import time


class TTLCache:
    """Tiny in-memory cache: entries expire after `ttl` seconds, oldest entry is evicted when full."""

    def __init__(self, ttl: float, maxsize: int = 500):
        self.ttl = ttl
        self.maxsize = maxsize
        self._store: dict = {}

    def get(self, key):
        hit = self._store.get(key)
        if hit is None:
            return None
        expires_at, value = hit
        if expires_at < time.monotonic():
            del self._store[key]
            return None
        return value

    def set(self, key, value, ttl: float | None = None):
        if len(self._store) >= self.maxsize:
            self._store.pop(next(iter(self._store)))  # dicts keep insertion order -> oldest first
        self._store[key] = (time.monotonic() + (ttl or self.ttl), value)
