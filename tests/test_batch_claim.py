from datetime import datetime, timedelta
import json
import threading
import time
import httpx

import pytest

import batch_claim
import jingan


class Account:
    def __init__(self, different=False, eligible=True):
        self.different, self.eligible = different, eligible

    def profile(self):
        return {'is_address': self.eligible, 'is_certification': True, 'user_type_time': 0}

    def coupons(self):
        release = datetime.now(jingan.CN) + timedelta(days=1)
        return [{'id': i, 'money': amount,
                 'next_time': (release + timedelta(seconds=int(self.different and i == 5))).isoformat()}
                for i, amount in [(4, 60), (5, 80)]]


def test_plan_preserves_platform_delay_and_both_coupon_ids():
    selected = batch_claim.plan(Account(), [4, 5])
    assert [c['id'] for c in selected['coupons']] == [4, 5]
    assert selected['delay'] == 0
    assert selected['target'] == selected['release']


@pytest.mark.parametrize('ids', [[4, 4], [4, 5, 6], [999]])
def test_plan_rejects_invalid_selection(ids):
    with pytest.raises(ValueError):
        batch_claim.plan(Account(), ids)


def test_different_rounds_do_not_get_sent_together():
    with pytest.raises(ValueError, match='different release'):
        batch_claim.plan(Account(different=True), [4, 5])


def test_ineligible_account_is_rejected():
    with pytest.raises(ValueError, match='real name'):
        batch_claim.plan(Account(eligible=False), [4, 5])


def test_both_failed_warmups_do_not_post(tmp_path):
    requests = []
    class Failed:
        token = 'SYNTHETIC'
        def signing_key(self):
            raise ValueError('PRIVATE_EXCEPTION_MUST_NOT_LEAK')
        def submit_with_key_refresh(self, *args):
            requests.append(args)
        def close(self):
            pass
    logger = jingan.RunLog(tmp_path)
    results = batch_claim.dispatch([4, 5], datetime.now(jingan.CN) + timedelta(seconds=.2),
                                  '31.0,121.0', Failed, logger)
    assert not requests
    assert all(r['state'] == 'preparation_failed_no_claim' for r in results)
    assert 'PRIVATE_EXCEPTION' not in logger.path.read_text()


def test_both_workers_submit_before_either_response(tmp_path, monkeypatch):
    # Synthetic HTTP transport: the sandbox does not allow loopback connections.
    monkeypatch.setattr(batch_claim, 'END_SECONDS', 1.2)
    events = []
    event_lock = threading.Lock()

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json={'code': 20000, 'data': '0123456789abcdef'})
        coupon = json.loads(request.content)['rule_id']
        with event_lock:
            events.append(('request', coupon, time.time()))
            attempt = sum(e[0] == 'request' and e[1] == coupon for e in events)
        time.sleep(.15)
        with event_lock:
            events.append(('response', coupon, time.time()))
        # Coupon 4 succeeds first; coupon 5 must continue independently.
        if attempt >= (2 if coupon == 4 else 3):
            return httpx.Response(200, json={'code': 20000, 'data': {'end_time': '2026-12-10'}})
        return httpx.Response(200, json={'code': 40000, 'message': 'busy', 'data': None})

    target = datetime.now(jingan.CN) + timedelta(seconds=.5)
    logger = jingan.RunLog(tmp_path)
    results = batch_claim.dispatch([4, 5], target, '31.0,121.0',
        lambda: jingan.JinganClient({'Token': 'SYNTHETIC'}, transport=httpx.MockTransport(handler)), logger)
    by_id = {r['coupon_id']: r for r in results}
    assert all(r['state'] == 'success' for r in results)
    assert by_id[4]['attempts'] == 2 and by_id[5]['attempts'] == 3
    arrivals = [e for e in events if e[0] == 'request']
    responses = [e for e in events if e[0] == 'response']
    assert len(arrivals) == len(responses) == 5
    assert min(e[2] for e in arrivals) >= target.timestamp()
    assert max(e[2] for e in arrivals) < target.timestamp() + 1.2
    first_arrivals = [next(e for e in arrivals if e[1] == coupon) for coupon in (4, 5)]
    assert max(e[2] for e in first_arrivals) < min(e[2] for e in responses)
    assert 'SYNTHETIC' not in logger.path.read_text()


def test_business_rate_limit_stops_both_coupon_workers(tmp_path, monkeypatch):
    monkeypatch.setattr(batch_claim, 'END_SECONDS', .4)
    pair = threading.Barrier(2)
    arrivals = []
    lock = threading.Lock()

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json={'code': 20000, 'data': '0123456789abcdef'})
        coupon = json.loads(request.content)['rule_id']
        with lock:
            arrivals.append(coupon)
        pair.wait(timeout=1)
        return httpx.Response(200, json={
            'code': 40000,
            'message': '操作过于频繁，请1分钟后再试' if coupon == 4 else 'busy',
        })

    target = datetime.now(jingan.CN) + timedelta(seconds=.1)
    logger = jingan.RunLog(tmp_path)
    results = batch_claim.dispatch([4, 5], target, '31,121',
        lambda: jingan.JinganClient({'Token': 'SYNTHETIC'}, transport=httpx.MockTransport(handler)), logger)
    assert sorted(arrivals) == [4, 5]
    assert all(not r['window_expired'] and r['attempts'] == 1 for r in results)
    assert 'account_rate_limited' in logger.path.read_text(encoding='utf-8')


def test_failed_warmup_does_not_hold_back_other_coupon(tmp_path):
    count = 0
    lock = threading.Lock()
    calls = []

    class Client:
        token = 'TEST'

        def __init__(self, fail):
            self.fail = fail

        def signing_key(self):
            if self.fail:
                raise ValueError('warmup failed')
            return '0123456789abcdef'

        def submit(self, coupon, location, key, attempt):
            calls.append(coupon)
            return {'state': 'success'}

        def close(self):
            pass

    def factory():
        nonlocal count
        with lock:
            count += 1
            return Client(fail=count == 1)

    target = datetime.now(jingan.CN) + timedelta(seconds=.05)
    results = batch_claim.dispatch([4, 5], target, '31,121', factory, jingan.RunLog(tmp_path))
    assert sorted(r['state'] for r in results) == ['preparation_failed_no_claim', 'success']
    assert len(calls) == 1
