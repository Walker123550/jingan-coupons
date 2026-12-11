"""Alibaba FC entry point. Read-only by default; cloud role supplies OSS credentials."""
import time
_IMPORT_STARTED = time.monotonic()
import hashlib
import json
import os
import threading
import uuid
from datetime import datetime, timedelta

import batch_claim
import jingan
from claim import wait_until

_invocation_lock = threading.Lock()
_IMPORT_MS = round((time.monotonic() - _IMPORT_STARTED) * 1000, 3)


def stay_until(target):
    """Keep the invocation alive until T+120; never extend the claim window."""
    wall_deadline = target.timestamp() + 120
    monotonic_deadline = time.monotonic() + max(0, wall_deadline - time.time())
    while (remaining := min(wall_deadline - time.time(),
                            monotonic_deadline - time.monotonic())) > 0:
        time.sleep(min(remaining, 30))


class CloudLog:
    def record(self, event, **fields):
        # Deliberately exclude API message strings, headers and coordinates.
        allowed = {'coupon_id', 'state', 'code', 'attempt', 'attempts', 'http_status',
                   'lag_ms', 'window_start', 'window_end', 'error_type', 'action',
                   'server_cooldown_seconds', 'window_expired', 'retry', 'stopped_reason'}
        print(json.dumps({'time': datetime.now(jingan.CN).isoformat(), 'event': event,
                          **{k: v for k, v in fields.items() if k in allowed}}), flush=True)


def event_mode(event):
    if isinstance(event, (bytes, str)):
        event = json.loads(event)
    if not isinstance(event, dict):
        raise ValueError('Event must be an object')
    if 'payload' in event:
        payload = event['payload']
        event = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(event, dict):
        raise ValueError('Payload must be an object')
    mode = event.get('mode', 'preflight')
    if mode not in {'preflight', 'rehearsal', 'claim', 'storage_check'}:
        raise ValueError('Unknown mode')
    return mode


def configuration():
    session = json.loads(os.environ['JINGAN_SESSION_JSON'])
    headers = session['headers']
    pairs = list(headers.items()) if isinstance(headers, dict) else headers
    allowed = {'token', 'wechatappid', 'user-agent', 'referer', 'content-type',
               'accept', 'accept-language'}
    if not isinstance(pairs, list) or any(
        not isinstance(p, (list, tuple)) or len(p) != 2 or
        not all(isinstance(v, str) for v in p) for p in pairs
    ):
        raise ValueError('Invalid session headers')
    if sum(k.lower() == 'token' and bool(v) for k, v in pairs) != 1:
        raise ValueError('Expected one nonempty token')
    headers = [(k, v) for k, v in pairs if k.lower() in allowed]
    location = jingan.parse_location(json.loads(os.environ['JINGAN_LOCATION_JSON']))
    seconds = int(os.environ.get('JINGAN_START_SECONDS', '0'))
    if seconds != 0:
        raise ValueError('Cloud claims must start at the official time; set JINGAN_START_SECONDS=0')
    return headers, location, seconds


class OssJournal:
    def __init__(self, context):
        import oss2
        credentials = context.credentials
        auth = oss2.StsAuth(credentials.access_key_id, credentials.access_key_secret,
                            credentials.security_token)
        self.bucket = oss2.Bucket(auth, 'https://oss-cn-shanghai.aliyuncs.com',
                                  os.environ['JINGAN_STATE_BUCKET'], connect_timeout=5)
        self.conflict = oss2.exceptions.ServerError

    def reserve(self, key):
        try:
            self.bucket.put_object(key, b'{"state":"reserved"}',
                                   headers={'x-oss-forbid-overwrite': 'true'})
            return True
        except self.conflict as exc:
            if exc.status == 409 and exc.code == 'FileAlreadyExists':
                return False
            raise

    def finish(self, key, result):
        self.bucket.put_object(key + '.result.json', json.dumps(result).encode())


def journal_key(selected):
    # Stable across token refreshes. This function is for one account only.
    label = os.environ.get('JINGAN_ACCOUNT_LABEL', 'primary')
    digest = hashlib.sha256(label.encode()).hexdigest()[:16]
    return 'jingan-runs/' + digest + '/' + str(int(selected['release'].timestamp())) + '.json'


def public_results(results):
    allowed = {'coupon_id', 'state', 'code', 'attempts', 'http_status',
               'window_expired', 'error_type', 'stopped_reason', 'attempt_history',
               'rate_limit_evidence', 'server_cooldown_seconds', 'diagnostic_message'}
    return [{k: v for k, v in row.items() if k in allowed} for row in results]


