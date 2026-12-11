"""Capture ONLY a successful official profile GET, then refresh local cloud config."""
import json
import os
from pathlib import Path
import time

PRIVATE = Path(__file__).resolve().parent / 'private'
ALLOWED_HEADERS = {'token', 'wechatappid', 'user-agent', 'referer',
                   'content-type', 'accept', 'accept-language'}


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8') as output:
        os.chmod(temporary, 0o600)
        json.dump(value, output, ensure_ascii=False, indent=2)
    temporary.replace(path)


class Refresh:
    def request(self, flow):
        if flow.request.host == 'shgypsapi.linkingfit.club':
            save_json(PRIVATE / 'refresh-traffic.json', {
                'state': 'official_request_seen', 'time_unix': time.time(),
                'profile_request': flow.request.path.split('?')[0] == '/api/v1/user/info'})

    def response(self, flow):
        request, response = flow.request, flow.response
        if (request.host != 'shgypsapi.linkingfit.club' or request.method != 'GET'
                or request.path.split('?')[0] != '/api/v1/user/info'
                or not response or response.status_code != 200):
            return
        try:
            data = response.json()
            if data.get('code') != 20000 or not isinstance(data.get('data'), dict):
                save_json(PRIVATE / 'refresh-traffic.json', {
                    'state': 'profile_not_authenticated', 'time_unix': time.time(),
                    'response_code': data.get('code')})
                return
            headers = [(k, v) for k, v in request.headers.items(multi=True)
                       if k.lower() in ALLOWED_HEADERS]
            if sum(k.lower() == 'token' and bool(v) for k, v in headers) != 1:
                return
            # Keep the existing confirmed actual location. No profile body is saved.
            config_path = PRIVATE / 'cloud-env.json'
            config = json.loads(config_path.read_text(encoding='utf-8'))
            session = {'url': 'https://shgypsapi.linkingfit.club/api/v1/user/info',
                       'method': 'GET', 'headers': headers, 'body_base64': ''}
            config['JINGAN_SESSION_JSON'] = json.dumps(session, ensure_ascii=False)
            config['JINGAN_ENABLE_SEND'] = 'false'
            save_json(PRIVATE / 'session.json', session)
            save_json(config_path, config)
            save_json(PRIVATE / 'refresh-status.json',
                      {'state': 'session_refreshed', 'time_unix': time.time(),
                       'response_code': 20000})
            print('SESSION_REFRESHED: local cloud-env.json updated; no credentials printed', flush=True)
        except (ValueError, KeyError, OSError, TypeError):
            print('SESSION_REFRESH_FAILED: no credentials printed', flush=True)


addons = [Refresh()]
