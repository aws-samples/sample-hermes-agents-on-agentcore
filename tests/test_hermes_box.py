import asyncio
import os
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from common.security import directory
from runtime import box_sandbox, server


def test_runtime_defaults_to_box_without_a_silent_legacy_fallback(monkeypatch):
    monkeypatch.delenv('AGENT_SANDBOX', raising=False)
    expected = SimpleNamespace(startup_seconds=0.1)
    launch = AsyncMock(return_value=expected)
    monkeypatch.setattr(server.PersistentWorker, 'start_box', launch)
    result = asyncio.run(server.PersistentWorker.start(
        'agent', 'conversation', False, 0, 'tokens', 0, 10, 11))
    assert result is expected
    launch.assert_awaited_once()


def test_termination_tolerates_a_concurrent_process_exit():
    process = SimpleNamespace(returncode=None, terminate=Mock(side_effect=ProcessLookupError),
                              wait=AsyncMock(return_value=0), kill=Mock())
    asyncio.run(box_sandbox.terminate(process))
    process.wait.assert_awaited_once()
    process.kill.assert_not_called()


def test_termination_escalates_after_grace_period():
    process = SimpleNamespace(returncode=None, terminate=Mock(),
                              wait=AsyncMock(side_effect=[TimeoutError, 0]),
                              kill=Mock(side_effect=ProcessLookupError))
    asyncio.run(box_sandbox.terminate(process))
    process.terminate.assert_called_once()
    process.kill.assert_called_once()
    assert process.wait.await_count == 2


def test_policy_preserves_public_https_and_scoped_model_exception():
    policy = box_sandbox.network_policy()
    assert 'context.input.port != 443' in policy
    assert 'context.input has ip6' in policy
    assert 'context.input.body_bytes <= 2097152' in policy
    assert 'context.input.method == "POST"' in policy
    assert 'context.input.path == "/v1/messages"' in policy
    assert 'context.input.intercepted' in policy
    assert 'context.input.ip4 == "127.0.0.1"' in policy
    assert 'context.input.host == "model.box.invalid"' in policy
    for pattern in ('10.*', '100.64.*', '100.127.*', '169.254.*', '172.16.*',
                    '172.31.*', '192.168.*', '224.*', '255.*'):
        assert pattern in box_sandbox.denied_patterns()
    assert 'forbid (principal, action, resource)' in box_sandbox.network_policy(warmup=True)


def test_descriptor_selection_rejects_other_directories_and_links(tmp_path):
    expected = tmp_path / 'agent'
    other = tmp_path / 'other'
    expected.mkdir()
    other.mkdir()
    with directory(expected) as fd:
        assert box_sandbox.verify_directory(expected, fd) == expected
        with pytest.raises(ValueError):
            box_sandbox.verify_directory(other, fd)
        link = tmp_path / 'link'
        link.symlink_to(expected)
        with pytest.raises(ValueError):
            box_sandbox.verify_directory(link, fd)


def test_generated_box_grants_only_selected_state_and_image(tmp_path):
    local = tmp_path / 'private'
    local.mkdir()
    state = local / 'state'
    state.mkdir()
    source = tmp_path / 'adapter'
    source.mkdir()
    shared = tuple(tmp_path / name for name in ('workspace', 'skills', 'memory'))
    for path in shared:
        path.mkdir()
    adapter = SimpleNamespace(source=source, masked_skill_files=('.usage.json',))
    command = box_sandbox.prepare(local, state, adapter, shared, 34567, {
        'CONVERSATION_ID': 'conversation', 'MODEL_ALIAS': 'test', 'MAX_OUTPUT_TOKENS': '256'})
    assert command[:3] == [box_sandbox.BOX, 'run', '--config']
    config = tomllib.loads(Path(command[-1]).read_text())
    assert config['egress']['model']['backends'] == [{'url': 'http://127.0.0.1:34567'}]
    assert config['agent']['workspace'] == str(shared[0])
    grants = config['agent']['filesystem']
    assert set(grants['write']) == {str(state), *(str(path) for path in shared)}
    assert grants['deny'] == [str(shared[1] / '.usage.json')]
    assert str(tmp_path) not in grants['read']
    assert str(local) not in grants['write']
    assert not any(name.startswith('AWS_') for name in config['agent']['env'])
    assert 'HTTP_PROXY' not in config['agent']['env']
    assert config['agent']['env']['AGENT_MODEL_URL'] == box_sandbox.MODEL_URL
    assert config['agent']['env']['HERMES_DISABLE_LAZY_INSTALLS'] == '1'
    assert not any('/harness-venv' in path for path in grants['read'])


def test_warmup_has_no_model_route_or_tenant_grants(tmp_path):
    state = tmp_path / 'state'
    state.mkdir()
    source = tmp_path / 'adapter'
    source.mkdir()
    command = box_sandbox.prepare(tmp_path, state, SimpleNamespace(source=source))
    config = tomllib.loads(Path(command[-1]).read_text())
    assert 'egress' not in config
    assert config['agent']['env']['WORKER_WARMUP'] == '1'
    assert 'CONVERSATION_ID' not in config['agent']['env']
    assert 'AGENT_WORKSPACE' not in config['agent']['env']
    assert config['agent']['filesystem']['write'] == [str(state)]


@pytest.mark.parametrize('failure', [False, True])
def test_box_start_has_no_inherited_fds_and_never_falls_back(tmp_path, monkeypatch, failure):
    sub = str(uuid4())
    root = tmp_path / sub
    (root / 'workspace').mkdir(parents=True)
    monkeypatch.setattr(server, 'ROOT', tmp_path)
    monkeypatch.setattr(server, 'bedrock', object())
    monkeypatch.setenv('AGENT_SANDBOX', 'box')
    monkeypatch.setenv('MODEL_ALIAS', 'test')
    monkeypatch.setenv('BEDROCK_MODEL_ID', 'test')
    monkeypatch.setenv('AGENT_ADAPTER_MANIFEST', str(
        Path(__file__).resolve().parents[1] / 'agents/echo/manifest.json'))
    broker = SimpleNamespace(server_port=34567, shutdown=Mock(), server_close=Mock())
    monkeypatch.setattr(server, 'start_model_broker', Mock(return_value=broker))
    commands = []
    temp_dirs = []

    async def launch(*args, **kwargs):
        commands.append(args)
        assert args[:3] == (box_sandbox.BOX, 'run', '--config')
        assert kwargs['close_fds'] is True and 'pass_fds' not in kwargs
        config = tomllib.loads(Path(args[-1]).read_text())
        temp_dirs.append(Path(config['box_dir']).parent)
        if failure:
            raise OSError('Box refused namespace setup')
        return SimpleNamespace(returncode=0, stdout=SimpleNamespace(
            readline=AsyncMock(return_value=b'{"type":"ready","startup_timings":[]}\n')))

    monkeypatch.setattr(server.asyncio, 'create_subprocess_exec', launch)
    with directory(root) as workspace_fd, directory(tmp_path) as control_fd:
        if failure:
            with pytest.raises(OSError):
                asyncio.run(server.PersistentWorker.start(
                    sub, str(uuid4()), False, 0, 'tokens', 0, workspace_fd, control_fd))
        else:
            instance = asyncio.run(server.PersistentWorker.start(
                sub, str(uuid4()), False, 0, 'tokens', 0, workspace_fd, control_fd))
            assert instance.sandbox == 'box'
            instance._cleanup()
        os.fstat(workspace_fd)  # The caller still owns its descriptor.
    assert len(commands) == 1
    assert not temp_dirs[0].exists()
    broker.shutdown.assert_called_once()
    broker.server_close.assert_called_once()
