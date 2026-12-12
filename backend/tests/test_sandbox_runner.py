import json

import httpx
import pytest

from app.config import Settings
from app.services.runner import (
    ExecutionPolicy,
    RunnerError,
    RunnerTerminalError,
    SandboxRunner,
    make_runner,
)


def configuration(**overrides):
    return Settings(runner_mode='sandbox', runner_verified=True, sandbox_url='http://executor:9000',
                    sandbox_token='test-only-token', runner_image_digest='sha256:' + 'a' * 64, **overrides)


def test_sandbox_requires_exact_frozen_policy_and_authenticated_transport():
    settings = configuration()
    calls = []

    def handle(request):
        calls.append(request)
        assert request.headers['X-Auth-Token'] == settings.sandbox_token
        if request.url.path == '/configuration':
            return httpx.Response(200, json={'policy': ExecutionPolicy.from_settings(settings).snapshot(),
                                            'network': 'none', 'read_only': True, 'uid': 10001})
        if request.method == 'POST':
            body = json.loads(request.content)
            assert body['stdin'] == '你好'
            assert body['snapshot']['nodes'][1]['content'].endswith('/* clicked snapshot */')
            return httpx.Response(201, json={'token': 'b' * 32})
        return httpx.Response(200, json={'status': 'finished', 'result': {'verdict': 'success', 'stdout': '你好\n'}})

    adapter = SandboxRunner(settings, client=httpx.Client(transport=httpx.MockTransport(handle)))
    snapshot = {'source_root': 'src', 'main_class': 'Main', 'toolchain': 'java17',
                'execution_policy': ExecutionPolicy.from_settings(settings).snapshot(),
                'nodes': [{'path': 'src', 'kind': 'directory'},
                          {'path': 'src/Main.java', 'kind': 'file', 'content': 'class Main {} /* clicked snapshot */'}]}
    token = adapter.submit(snapshot, '你好')
    assert adapter.poll(token)['stdout'] == '你好\n'
    assert len(calls) == 3


@pytest.mark.parametrize('change', [{'network': 'bridge'}, {'uid': 0}, {'read_only': False}, {'policy': {}}])
def test_sandbox_mismatch_fails_closed(change):
    settings = configuration()
    remote = {'policy': ExecutionPolicy.from_settings(settings).snapshot(),
              'network': 'none', 'read_only': True, 'uid': 10001, **change}
    adapter = SandboxRunner(settings, client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=remote))))
    with pytest.raises(RunnerError):
        adapter.verify_configuration()


@pytest.mark.parametrize('result', [{'verdict': 'success', 'stdout': 'x' * 32769}, {'verdict': 'invented'}])
def test_sandbox_invalid_result_is_rejected(result):
    adapter = SandboxRunner(configuration(), client=httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={'status': 'finished', 'result': result}))))
    with pytest.raises(RunnerTerminalError):
        adapter.poll('b' * 32)


def test_sandbox_unconfirmed_job_remains_nonterminal():
    adapter = SandboxRunner(configuration(), client=httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={'status': 'running', 'result': None}))))
    assert adapter.poll('b' * 32) is None
    config = configuration()
    config.runner_verified = False
    assert type(make_runner(config)).__name__ == 'DisabledRunner'
