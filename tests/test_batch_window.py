from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import batch_claim
import jingan


TARGET = datetime(2026, 12, 8, 11, tzinfo=jingan.CN)


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(seconds=-60.0, waits=[])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (TARGET + timedelta(seconds=state.seconds)).astimezone(tz)

    def sleep(seconds):
        assert seconds >= 0
        state.seconds += seconds

    def wait_until(at):
        state.waits.append((at - TARGET).total_seconds())
        state.seconds = max(state.seconds, (at - TARGET).total_seconds())

    monkeypatch.setattr(batch_claim, 'datetime', Clock)
    monkeypatch.setattr(batch_claim, 'time', SimpleNamespace(
        time=lambda: TARGET.timestamp() + state.seconds,
        monotonic=lambda: state.seconds + 1000,
        sleep=sleep,
    ))
    monkeypatch.setattr(batch_claim, 'wait_until', wait_until)
    return state


class Client:
    token = 'SYNTHETIC'

    def __init__(self, clock, results):
        self.clock, self.results = clock, iter(results)
        self.calls, self.keys, self.closed = [], 0, False
        self.last = None

    def signing_key(self):
        self.keys += 1
        return '0123456789abcdef' if self.keys == 1 else 'fedcba9876543210'

    def submit(self, coupon, location, key, attempt):
        self.calls.append((self.clock.seconds, key, attempt))
        assert 0 <= self.clock.seconds < 15
        self.last = next(self.results, self.last)
        return dict(self.last)

    def close(self):
        self.closed = True


class Logger:
    def __init__(self):
        self.events = []

    def record(self, event, **fields):
        self.events.append((event, fields))


def dispatch(client):
    return batch_claim.dispatch([4], TARGET, '31,121', lambda: client, Logger())[0]


def test_warms_early_but_never_claims_before_target(clock):
    client = Client(clock, [
        {'state': 'business_rejected', 'code': 40000},
        {'state': 'sold_out', 'code': 40000},
        {'state': 'business_rejected', 'code': 59999},
    ])
    result = dispatch(client)
    assert clock.waits == [-2, 0]
    assert client.calls[0][0] == 0
    assert client.calls[-1][0] >= 14.7
    assert result['attempts'] == len(client.calls) > 70
    assert result['window_expired'] and client.closed
    assert clock.seconds == pytest.approx(15)


@pytest.mark.parametrize('now', [0, 14.9])
def test_launch_inside_window_starts_immediately(clock, now):
    clock.seconds = now
    client = Client(clock, [{'state': 'sold_out'}])
    assert dispatch(client)['window_expired']
    assert client.calls[0][0] == now and clock.waits == []


@pytest.mark.parametrize('now', [15, 16])
def test_expired_window_does_not_even_create_connection(clock, now):
    clock.seconds = now
    client = Client(clock, [])
    assert dispatch(client)['attempts'] == 0
    assert client.keys == 0 and client.calls == []


def test_success_stops_only_this_coupon_worker(clock):
    client = Client(clock, [{'state': 'business_rejected'}, {'state': 'success'}])
    result = dispatch(client)
    assert result['state'] == 'success' and result['attempts'] == 2
    assert not result['window_expired']


@pytest.mark.parametrize('failure', [
    {'state': 'business_rejected', 'code': 50001},
    {'state': 'business_rejected', 'code': 50008},
    {'state': 'business_rejected', 'code': 50014},
    {'state': 'http_error', 'http_status': 401},
    {'state': 'http_error', 'http_status': 403},
])
def test_login_rejection_stops(clock, failure):
    client = Client(clock, [failure])
    assert dispatch(client)['attempts'] == 1


def test_key_refresh_reused_and_only_once(clock):
    client = Client(clock, [
        {'state': 'signature_rejected', 'code': 40013},
        {'state': 'business_rejected'},
        {'state': 'signature_rejected', 'code': 40013},
    ])
    assert dispatch(client)['attempts'] == 3
    assert client.keys == 2  # Initial warmup plus one refresh.
    assert client.calls[0][1] != client.calls[1][1] == client.calls[2][1]


def test_http_rate_limit_stops_without_waiting(clock):
    client = Client(clock, [
        {'state': 'rate_limited', 'retry_after': '2'},
        {'state': 'rate_limited', 'retry_after': '100'},
    ])
    result = dispatch(client)
    assert result['stopped_reason'] == 'account_rate_limited'
    assert not result['window_expired']
    assert [call[0] for call in client.calls] == [0]
    assert clock.seconds == 0


def test_timeout_unknown_can_retry(clock):
    client = Client(clock, [{'state': 'transport_error_result_unknown'}, {'state': 'success'}])
    assert dispatch(client)['attempts'] == 2


def test_http_timeout_matches_remaining_window():
    client = SimpleNamespace(client=SimpleNamespace())
    batch_claim.bound_timeout(client, 0.1)
    assert client.client.timeout.read == 0.1
    batch_claim.bound_timeout(client, 50)
    assert client.client.timeout.read == 8


def test_plan_accepts_final_seconds_and_retains_platform_delay(clock):
    class Account:
        def profile(self):
            return {'is_address': True, 'is_certification': True, 'user_type_time': 2}

        def coupons(self):
            return [{'id': 4, 'money': 60, 'next_time': TARGET.isoformat()}]

    clock.seconds = 16
    assert batch_claim.plan(Account(), [4], True)['target'] == TARGET + timedelta(seconds=2)
    clock.seconds = 17
    with pytest.raises(ValueError, match='passed'):
        batch_claim.plan(Account(), [4], True)


@pytest.mark.parametrize('message,delay', [
    ('操作过于频繁，请1分钟后再试', 60),
    ('操作过于频繁，请一分钟后再试', 60),
    ('您点的过快，请让我缓口气啦~', 1),
    ('操作过于频繁', 1),
    ('请求参数错误', 0),
])
def test_http_200_business_rate_limit_is_recognized(message, delay):
    assert batch_claim.rate_limit_delay({
        'state': 'business_rejected', 'code': 40000, 'message': message,
    }) == delay


def test_minute_business_cooldown_stops_immediately(clock):
    client = Client(clock, [{
        'state': 'business_rejected', 'code': 40000,
        'message': '操作过于频繁，请1分钟后再试',
    }])
    result = dispatch(client)
    assert result['attempts'] == 1 and result['stopped_reason'] == 'account_rate_limited'
    assert clock.seconds == 0


def test_clicking_too_fast_stops_instead_of_waiting(clock):
    client = Client(clock, [
        {'state': 'business_rejected', 'code': 40000, 'message': '您点的过快，请让我缓口气啦~'},
        {'state': 'success'},
    ])
    assert dispatch(client)['stopped_reason'] == 'account_rate_limited'
    assert [call[0] for call in client.calls] == [0]
    assert clock.seconds == 0
