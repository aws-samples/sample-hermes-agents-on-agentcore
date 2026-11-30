"""Keep a bounded set of immutable image pages resident across a V2 snapshot.

This is an optimization, not a cache of tenant state. Only root-owned, non-writable
regular files under explicit image roots can be mapped. Failures skip the file.
"""

import importlib.util
import mmap
import os
import stat
from pathlib import Path


class WarmPages:
    def __init__(self, roots, budget_bytes=32 * 1024 * 1024):
        if not 0 <= budget_bytes <= 128 * 1024 * 1024:
            raise ValueError('Warm-page budget must be between 0 and 128 MiB')
        self.roots = tuple(Path(root).resolve(strict=True) for root in roots)
        self.budget = budget_bytes
        self.bytes = 0
        self.mappings = []
        self.files = set()

    def retain(self, paths):
        for value in paths:
            path = Path(value)
            if not path.is_absolute() or '..' in path.parts:
                continue
            try:
                if path.suffix == '.py':
                    bytecode = Path(importlib.util.cache_from_source(str(path)))
                    if bytecode.is_file():
                        path = bytecode  # Keep the bytes CPython actually reads, not both copies.
                canonical = path.resolve(strict=True)
                if not any(canonical.is_relative_to(root) for root in self.roots):
                    continue
                if canonical in self.files:
                    continue
                descriptor = os.open(canonical, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    info = os.fstat(descriptor)
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                            or not 0 < info.st_size <= self.budget - self.bytes):
                        continue
                    mapping = mmap.mmap(descriptor, 0, access=mmap.ACCESS_READ)
                finally:
                    os.close(descriptor)
                # Touch every page but do not copy the file into a second buffer.
                for offset in range(0, len(mapping), mmap.PAGESIZE):
                    _ = mapping[offset]
                self.mappings.append(mapping)
                self.files.add(canonical)
                self.bytes += len(mapping)
            except (OSError, ValueError):
                continue
        return {'files': len(self.files), 'bytes': self.bytes, 'budget_bytes': self.budget}

    def close(self):
        for mapping in self.mappings:
            mapping.close()
        self.mappings.clear()
        self.files.clear()
        self.bytes = 0
