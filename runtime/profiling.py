"""Opt-in snapprofile integration; never use restore detection for authorization.

Worker stdout must be redirected to stderr before start(): profiler output is not
part of the JSONL adapter protocol. Paths and process metadata are diagnostic data.
"""

import os

_profiler = None


def start():
    global _profiler
    if os.environ.get('SNAPPROFILE', '0') == '1' and _profiler is None:
        from runtime.vendor import snapprofile
        _profiler = snapprofile
        _profiler.start()
    return _profiler


def invocation(function):
    profiler = start()
    return profiler.invocation(function) if profiler is not None else function
