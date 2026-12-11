"""Prewarm two connections; stagger and serialize account claims until T+15s."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import json
import math
from pathlib import Path
import sys
import threading
import time

import httpx
import jingan
from claim import target_time, wait_until
from process_lock import SingleInstanceLock, LockBusy


START_SECONDS = 0
END_SECONDS = 15
INTERVAL_SECONDS = 0.3
ACCOUNT_INTERVAL_SECONDS = 1.1


def rate_limit_evidence(result):
    """Return a fixed diagnostic label; never persist arbitrary API messages."""
    if result.get('state') == 'rate_limited':
        return 'http_429'
    message = str(result.get('message', ''))
    if '1分钟后再试' in message or '一分钟后再试' in message:
        return 'retry_after_one_minute'
    if '点的过快' in message or '操作过于频繁' in message:
        return 'explicit_too_frequent_message'
    return None


def rate_limit_delay(result):
    if result.get('state') == 'rate_limited':
        return max(INTERVAL_SECONDS, retry_after_seconds(result.get('retry_after')))
    message = str(result.get('message', ''))
    if '1分钟后再试' in message or '一分钟后再试' in message:
        return 60.0
    if '点的过快' in message or '操作过于频繁' in message:
        return 1.0
    return 0.0


def retry_after_seconds(value):
    if value is None:
        return 1.0
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else 1.0
    except (TypeError, ValueError):
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return 1.0


def bound_timeout(client, seconds):
    # Compatible with the existing jingan.py; no other source update is needed.
    http_client = getattr(client, 'client', None)
    if http_client is not None:
        http_client.timeout = httpx.Timeout(max(0.001, min(8.0, seconds)))


def plan(client, ids, send=False, at=None):
    profile = client.profile()
    if not profile.get('is_address') or not profile.get('is_certification'):
        raise ValueError('Complete real name and address in official mini-program first')
    delay = jingan.account_delay(profile.get('user_type_time', -1))
    available = {c['id']: c for c in client.coupons()}
    if len(ids) != len(set(ids)) or not 1 <= len(ids) <= 2:
        raise ValueError('Choose one or two distinct coupon IDs')
    if any(i not in available for i in ids):
        raise ValueError('Coupon rule does not exist in current official list')
    releases = [target_time(available[i]['next_time']) for i in ids]
    if len({r.timestamp() for r in releases}) != 1:
        raise ValueError('Selected coupons have different release times')
    release = releases[0]
    if at and target_time(at).timestamp() != release.timestamp():
        raise ValueError('Explicit time must match the current official release')
    now = datetime.now(jingan.CN)
    if now.timestamp() >= release.timestamp() + delay + END_SECONDS:
        raise ValueError('Release time has passed')
    if send and not at and release.astimezone(jingan.CN).date() != now.date():
        raise ValueError('Next release is not today; refusing to silently wait for another day')
    return {'release': release, 'target': release + timedelta(seconds=delay),
            'delay': delay, 'coupons': [available[i] for i in ids]}


def dispatch(ids, target, location, factory, logger):
    import priority_dispatch
    return priority_dispatch.dispatch(ids, target, location, factory, logger, sys.modules[__name__])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coupons', type=int, nargs='+', default=[5, 4])
    parser.add_argument('--send', action='store_true')
    parser.add_argument('--at', help='Explicit release time, required when starting a day early')
    parser.add_argument('--proxy', default=None)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parent,
                        help='Existing project containing private/session.json')
    args = parser.parse_args()
    jingan.ROOT = args.project.resolve()
    # Log beside this entry point, leaving a read-only source project untouched on dry runs.
    logger = jingan.RunLog(Path(__file__).resolve().parent / 'private/runs')
    jingan.RUN_LOG = logger
    logger.record('run_started', command='claim', send=args.send, coupon_ids=args.coupons)
    print(json.dumps({'log_file': str(logger.path)}), flush=True)
    lock = None
    try:
        if args.send:
            # Same lock as the single-coupon entry point, including across WSL/Windows.
            lock = SingleInstanceLock(jingan.ROOT / 'private/claim.lock')
            lock.acquire()
        proxy = jingan.resolve_proxy(args.proxy)
        headers = jingan.read_headers()
        client = jingan.JinganClient(headers, proxy=proxy)
        try:
            selected = plan(client, args.coupons, args.send, args.at)
            location = jingan.parse_location(json.loads(
                (jingan.ROOT / 'private/location.json').read_text(encoding='utf-8')))
            key = client.signing_key()
            for coupon_id in args.coupons:
                jingan.make_signature(client.token, key, coupon_id, datetime.now(jingan.CN))
            print(json.dumps({'mode': 'send' if args.send else 'dry_run',
                              'coupons': [{'id': c['id'], 'amount': c['money']}
                                          for c in selected['coupons']],
                              'at': selected['target'].isoformat(),
                              'window_start': (selected['target'] - timedelta(seconds=START_SECONDS)).isoformat(),
                              'window_end': (selected['target'] + timedelta(seconds=END_SECONDS)).isoformat(),
                              'interval_seconds': INTERVAL_SECONDS,
                              'warmup_at': (selected['target'] - timedelta(seconds=2)).isoformat(),
                              'delay_seconds': selected['delay'],
                              'signature_validated': True, 'actual_location_configured': True},
                             ensure_ascii=False), flush=True)
            if not args.send:
                logger.record('dry_run_completed', coupon_ids=args.coupons)
                return 0
            preflight = selected['target'] - timedelta(seconds=START_SECONDS + 20)
            if preflight > datetime.now(jingan.CN):
                wait_until(preflight)
            fresh = plan(client, args.coupons, True, args.at)
            if fresh['target'] != selected['target']:
                raise ValueError('Account delay or official release changed; cancelled')
            logger.record('preflight_completed', coupon_ids=args.coupons,
                          target=selected['target'].isoformat())
        finally:
            client.close()
        # Workers log timing/results; the existing submit method's audit stays disabled
        # here to prevent two threads writing through its non-locking global logger.
        jingan.RUN_LOG = None
        results = dispatch(args.coupons, selected['target'], location,
                           lambda: jingan.JinganClient(headers, proxy=proxy), logger)
        print(json.dumps({'results': results}, ensure_ascii=False), flush=True)
        return 0 if all(r['state'] == 'success' for r in results) else 2
    except LockBusy:
        print(json.dumps({'state': 'another_claim_process_is_running'}), flush=True)
        return 3
    except (OSError, ValueError, KeyError, httpx.HTTPError) as exc:
        jingan.RUN_LOG = logger
        jingan.report_error(exc)
        return 1
    except KeyboardInterrupt:
        logger.record('run_cancelled')
        return 130
    finally:
        jingan.RUN_LOG = None
        if lock:
            lock.close()


if __name__ == '__main__':
    sys.exit(main())