def run(event, context):
    mode = event_mode(event)
    if mode == 'storage_check':
        journal = OssJournal(context)
        key = 'jingan-runs/diagnostics/' + uuid.uuid4().hex + '.json'
        first, second = journal.reserve(key), journal.reserve(key)
        if not first or second:
            raise ValueError('Storage atomic reservation check failed')
        result = {'mode': mode, 'state': 'storage_check_ok',
                  'first_reserved': first, 'duplicate_blocked': not second}
        journal.finish(key, result)
        return result
    if mode == 'claim' and os.environ.get('JINGAN_ENABLE_SEND') != 'true':
        return {'state': 'sending_disabled', 'mode': mode}
    headers, location, start_seconds = configuration()
    batch_claim.START_SECONDS = start_seconds
    logger = CloudLog()
    factory = lambda: jingan.JinganClient(headers, proxy=None)
    started = time.monotonic()
    client = factory()
    try:
        selected = batch_claim.plan(client, [5, 4], send=mode != 'preflight')
        key = client.signing_key()
        for coupon in selected['coupons']:
            jingan.make_signature(client.token, key, coupon['id'], datetime.now(jingan.CN))
        summary = {'mode': mode, 'state': 'preflight_ok',
                   'module_import_ms': _IMPORT_MS,
                   'elapsed_ms': round((time.monotonic() - started) * 1000),
                   'interval_seconds_per_coupon': batch_claim.INTERVAL_SECONDS,
                   'account_interval_seconds': batch_claim.ACCOUNT_INTERVAL_SECONDS,
                   'strategy': 'priority_80_first_stop_after_one_success',
                   'first_submit_delay_ms': 10,
                   'gap_basis': 'previous_response_finished',
                   'coupon_priority': [5, 4],
                   'ready_at': datetime.now(jingan.CN).isoformat(),
                   'ready_lead_seconds': round(selected['target'].timestamp() - time.time(), 3),
                   'coupons': [{'id': c['id'], 'amount': c['money']} for c in selected['coupons']],
                   'target': selected['target'].isoformat(),
                   'window_start': (selected['target'] - timedelta(seconds=start_seconds)).isoformat(),
                   'window_end': (selected['target'] + timedelta(seconds=15)).isoformat(),
                   'active_until': (selected['target'] + timedelta(seconds=120)).isoformat()}
        # Catch accidental rule-ID changes before submitting anything.
        if {float(c['money']) for c in selected['coupons']} != {60.0, 80.0}:
            raise ValueError('Expected the 60 and 80 coupon rules')
        if mode == 'preflight':
            return summary
        now = datetime.now(jingan.CN)
        # Do not silently wait for hours or submit on a late invocation.
        start = selected['target'] - timedelta(seconds=start_seconds)
        if not 0 <= start.timestamp() - now.timestamp() <= 180:
            return {**summary, 'state': 'outside_start_window'}
        print(json.dumps({**summary, 'state': 'ready_waiting'}), flush=True)
        preflight = start - timedelta(seconds=20)
        if preflight > now:
            wait_until(preflight)
        fresh = batch_claim.plan(client, [5, 4], send=True)
        if fresh['target'] != selected['target']:
            raise ValueError('Release or account delay changed')
        if {(c['id'], float(c['money'])) for c in fresh['coupons']} != {
                (c['id'], float(c['money'])) for c in selected['coupons']}:
            raise ValueError('Coupon rules changed during preflight')
    finally:
        client.close()
    if mode == 'rehearsal':
        # Exercise connection/signature warmup and waiting, without calling submit.
        warm = factory()
        try:
            warm.signing_key()
            if start > datetime.now(jingan.CN):
                wait_until(start)
            result = {**summary, 'state': 'rehearsal_ok',
                      'lag_ms': round((time.time() - start.timestamp()) * 1000, 3)}
        finally:
            warm.close()
        print(json.dumps(result), flush=True)
        stay_until(selected['target'])
        return result
    journal = OssJournal(context)
    reservation = journal_key(selected)
    if not journal.reserve(reservation):
        return {**summary, 'state': 'already_reserved_no_claim'}
    # Reservation is never removed automatically, even on timeout/unknown outcome.
    results = batch_claim.dispatch([5, 4], selected['target'], location, factory, logger)
    result = {**summary, 'state': 'completed', 'results': public_results(results)}
    journal.finish(reservation, result)
    print(json.dumps(result), flush=True)
    stay_until(selected['target'])
    return result


def handler(event, context):
    if not _invocation_lock.acquire(blocking=False):
        return {'state': 'invocation_busy_no_claim'}
    try:
        result = run(event, context)
        print(json.dumps(result), flush=True)
        return result
    except Exception as exc:
        # SDK/network exceptions may embed credentials. Never print their strings.
        result = {'state': 'failed', 'error_type': type(exc).__name__}
        if isinstance(exc, jingan.ApiRejected):
            result.update(code=exc.code, login_required=exc.login_required)
        print(json.dumps(result), flush=True)
        return result
    finally:
        _invocation_lock.release()
