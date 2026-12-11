import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import cloud_handler as cloud


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv('JINGAN_SESSION_JSON', json.dumps({'headers': {'Token': 'TEST_SECRET', 'Host': 'bad'}}))
    monkeypatch.setenv('JINGAN_LOCATION_JSON', json.dumps({
        'confirmed_actual_location': True, 'latitude': 31.2, 'longitude': 121.4}))
    monkeypatch.setenv('JINGAN_ENABLE_SEND', 'false')
    monkeypatch.setenv('JINGAN_START_SECONDS', '0')
    monkeypatch.setattr(cloud.jingan, 'make_signature', lambda *a: 'SIGN')


@pytest.fixture
def fake(env, monkeypatch):
    now = datetime.now(cloud.jingan.CN)
    selected = {'release': now + timedelta(seconds=100),
                'target': now + timedelta(seconds=100), 'delay': 0,
                'coupons': [{'id': 4, 'money': '60'}, {'id': 5, 'money': 80}]}
    class Client:
        token = 'TEST_SECRET'
        def signing_key(self): return '0123456789abcdef'
        def close(self): pass
    monkeypatch.setattr(cloud.jingan, 'JinganClient', lambda *a, **k: Client())
    monkeypatch.setattr(cloud.batch_claim, 'plan', lambda *a, **k: selected)
    monkeypatch.setattr(cloud, 'wait_until', lambda *a: None)
    monkeypatch.setattr(cloud, 'stay_until', lambda *a: None)
    return selected


@pytest.mark.parametrize('event', [{}, b'{}', {'payload': '{"mode":"preflight"}'}])
def test_default_mode(event):
    assert cloud.event_mode(event) == 'preflight'


@pytest.mark.parametrize('event', [[], {'payload': []}, {'mode': 'evil'}, b'invalid'])
def test_invalid_events(event):
    assert cloud.handler(event, None)['state'] == 'failed'


def test_claim_disabled_without_reading_secrets(monkeypatch):
    monkeypatch.delenv('JINGAN_ENABLE_SEND', raising=False)
    assert cloud.handler({'mode': 'claim'}, None)['state'] == 'sending_disabled'


def test_preflight_never_dispatches(fake, monkeypatch, capsys):
    monkeypatch.setattr(cloud.batch_claim, 'dispatch', lambda *a: pytest.fail('submit'))
    assert cloud.handler({}, None)['state'] == 'preflight_ok'
    assert 'TEST_SECRET' not in capsys.readouterr().out


def test_rehearsal_never_reserves_or_dispatches(fake, monkeypatch):
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: pytest.fail('OSS'))
    monkeypatch.setattr(cloud.batch_claim, 'dispatch', lambda *a: pytest.fail('submit'))
    assert cloud.handler({'mode': 'rehearsal'}, None)['state'] == 'rehearsal_ok'


@pytest.mark.parametrize('offset', [-1, 181, 3600])
def test_outside_window_no_dispatch(fake, monkeypatch, offset):
    fake['target'] = datetime.now(cloud.jingan.CN) + timedelta(seconds=offset)
    monkeypatch.setenv('JINGAN_ENABLE_SEND', 'true')
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: pytest.fail('OSS'))
    assert cloud.handler({'mode': 'claim'}, None)['state'] == 'outside_start_window'


def test_reserved_release_cannot_run_again(fake, monkeypatch):
    monkeypatch.setenv('JINGAN_ENABLE_SEND', 'true')
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: SimpleNamespace(reserve=lambda key: False))
    monkeypatch.setattr(cloud.batch_claim, 'dispatch', lambda *a: pytest.fail('submit'))
    assert cloud.handler({'mode': 'claim'}, None)['state'] == 'already_reserved_no_claim'


def test_claim_reserves_before_dispatch_and_persists_redacted_result(fake, monkeypatch):
    monkeypatch.setenv('JINGAN_ENABLE_SEND', 'true')
    calls = []
    journal = SimpleNamespace(reserve=lambda key: calls.append('reserve') or True,
                              finish=lambda key, result: calls.append(result))
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: journal)
    monkeypatch.setattr(cloud.batch_claim, 'dispatch', lambda *a: calls.append('dispatch') or [
        {'coupon_id': 4, 'state': 'success', 'message': 'TEST_SECRET'}])
    result = cloud.handler({'mode': 'claim'}, None)
    assert calls[:2] == ['reserve', 'dispatch']
    assert calls[2] == result
    assert 'TEST_SECRET' not in json.dumps(result)


