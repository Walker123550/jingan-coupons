"""One account, one in-flight submission; stop after the first confirmed success."""
from datetime import datetime
import random
import time

import jingan

MAX_ATTEMPTS = 3
MAX_RECOVERIES = 2
WARMUP_SECONDS = 5
BACKOFF_SECONDS = 2.0
JITTER_SECONDS = 0.15
FIRST_SUBMIT_DELAY_SECONDS = 0.010


def decision(row, batch):
    if row.get('state') == 'success':
        return 'success'
    if row.get('code') in {50001, 50008, 50014} or row.get('http_status') in {401, 403}:
        return 'login_required'
    if batch.rate_limit_evidence(row):
        return 'cooldown'
    if row.get('state') in {'transport_error_result_unknown', 'unknown', 'http_error', 'result_unknown'}:
        return 'result_unknown'
    if row.get('state') == 'sold_out':
        return 'sold_out'
    if row.get('code') == 40013:
        return 'refresh_key'
    message = row.get('message', '')
    if row.get('code') == 40000 and any(t in message for t in ('尚未开始', '未到领取时间', '活动未开始')):
        return 'not_started'
    return 'business_rejected'


def dispatch(ids, target, location, factory, logger, batch):
    # Caller order is priority order. Never invent priority from the numeric ID.
    rows = {i: {'coupon_id': i, 'state': 'not_attempted', 'attempts': 0,
                'attempt_history': [], 'window_expired': False} for i in ids}
    end = target.timestamp() + batch.END_SECONDS
    client = None
    pending = False
    current = ids[0]
    stop = None
    recoveries = 0
    refreshed = False
    try:
        warm_at = target.timestamp() - WARMUP_SECONDS
        while time.time() < warm_at:
            time.sleep(min(warm_at - time.time(), 1))
        client = factory()
        batch.bound_timeout(client, min(2, max(.001, end - time.time())))
        key = client.signing_key()
        jingan.make_signature(client.token, key, current, datetime.now(jingan.CN))
        first_send = target.timestamp() + FIRST_SUBMIT_DELAY_SECONDS
        next_allowed = time.monotonic() + max(0, first_send - time.time())
        deadline = time.monotonic() + max(0, end - time.time())
        for coupon in ids:
            current = coupon
            while rows[coupon]['attempts'] < MAX_ATTEMPTS:
                left = min(deadline - time.monotonic(), end - time.time())
                if left <= 0:
                    stop = 'window_expired'
                    break
                gap = next_allowed - time.monotonic()
                if gap > 0:
                    time.sleep(min(gap, left))
                    continue
                if time.time() < first_send:
                    time.sleep(min(first_send - time.time(), left))
                    continue
                batch.bound_timeout(client, left)
                row = rows[coupon]
                row['attempts'] += 1
                started = time.monotonic()
                wall = time.time()
                pending = True
                result = client.submit(coupon, location, key, attempt=row['attempts'])
                pending = False
                finished = time.monotonic()
                action = decision(result, batch)
                evidence = batch.rate_limit_evidence(result)
                # Only JinganClient's separately sanitized diagnostic is persisted.
                safe = {k: result[k] for k in ('state', 'code', 'http_status', 'diagnostic_message') if k in result}
                history = {'attempt': row['attempts'], 'started_at': datetime.fromtimestamp(wall, jingan.CN).isoformat(),
                           'finished_at': datetime.now(jingan.CN).isoformat(),
                           'lag_ms': round((wall - target.timestamp()) * 1000, 3),
                           'elapsed_ms': round((finished - started) * 1000, 3), 'action': action, **safe}
                if evidence:
                    history['rate_limit_evidence'] = evidence
                header = result.get('retry_after')
                if header is not None:
                    history['retry_after_seconds'] = batch.retry_after_seconds(header)
                row.update(safe)
                row['attempt_history'].append(history)
                if evidence:
                    row['rate_limit_evidence'] = evidence
                logger.record('claim_attempt_result', coupon_id=coupon, **history)
                # The response must have completed before the account gap begins.
                next_allowed = finished + batch.ACCOUNT_INTERVAL_SECONDS
                if action == 'success':
                    stop = 'at_least_one_success'
                    break
                if action in {'login_required', 'result_unknown'}:
                    stop = action
                    break
                if action == 'cooldown':
                    if recoveries >= MAX_RECOVERIES:
                        stop = 'rate_limit_recovery_budget_exhausted'
                        break
                    fallback = BACKOFF_SECONDS * (2 ** recoveries)
                    explicit = batch.rate_limit_delay(result) if evidence == 'retry_after_one_minute' else 0
                    if header is not None:
                        explicit = max(explicit, batch.retry_after_seconds(header))
                    cooldown = max(fallback, explicit) + random.uniform(0, JITTER_SECONDS)
                    history.update(cooldown_seconds=cooldown,
                                   cooldown_source='server_hint' if explicit else 'client_backoff')
                    recoveries += 1
                    next_allowed = max(next_allowed, finished + cooldown)
                    if next_allowed >= deadline:
                        stop = 'cooldown_exceeds_window'
                        break
                    # Preserve priority for one recovery; exhausted attempts advance
                    # to the next coupon only after the same account cooldown.
                    continue
                if action == 'refresh_key':
                    if refreshed:
                        row['stopped_reason'] = 'signature_rejected_after_refresh'
                        break
                    refreshed = True
                    batch.bound_timeout(client, max(.001, end - time.time()))
                    key = client.signing_key()
                    next_allowed = max(next_allowed, time.monotonic() + batch.ACCOUNT_INTERVAL_SECONDS)
                    continue
                if action == 'not_started':
                    continue
                # Sold out / eligibility / unknown business rejection: no blind retry.
                row['stopped_reason'] = action
                break
            if stop:
                break
            rows[coupon].setdefault('stopped_reason', 'attempt_budget_exhausted')
    except Exception as exc:
        rows[current].update(state='result_unknown' if pending else 'preparation_failed_no_claim',
                             error_type=type(exc).__name__)
        stop = 'result_unknown' if pending else 'preparation_failed'
    finally:
        if client:
            client.close()
    for row in rows.values():
        row.setdefault('stopped_reason', stop or 'priority_finished')
        row['window_expired'] = time.time() >= end
    return [rows[i] for i in ids]
