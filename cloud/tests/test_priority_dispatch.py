from datetime import datetime
import json
import httpx
import pytest
import batch_claim as batch
import priority_dispatch as priority
import jingan
import cloud_handler as cloud


@pytest.fixture
def run(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(priority.time, 'time', lambda: clock[0])
    monkeypatch.setattr(priority.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(priority.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(priority.random, 'uniform', lambda *args: 0)
    monkeypatch.setattr(jingan, 'make_signature', lambda *args: 'SIGN')
    def execute(responses):
        calls = []
        class Client:
            token = 'TEST'
            def close(self): pass
            def signing_key(self): return '0123456789abcdef'
            def submit(self, coupon, *args, **kwargs):
                calls.append((coupon, clock[0]))
                clock[0] += .2
                return responses.pop(0)
        result = batch.dispatch([5,4], datetime.fromtimestamp(1000, jingan.CN), 'LOCATION', Client, cloud.CloudLog())
        return calls, result
    return execute


def reject(message='ordinary'):
    return {'state':'business_rejected', 'code':40000, 'message':message}


def test_priority_success_stops_second_and_first_has_10ms_margin(run):
    calls, rows = run([{'state':'success','code':20000}])
    assert calls == [(5, 1000.01)]
    assert rows[1]['attempts'] == 0
    assert rows[1]['stopped_reason'] == 'at_least_one_success'


def test_sold_out_advances_with_gap_from_response(run):
    calls, rows = run([{'state':'sold_out','code':40000}, {'state':'success','code':20000}])
    assert [c[0] for c in calls] == [5,4]
    assert calls[1][1] - calls[0][1] >= 1.299


def test_unknown_business_rejection_is_not_blindly_retried(run):
    calls, rows = run([reject(), {'state':'success','code':20000}])
    assert [c[0] for c in calls] == [5,4]
    assert rows[0]['stopped_reason'] == 'business_rejected'


def test_explicit_cooldown_does_not_send_second_immediately(run):
    calls, rows = run([reject('操作过于频繁'), {'state':'success','code':20000}])
    assert [c[0] for c in calls] == [5,5]
    assert calls[1][1] - calls[0][1] >= 2.199
    assert rows[0]['attempt_history'][0]['cooldown_source'] == 'client_backoff'


def test_server_minute_hint_cannot_fit_window(run):
    calls, rows = run([reject('请1分钟后再试')])
    assert len(calls) == 1
    assert rows[0]['stopped_reason'] == 'cooldown_exceeds_window'


def test_retry_after_is_respected_even_on_business_response(run):
    row = reject('操作过于频繁'); row['retry_after'] = '8'
    calls, rows = run([row, {'state':'success','code':20000}])
    assert calls[1][1] - calls[0][1] >= 8.199


@pytest.mark.parametrize('state', ['unknown', 'transport_error_result_unknown'])
def test_uncertain_result_stops_all_post_requests(run, state):
    calls, rows = run([{'state':state}])
    assert len(calls) == 1 and rows[1]['attempts'] == 0


def test_not_started_retries_priority_without_starving_forever(run):
    calls, rows = run([reject('活动未开始')]*3 + [{'state':'success','code':20000}])
    assert [c[0] for c in calls] == [5,5,5,4]


def test_diagnostics_redact_secrets_and_recognize_sold_out():
    token='TOKEN_SECRET_abcdefghijklmnopqrstuvwxyz'
    def handler(request):
        return httpx.Response(200, json={'code':40000,'message':f'已抢光 {token} 13812345678 31.123456,121.123456'})
    client=jingan.JinganClient({'Token':token}, transport=httpx.MockTransport(handler))
    try:
        row=client.submit(5,'31.123456,121.123456','0123456789abcdef')
    finally: client.close()
    assert row['state']=='sold_out'
    saved=json.dumps(cloud.public_results([row]))
    assert token not in saved and '13812345678' not in saved and '31.123456' not in saved
    assert 'diagnostic_message' in saved
