"""Measure fresh/reused/restored worker latency with no external model variability.

This is a local process benchmark, NOT managed AgentCore snapshot-restore evidence.
Run inside the runtime image with benchmarks/ and scripts/ mounted read-only.
"""

import argparse
import asyncio
import json
import os
import tempfile
import time
import uuid
from pathlib import Path
from statistics import median

from runtime import server
from scripts.local_runtime_smoke import FakeBedrock


async def measure(turns):
    server.bedrock = FakeBedrock()
    server.worker = None
    server.worker_lock = asyncio.Lock()
    os.environ['MODEL_ALIAS'] = 'claude-sonnet-4-6'
    os.environ['BEDROCK_MODEL_ID'] = 'eu.anthropic.claude-sonnet-4-6'
    warmup_ms = None
    if os.environ.get('SNAPSHOT_WARMUP') == '1':
        from runtime.warmup import prepare_runtime
        started = time.perf_counter()
        report = await prepare_runtime()
        warmup_ms = (time.perf_counter() - started) * 1000
    else:
        report = None
    samples = []
    with tempfile.TemporaryDirectory(prefix='hermes-benchmark-') as directory:
        server.ROOT = Path(directory)
        try:
            for _ in range(turns):
                sub = str(uuid.uuid4())
                (server.ROOT / sub / 'workspace').mkdir(parents=True)
                payload = server.Invocation(
                    conversation_id=uuid.uuid4(), team_id=uuid.uuid4(), security_test_mode=True,
                    input_limit_value=256, max_output_tokens=256, message='Hello')
                sample = {}
                for name in ('fresh_worker', 'reused_worker', 'restored_worker'):
                    if name == 'restored_worker':
                        await server.reset_worker()
                    started = time.perf_counter()
                    terminal = None
                    async for event in server.execute(sub, payload):
                        terminal = json.loads(event[6:])
                    if not terminal or terminal['type'] != 'complete':
                        raise RuntimeError(f'Benchmark turn failed: {terminal}')
                    sample[name + '_ms'] = round((time.perf_counter() - started) * 1000, 2)
                samples.append(sample)
                await server.reset_worker()
        finally:
            await server.reset_worker()
    return {
        'scope': 'local worker lifecycle; no managed VM restore and no external model calls',
        'backend': os.environ.get('AGENT_SANDBOX', 'bubblewrap'),
        'warmup_ms': warmup_ms, 'warm_pages': report, 'samples': samples,
        'median_ms': {name: round(median(sample[name] for sample in samples), 2)
                      for name in samples[0]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trials', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.trials <= 20:
        parser.error('trials must be between 1 and 20')
    print('HERMES_BENCHMARK ' + json.dumps(asyncio.run(measure(args.trials))))


if __name__ == '__main__':
    main()
