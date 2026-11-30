"""Identity-free Box preflight and optional V2 immutable-page preparation."""

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

from runtime import box_sandbox
from runtime.adapter import load_adapter
from runtime.warm_pages import WarmPages

_pages = None
_report = None
_lock = None


async def prepare_runtime():
    global _pages, _report, _lock
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _report is not None:
            return _report
        enabled = os.environ.get('SNAPSHOT_WARMUP', '0') == '1'
        with tempfile.TemporaryDirectory(prefix='hermes-warmup-') as directory:
            local = Path(directory).resolve()
            state = local / 'state'
            state.mkdir()
            adapter = load_adapter()
            # With warming disabled, still prove that real Box containment works.
            command = box_sandbox.prepare(local, state, adapter, preload=enabled)
            process = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=None if os.environ.get('WORKER_DEBUG') == '1' else asyncio.subprocess.DEVNULL,
                close_fds=True, limit=2 * 1024 * 1024)
            try:
                stdout, _ = await asyncio.wait_for(process.communicate(), timeout=90)
                if process.returncode:
                    raise RuntimeError('Box warmup/preflight failed; no unsandboxed fallback')
                result = json.loads(stdout)
                if result.get('type') != 'warmup' or not isinstance(result.get('files'), list):
                    raise RuntimeError('Invalid Box warmup response')
                if enabled:
                    budget = int(os.environ.get('SNAPSHOT_WARMUP_MB', '32')) * 1024 * 1024
                    roots = ['/opt/hermes', '/opt/venv', '/app/runtime',
                             '/usr/local/lib/python3.12', '/etc/ssl']
                    _pages = WarmPages([path for path in roots if Path(path).is_dir()], budget)
                    _report = _pages.retain(['/etc/ssl/certs/ca-certificates.crt',
                                             '/opt/hermes/compat_manifest.json', *result['files']])
                else:
                    _report = {'files': 0, 'bytes': 0, 'budget_bytes': 0}
                logging.getLogger(__name__).info('Immutable warmup: %s', _report)
                return _report
            finally:
                if process.returncode is None:
                    await box_sandbox.terminate(process)