def test_wrong_amount_fails_closed(fake):
    fake['coupons'][0]['money'] = 20
    assert cloud.handler({}, None)['state'] == 'failed'


def test_exception_text_is_not_logged(env, monkeypatch, capsys):
    def fail(*a, **k): raise RuntimeError('TEST_SECRET coordinates')
    monkeypatch.setattr(cloud.jingan, 'JinganClient', fail)
    assert cloud.handler({}, None) == {'state': 'failed', 'error_type': 'RuntimeError'}
    assert 'TEST_SECRET' not in capsys.readouterr().out


def test_headers_drop_host(env):
    assert cloud.configuration()[0] == [('Token', 'TEST_SECRET')]


@pytest.mark.parametrize('value', ['-1', '30', '31', 'no'])
def test_bad_window(env, monkeypatch, value):
    monkeypatch.setenv('JINGAN_START_SECONDS', value)
    with pytest.raises(ValueError): cloud.configuration()


def test_journal_key_survives_token_refresh(fake, monkeypatch):
    before = cloud.journal_key(fake)
    monkeypatch.setenv('JINGAN_SESSION_JSON', 'another-token')
    assert cloud.journal_key(fake) == before


def test_cloud_logger_omits_arbitrary_fields(capsys):
    cloud.CloudLog().record('test', state='success', message='TEST_SECRET', location='PRIVATE')
    output = capsys.readouterr().out
    assert 'success' in output and 'TEST_SECRET' not in output and 'PRIVATE' not in output


def test_busy_invocation_does_not_run(monkeypatch):
    cloud._invocation_lock.acquire()
    try:
        monkeypatch.setattr(cloud, 'run', lambda *a: pytest.fail('run'))
        assert cloud.handler({}, None)['state'] == 'invocation_busy_no_claim'
    finally:
        cloud._invocation_lock.release()


@pytest.mark.parametrize('status,code,duplicate', [
    (409, 'FileAlreadyExists', True), (403, 'AccessDenied', False),
    (409, 'OtherConflict', False), (500, 'InternalError', False)])
def test_oss_reservation_only_recognizes_exact_duplicate(status, code, duplicate):
    class ServerError(Exception):
        pass
    exc = ServerError()
    exc.status, exc.code = status, code
    calls = []
    def put(*a, **kw):
        calls.append(kw)
        raise exc
    journal = object.__new__(cloud.OssJournal)
    journal.bucket = SimpleNamespace(put_object=put)
    journal.conflict = ServerError
    if duplicate:
        assert journal.reserve('key') is False
    else:
        with pytest.raises(ServerError): journal.reserve('key')
    assert calls[0]['headers'] == {'x-oss-forbid-overwrite': 'true'}


@pytest.mark.parametrize('state', ['transport_error_result_unknown', 'unknown', 'http_error'])
def test_dispatch_never_retries_uncertain_response(env, monkeypatch, state):
    calls = []
    class Client:
        token = 'TEST_SECRET'
        def signing_key(self): return '0123456789abcdef'
        def submit(self, *a, **k):
            calls.append(1)
            return {'state': state, 'retry': False}
        def close(self): pass
    monkeypatch.setattr(cloud.batch_claim, 'START_SECONDS', 0)
    results = cloud.batch_claim.dispatch([4], datetime.now(cloud.jingan.CN),
                                         'LOCATION', Client, cloud.CloudLog())
    assert len(calls) == 1 and results[0]['state'] == state


def test_post_window_keeps_alive_without_any_submission(monkeypatch):
    clock = [1000.0]
    sleeps = []
    monkeypatch.setattr(cloud.time, 'time', lambda: clock[0])
    monkeypatch.setattr(cloud.time, 'monotonic', lambda: clock[0])
    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
    monkeypatch.setattr(cloud.time, 'sleep', sleep)
    cloud.stay_until(datetime.fromtimestamp(1000, cloud.jingan.CN))
    assert clock[0] == 1120 and sum(sleeps) == 120
    assert max(sleeps) <= 30


