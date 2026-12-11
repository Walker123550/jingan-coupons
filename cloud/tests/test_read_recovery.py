import httpx
import pytest
import jingan


@pytest.fixture
def clock(monkeypatch):
    value = [0.0]
    monkeypatch.setattr(jingan.time, 'monotonic', lambda: value[0])
    monkeypatch.setattr(jingan.time, 'sleep', lambda seconds: value.__setitem__(0, value[0] + seconds))
    return value


@pytest.mark.parametrize('failure', ['transport', 502, 503, 504])
def test_read_recovers_once(clock, failure):
    calls = []
    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            if failure == 'transport':
                raise httpx.ConnectError('synthetic', request=request)
            return httpx.Response(failure)
        return httpx.Response(200, json={'code': 20000, 'data': {'ok': True}})
    client = jingan.JinganClient({'Token': 'TEST'}, transport=httpx.MockTransport(respond))
    try:
        assert client.get('/v1/user/info') == {'ok': True}
        assert len(calls) == 2 and clock[0] == .25
    finally:
        client.close()


@pytest.mark.parametrize('status,headers', [(429, {}), (401, {}), (403, {}), (503, {'Retry-After': '60'})])
def test_auth_rate_limit_and_server_cooldown_are_not_retried(clock, status, headers):
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers=headers)
    client = jingan.JinganClient({'Token': 'TEST'}, transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(httpx.HTTPStatusError):
            client.get('/v1/user/info')
        assert len(calls) == 1 and clock[0] == 0
    finally:
        client.close()


def test_read_retry_stops_after_three_attempts(clock):
    calls = []
    def respond(request):
        calls.append(request)
        raise httpx.ReadTimeout('synthetic', request=request)
    client = jingan.JinganClient({'Token': 'TEST'}, transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(httpx.ReadTimeout):
            client.get('/v1/app/sign')
        assert len(calls) == 3 and clock[0] == .75
    finally:
        client.close()


def test_read_retry_respects_total_budget(clock):
    calls = []
    def respond(request):
        calls.append(request)
        clock[0] += 1.9
        raise httpx.ReadTimeout('synthetic', request=request)
    client = jingan.JinganClient({'Token': 'TEST'}, transport=httpx.MockTransport(respond))
    client.client.timeout = httpx.Timeout(2)
    try:
        with pytest.raises(httpx.ReadTimeout):
            client.get('/v1/app/sign')
        assert len(calls) == 1 and clock[0] == 1.9
    finally:
        client.close()
