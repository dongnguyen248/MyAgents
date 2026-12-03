"""Bounded subprocess output capture with missing-module diagnostics."""

from __future__ import annotations

import os
import re
import threading
from contextlib import suppress


class CappedReader(threading.Thread):
    """Drain a pipe while retaining bounded output and module names."""

    def __init__(self, stream: object, limit: int) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = limit
        self.buffer = bytearray()
        self.truncated = False
        self.missing_modules: set[str] = set()
        self.missing_modules_truncated = False
        self._scan_tail = b""

    def _scan_missing_modules(self, chunk: bytes) -> None:
        text = self._scan_tail + chunk
        for match in re.finditer(
            rb"ModuleNotFoundError:\s+No module named ['\"]([A-Za-z0-9_.]+)['\"]", text
        ):
            module = match.group(1).decode("ascii").split(".")[0]
            if len(self.missing_modules) < 256 or module in self.missing_modules:
                self.missing_modules.add(module)
            else:
                self.missing_modules_truncated = True
        self._scan_tail = text[-512:]

    def run(self) -> None:
        try:
            while True:
                chunk = os.read(self._stream.fileno(), 65_536)  # type: ignore[attr-defined]
                if not chunk:
                    break
                self._scan_missing_modules(chunk)
                room = self._limit - len(self.buffer)
                if room > 0:
                    self.buffer += chunk[:room]
                if len(chunk) > max(room, 0):
                    self.truncated = True
        except OSError:
            pass
        finally:
            with suppress(Exception):
                self._stream.close()  # type: ignore[attr-defined]
