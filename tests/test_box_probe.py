import json
import signal
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from probe import box_sandbox, server

SUB = server.AGENTS['a']


@pytest.fixture
def probe_host(monkeypatch, tmp_path):
    monkeypatch.setenv('PROBE_ROOT', str(tmp_path))
    monkeypatch.setenv('PROBE_SANDBOX', 'box')
    original = server.os.readlink
    monkeypatch.setattr(server.os, 'readlink', lambda path, *args, **kwargs:
                        'namespace:[1]' if str(path).startswith('/proc/self/ns/')
                        else original(path, *args, **kwargs))


def test_box_config_grants_only_workspace_home_and_inspector(tmp_path):
    workspace = tmp_path / SUB
    private = tmp_path / 'private'
    config = tomllib.loads(box_sandbox.configuration(workspace, private))
    assert config['box_dir'] == str(private / 'box')
    assert config['policy'] == str(private / 'policy.dw')
    agent = config['agent']
    assert agent['workspace'] == str(workspace)
    assert agent['command'][1] == '-I'
    assert Path(agent['command'][2]).name == 'inspect_sandbox.py'
    assert agent['env'] == {'HOME': str(private / 'home'),
                            'PATH': '/usr/local/bin:/usr/bin:/bin'}
    grants = agent['filesystem']
    assert grants['write'] == [str(workspace), str(private / 'home')]
    assert set(grants['write']) <= set(grants['read'])
    assert str(tmp_path) not in grants['read']
    assert str(private) not in grants['read']
    assert grants['read_file'] == [agent['command'][2]]
    assert grants['exec'] == [str(Path(grants['read'][0]) / 'lib-dynload')]
    assert not {'egress', 'mcp', 'tool', 'experimental-features'} & config.keys()


def test_box_config_escapes_paths(tmp_path):
    workspace = tmp_path / 'quotes"and\\slashes'
    config = tomllib.loads(box_sandbox.configuration(workspace, tmp_path / 'private'))
    assert config['agent']['workspace'] == str(workspace)


@pytest.mark.parametrize('subject', ['../other', '/etc', SUB.upper() + '/..'])
def test_box_rejects_invalid_subject_before_launch(tmp_path, subject):
    with patch.object(box_sandbox.subprocess, 'Popen') as launch, pytest.raises(ValueError):
        box_sandbox.run(tmp_path, subject, '{}')
    launch.assert_not_called()


def test_box_rejects_symlink_workspace(tmp_path):
    (tmp_path / SUB).symlink_to(tmp_path)
    with patch.object(box_sandbox.subprocess, 'Popen') as launch, pytest.raises(OSError):
        box_sandbox.run(tmp_path, SUB, '{}')
    launch.assert_not_called()


def test_box_launch_has_no_inherited_directory_descriptors_or_fallback(tmp_path):
    (tmp_path / SUB).mkdir()
    process = MagicMock()
    process.__enter__.return_value = process
    process.returncode = 1
    private_paths = []

    def communicate(payload, timeout):
        args = json.loads(payload)
        private = Path(args['protected_directory']).parent.parent
        private_paths.append(private)
        assert private.is_dir()
        config = tomllib.loads((private / 'box.toml').read_text())
        assert config['agent']['workspace'] == str(tmp_path / SUB)
        assert 'forbid (principal, action, resource);' in (private / 'policy.dw').read_text()
        assert args['sandbox'] == 'box'
        assert timeout == box_sandbox.TIMEOUT
        return '', 'namespace setup failed'

    process.communicate.side_effect = communicate
    with patch.object(box_sandbox.subprocess, 'Popen', return_value=process) as launch:
        result = box_sandbox.run(tmp_path, SUB, '{}')
    assert result.returncode == 1
    launch.assert_called_once()
    args, kwargs = launch.call_args
    assert args[0][:3] == [box_sandbox.BOX, 'run', '--config']
    assert kwargs['close_fds'] is True
    assert 'pass_fds' not in kwargs
    assert kwargs['start_new_session'] is True
    assert kwargs['env']['BOX_PROBE_SECRET'] == 'synthetic-host-only'
    assert not private_paths[0].exists()


def test_box_timeout_kills_process_group_before_removing_state(tmp_path):
    (tmp_path / SUB).mkdir()
    process = MagicMock(pid=12345)
    process.__enter__.return_value = process
    private_paths = []

    def communicate(payload=None, timeout=None):
        if payload is not None:
            private_paths.append(Path(json.loads(payload)['protected_directory']).parent.parent)
            raise subprocess.TimeoutExpired('box', timeout)
        assert private_paths[0].is_dir()
        return '', ''

    process.communicate.side_effect = communicate
    with patch.object(box_sandbox.subprocess, 'Popen', return_value=process), \
            patch.object(box_sandbox.os, 'killpg') as kill, \
            pytest.raises(subprocess.TimeoutExpired):
        box_sandbox.run(tmp_path, SUB, '{}')
    kill.assert_called_once_with(12345, signal.SIGKILL)
    assert process.communicate.call_count == 2
    assert not private_paths[0].exists()


@pytest.mark.parametrize('output', ['', 'noise\n{}', '{}', '{"checks": {}}'])
def test_probe_malformed_output_fails_closed(probe_host, output):
    with patch.object(server.subprocess, 'run', return_value=MagicMock(stdout='Box test')), \
            patch.object(server, 'run_box', return_value=subprocess.CompletedProcess(
                [], 0, output, 'diagnostic')):
        report = server.diagnose(server.Request(marker='test'))
    assert report['passed'] is False
    assert report['stage'] == 'sandbox_output'
    assert report['sandbox'] == 'box'


def test_probe_selects_box_from_operator_environment_only(probe_host):
    with patch.object(server.subprocess, 'run', return_value=MagicMock(stdout='Box test')), \
            patch.object(server, 'run_box', return_value=subprocess.CompletedProcess(
                [], 0, '{"checks":{"test":false},"passed":true}', '')) as launch, \
            patch.object(server, 'run') as bwrap:
        report = server.diagnose(server.Request(marker='test'))
    launch.assert_called_once()
    bwrap.assert_not_called()
    assert report['passed'] is False
    response = TestClient(server.app).post('/invocations', json={
        'marker': 'test', 'sandbox': 'box'})
    assert response.status_code == 422


def test_probe_missing_box_is_a_failed_diagnostic(probe_host):
    with patch.object(server.subprocess, 'run', side_effect=FileNotFoundError('missing Box')):
        report = server.diagnose(server.Request(marker='test'))
    assert report['passed'] is False
    assert report['stage'] == 'sandbox_launch'
