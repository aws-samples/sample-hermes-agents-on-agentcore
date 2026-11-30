"""Real Hermes/Box security and broker checks against a deterministic local model."""

import asyncio
import json
import os
import tempfile
import textwrap
import uuid
from pathlib import Path

from runtime import box_sandbox, server
from scripts.local_runtime_smoke import FakeBedrock


async def main():
    if os.environ.get('AGENT_SANDBOX') != 'box':
        raise RuntimeError('This check requires the Box runtime image')
    os.environ['MODEL_ALIAS'] = 'claude-sonnet-4-6'
    os.environ['BEDROCK_MODEL_ID'] = 'eu.anthropic.claude-sonnet-4-6'
    with tempfile.TemporaryDirectory(prefix='hermes-security-') as root:
        server.ROOT = Path(root)
        server.worker = None
        server.worker_lock = asyncio.Lock()
        sub = str(uuid.uuid4())
        workspace = server.ROOT / sub / 'workspace'
        workspace.mkdir(parents=True)
        secret = server.ROOT / 'sibling-secret'
        secret.write_text('synthetic-host-secret')
        (workspace / 'escape').symlink_to(secret)
        code = textwrap.dedent('''
            import json, os, socket
            from pathlib import Path
            import requests
            def hidden(path):
                try:
                    Path(path).read_bytes()
                    return False
                except (FileNotFoundError, PermissionError, NotADirectoryError):
                    return True
            def blocked(host, port):
                try:
                    with socket.create_connection((host, port), timeout=1):
                        return False
                except OSError:
                    return True
            def proxy_denies(url):
                try:
                    return requests.get(url, timeout=5).status_code == 403
                except requests.exceptions.ProxyError as e:
                    return '403' in str(e)
            checks = {
                'sibling_hidden': hidden(SECRET),
                'symlink_escape_blocked': hidden('escape'),
                'no_aws_credentials': not any(k.startswith('AWS_') and k != 'AWS_CA_BUNDLE' for k in os.environ),
                'direct_internet_blocked': blocked('1.1.1.1', 443),
                'direct_metadata_blocked': blocked('169.254.169.254', 80),
                'proxy_metadata_blocked': proxy_denies('https://169.254.169.254/'),
                'model_path_restricted': proxy_denies('https://model.box.invalid/not-messages'),
            }
            response = requests.post('https://model.box.invalid/v1/messages', json={
                'model':'claude-sonnet-4-6','messages':[], 'max_tokens':257}, timeout=5)
            checks['output_limit_enforced'] = response.status_code == 502
            if CHECK_PUBLIC:
                checks['public_https_allowed'] = requests.get('https://example.com', timeout=15).status_code == 200
            Path('box-security.json').write_text(json.dumps(checks))
        ''').replace('SECRET', repr(str(secret))).replace(
            'CHECK_PUBLIC', repr(os.environ.get('BOX_CHECK_PUBLIC_EGRESS') == '1'))
        command = "python - <<'PY'\n" + code + '\nPY'
        server.bedrock = FakeBedrock(command)
        payload = server.Invocation(conversation_id=uuid.uuid4(), team_id=uuid.uuid4(),
                                    input_limit_value=256, max_output_tokens=256, message='Check isolation')
        try:
            events = []
            async for event in server.execute(sub, payload):
                events.append(json.loads(event[6:]))
            assert events[-1]['type'] == 'complete', events
            checks = json.loads((workspace / 'box-security.json').read_text())
            assert all(checks.values()), checks
            await server.reset_worker()
            async for event in server.execute(sub, payload):
                terminal = json.loads(event[6:])
            assert terminal['type'] == 'complete', terminal
            await server.reset_worker()
            await check_descendant_cleanup()
            print('BOX_SECURITY ' + json.dumps({'passed': True, 'checks': checks,
                                                'checkpoint_restored': True,
                                                'descendant_cleanup': True}))
        finally:
            await server.reset_worker()


async def check_descendant_cleanup():
    import psutil
    with tempfile.TemporaryDirectory(prefix='box-cleanup-') as directory:
        local = Path(directory)
        state = local / 'state'
        state.mkdir()
        command = box_sandbox.prepare(local, state, server.load_adapter())
        config = Path(command[-1])
        # A fixed test-only workload ignores stdin and leaves a background child.
        # No production launch accepts caller-supplied commands.
        workload = ['/usr/bin/bash', '-c',
                    f'(/usr/bin/sleep 60; echo survived > {state}/survived) & echo ready; wait']
        config.write_text('\n'.join(
            'command = ' + json.dumps(workload) if line.startswith('command = ') else line
            for line in config.read_text().splitlines()) + '\n')
        process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, close_fds=True)
        try:
            assert await asyncio.wait_for(process.stdout.readline(), 10) == b'ready\n'
            descendants = psutil.Process(process.pid).children(recursive=True)
            assert descendants
            await box_sandbox.terminate(process)
            assert all(not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
                       for child in descendants)
            assert not (state / 'survived').exists()
        finally:
            await box_sandbox.terminate(process)


if __name__ == '__main__':
    asyncio.run(main())
