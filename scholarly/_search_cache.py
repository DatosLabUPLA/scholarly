"""Bounded, process-local storage for successful search pages."""

from collections import OrderedDict
from math import isfinite
from threading import Lock
from time import monotonic
from typing import Optional, OrderedDict as OrderedDictType, Tuple


class _SearchCache:
    def __init__(self, ttl: float, max_entries: int):
        if (isinstance(ttl, bool) or not isinstance(ttl, (int, float))
                or not isfinite(ttl) or ttl <= 0):
            raise ValueError('Cache ttl must be a finite, positive number of seconds.')
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries <= 0:
            raise ValueError('Cache max_entries must be a positive integer.')
        self.ttl = ttl
        self.max_entries = max_entries
        self._entries: OrderedDictType[Tuple[str, str], Tuple[float, str]] = OrderedDict()
        self._lock = Lock()

    def get(self, key: Tuple[str, str]) -> Optional[str]:
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is None or entry[0] <= monotonic():
                return None
            self._entries[key] = entry
            return entry[1]

    def store(self, key: Tuple[str, str], html: str) -> None:
        with self._lock:
            self._entries[key] = (monotonic() + self.ttl, html)
            self._entries.move_to_end(key)
            if len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
