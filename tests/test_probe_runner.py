import io
import json
from unittest.mock import MagicMock

import pytest

from scripts.probe_runtime import run_probe


@pytest.mark.parametrize('continue_on_failure,expected_runs', [(False, 1), (True, 3)])
def test_failed_assertions_can_be_collected_without_becoming_a_pass(
        continue_on_failure, expected_runs):
    session = MagicMock(region_name='eu-west-1')
    cfn, control, runtime = MagicMock(), MagicMock(), MagicMock()
    session.client.side_effect = [cfn, control, runtime]
    cfn.describe_stacks.return_value = {'Stacks': [{'Outputs': [
        {'OutputKey': 'RuntimeId', 'OutputValue': 'probe'},
        {'OutputKey': 'RuntimeArn', 'OutputValue': 'arn:probe'},
    ]}]}
    control.get_agent_runtime_endpoint.return_value = {
        'status': 'READY', 'liveVersion': '1',
    }
    runtime.invoke_agent_runtime.side_effect = lambda **kwargs: {
        'response': io.BytesIO(json.dumps({
            'passed': False, 'checks': {'nested_user_namespace_denied': False},
        }).encode()),
    }

    evidence = run_probe(session, 'Probe', continue_on_failure=continue_on_failure)

    assert evidence['passed'] is False
    assert evidence['runtime_version'] == '1'
    assert len(evidence['runs']) == expected_runs
    assert runtime.stop_runtime_session.call_count == expected_runs
    assert {call.kwargs['runtimeSessionId'] for call in runtime.invoke_agent_runtime.call_args_list} == {
        call.kwargs['runtimeSessionId'] for call in runtime.stop_runtime_session.call_args_list}
    assert len({run['session_id'] for run in evidence['runs']}) == expected_runs