def test_expired_post_window_never_sleeps(monkeypatch):
    monkeypatch.setattr(cloud.time, 'time', lambda: 1200)
    monkeypatch.setattr(cloud.time, 'monotonic', lambda: 1200)
    monkeypatch.setattr(cloud.time, 'sleep', lambda *a: pytest.fail('sleep'))
    cloud.stay_until(datetime.fromtimestamp(1000, cloud.jingan.CN))


def test_three_minutes_early_is_accepted(fake, monkeypatch):
    fake['target'] = datetime.now(cloud.jingan.CN) + timedelta(seconds=180)
    assert cloud.handler({'mode': 'rehearsal'}, None)['state'] == 'rehearsal_ok'


def test_results_are_saved_before_post_window_wait(fake, monkeypatch):
    monkeypatch.setenv('JINGAN_ENABLE_SEND', 'true')
    calls = []
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: SimpleNamespace(
        reserve=lambda *a: True, finish=lambda *a: calls.append('persisted')))
    monkeypatch.setattr(cloud.batch_claim, 'dispatch', lambda *a: [])
    monkeypatch.setattr(cloud, 'stay_until', lambda *a: calls.append('hold'))
    assert cloud.handler({'mode':'claim'}, None)['state'] == 'completed'
    assert calls == ['persisted', 'hold']


def test_storage_check_requires_no_session_and_never_dispatches(monkeypatch):
    monkeypatch.delenv('JINGAN_SESSION_JSON', raising=False)
    reservations = iter([True, False])
    saved = []
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: SimpleNamespace(
        reserve=lambda *a: next(reservations), finish=lambda *a: saved.append(a)))
    monkeypatch.setattr(cloud.batch_claim, 'dispatch', lambda *a: pytest.fail('submit'))
    result = cloud.handler({'mode':'storage_check'}, None)
    assert result['state'] == 'storage_check_ok' and result['duplicate_blocked']
    assert saved[0][0].startswith('jingan-runs/diagnostics/')


def test_storage_check_fails_when_duplicate_is_not_blocked(monkeypatch):
    monkeypatch.setattr(cloud, 'OssJournal', lambda *a: SimpleNamespace(reserve=lambda *a: True))
    assert cloud.handler({'mode':'storage_check'}, None)['state'] == 'failed'


@pytest.mark.parametrize('coupon_id', [4, 5])
@pytest.mark.parametrize('response_seconds', [0.2, 1.5])
def test_retryable_not_started_uses_response_gap_without_catchup(env, monkeypatch, coupon_id, response_seconds):
    target = datetime.now(cloud.jingan.CN)
    clock = [target.timestamp()]
    starts = []
    monkeypatch.setattr(cloud.batch_claim, 'START_SECONDS', 0)
    monkeypatch.setattr(cloud.batch_claim.time, 'time', lambda: clock[0])
    monkeypatch.setattr(cloud.batch_claim.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(cloud.batch_claim.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    class Client:
        token='TEST_SECRET'
        def signing_key(self): return '0123456789abcdef'
        def close(self): pass
        def submit(self, selected, *args, **kwargs):
            assert selected == coupon_id
            starts.append(clock[0])
            clock[0] += response_seconds
            return {'state':'success' if len(starts)==3 else 'business_rejected', 'code':40000, 'message':'\u6d3b\u52a8\u672a\u5f00\u59cb'}
    results=cloud.batch_claim.dispatch([coupon_id],target,'LOCATION',Client,cloud.CloudLog())
    assert results[0]['state']=='success' and len(starts)==3
    assert all(b-a >= response_seconds + 1.099 for a,b in zip(starts,starts[1:]))
    assert starts[0] == pytest.approx(target.timestamp() + .010)
    assert cloud.batch_claim.INTERVAL_SECONDS == 0.3


def test_preflight_refresh_rejects_changed_coupon_amount(fake, monkeypatch):
    import copy
    fresh = copy.deepcopy(fake)
    fresh['coupons'][0]['money'] = 20
    replies = iter([fake, fresh])
    monkeypatch.setattr(cloud.batch_claim, 'plan', lambda *a,**k:next(replies))
    assert cloud.handler({'mode':'rehearsal'},None)['state']=='failed'
