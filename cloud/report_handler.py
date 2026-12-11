"""Read-only, capability-protected report endpoint; no claim/session credentials."""
import hmac
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

CN = ZoneInfo('Asia/Shanghai')
PREFIX = os.environ.get('REPORT_STATE_PREFIX', '')
BUCKET = os.environ.get('REPORT_STATE_BUCKET', '')
SAFE = {'coupon_id', 'state', 'code', 'attempts', 'http_status',
        'window_expired', 'error_type', 'stopped_reason', 'rate_limit_evidence'}
HISTORY_SAFE = {'attempt', 'started_at', 'finished_at', 'lag_ms', 'elapsed_ms',
                'state', 'code', 'http_status', 'action', 'rate_limit_evidence',
                'retry_after_seconds', 'cooldown_seconds', 'cooldown_source'}


def response(status, payload):
    return {'statusCode': status, 'headers': {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer'},
        'isBase64Encoded': False, 'body': json.dumps(payload)}


def object_key(now):
    release = now.astimezone(CN).replace(hour=11, minute=0, second=0, microsecond=0)
    return PREFIX + str(int(release.timestamp())) + '.json.result.json'


def sanitize(data, now):
    target = datetime.fromisoformat(data['target']).astimezone(CN)
    if data.get('mode') != 'claim' or target.date() != now.astimezone(CN).date():
        raise ValueError('Report is not a current real claim')
    rows = data.get('results')
    if data.get('state') != 'completed' or not isinstance(rows, list):
        raise ValueError('Report is incomplete')
    if len(rows) != 2 or {r.get('coupon_id') for r in rows} != {4, 5}:
        raise ValueError('Unexpected coupons')
    return {'date': target.date().isoformat(), 'target': target.isoformat(),
            'state': 'report_available',
            'results': [{**{k: row[k] for k in SAFE if k in row},
                         'attempt_history': [{k: h[k] for k in HISTORY_SAFE if k in h}
                                             for h in row.get('attempt_history', [])[:3]]}
                        for row in rows]}


def read_report(key, context):
    if not BUCKET or not PREFIX.startswith('jingan-runs/') or not PREFIX.endswith('/'):
        raise ValueError('Configure report state bucket and prefix')
    import oss2
    c = context.credentials
    auth = oss2.StsAuth(c.access_key_id, c.access_key_secret, c.security_token)
    bucket = oss2.Bucket(auth, 'https://oss-cn-shanghai.aliyuncs.com', BUCKET,
                         connect_timeout=5)
    obj = bucket.get_object(key)
    raw = obj.read(65537)
    if len(raw) > 65536:
        raise ValueError('Report too large')
    return json.loads(raw)


def handler(event, context):
    try:
        event = json.loads(event) if isinstance(event, (bytes, str)) else event
        if not isinstance(event, dict):
            return response(400, {'state': 'invalid_request'})
        # FC timer/SDK invocation only. Public HTTP parameters/body never become
        # top-level mode; an HTTP requestContext must not enter this branch.
        internal = event
        if isinstance(event.get('payload'), str) and 'requestContext' not in event:
            internal = json.loads(event['payload'])
        if (isinstance(internal, dict) and internal.get('mode') == 'emit_mail_report'
                and 'requestContext' not in event and 'requestContext' not in internal):
            now = datetime.now(CN)
            try:
                payload = sanitize(read_report(object_key(now), context), now)
            except Exception:
                payload = {'date': now.date().isoformat(),
                           'state': 'result_unavailable_or_unconfirmed'}
            envelope = {'report_tag': 'JINGAN_COUPONS_RESULT_V1', 'mode': 'claim_report',
                        'report_id': now.date().isoformat() + ':primary',
                        'checked_at': now.isoformat(), **payload}
            print(json.dumps(envelope, ensure_ascii=False), flush=True)
            return envelope
        expected = os.environ.get('REPORT_ACCESS_KEY', '')
        supplied = (event.get('queryParameters') or {}).get('key', '')
        if len(expected) < 43 or not isinstance(supplied, str) or not hmac.compare_digest(expected, supplied):
            return response(403, {'state': 'forbidden'})
        method = ((event.get('requestContext') or {}).get('http') or {}).get('method')
        if method != 'GET':
            return response(405, {'state': 'method_not_allowed'})
        now = datetime.now(CN)
        try:
            payload = sanitize(read_report(object_key(now), context), now)
        except Exception:
            # Missing/failed reads never imply that no claim was attempted.
            return response(503, {'date': now.date().isoformat(),
                                  'state': 'result_unavailable_or_unconfirmed'})
        payload['checked_at'] = now.isoformat()
        return response(200, payload)
    except Exception:
        return response(400, {'state': 'invalid_request'})
