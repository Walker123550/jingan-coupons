import json
from types import SimpleNamespace

import pytest
import refresh_capture as capture


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, 'PRIVATE', tmp_path)
    original = {'JINGAN_LOCATION_JSON':'CONFIRMED_LOCATION', 'JINGAN_ENABLE_SEND':'true'}
    (tmp_path/'cloud-env.json').write_text(json.dumps(original))
    class Headers:
        def items(self, **kw): return [('Token','TEST_SECRET'),('Cookie','DROP_ME'),('WeChatAppId','5')]
    request = SimpleNamespace(host='shgypsapi.linkingfit.club', method='GET',
                              path='/api/v1/user/info', headers=Headers())
    response = SimpleNamespace(status_code=200, json=lambda:{'code':20000,'data':{'private':'DO_NOT_SAVE'}})
    return tmp_path, SimpleNamespace(request=request,response=response)


def test_success_updates_session_without_profile_or_location_changes(setup, capsys):
    root, flow = setup
    capture.Refresh().response(flow)
    config = json.loads((root/'cloud-env.json').read_text())
    session = json.loads(config['JINGAN_SESSION_JSON'])
    assert config['JINGAN_LOCATION_JSON']=='CONFIRMED_LOCATION'
    assert config['JINGAN_ENABLE_SEND']=='false'
    assert session['headers']==[['Token','TEST_SECRET'],['WeChatAppId','5']]
    for path in root.iterdir():
        assert 'DO_NOT_SAVE' not in path.read_text()
    assert 'TEST_SECRET' not in capsys.readouterr().out


@pytest.mark.parametrize('attribute,value', [('host','other.example'),('method','POST'),('path','/api/v1/coupon')])
def test_unrelated_traffic_never_saves_a_session(setup, attribute, value):
    root, flow = setup
    setattr(flow.request,attribute,value)
    capture.Refresh().response(flow)
    assert not (root/'session.json').exists()


def test_rejected_profile_never_replaces_session(setup):
    root, flow = setup
    flow.response.json=lambda:{'code':50001,'data':{}}
    capture.Refresh().response(flow)
    assert not (root/'session.json').exists()


def test_real_mitmproxy_response_refreshes_session(setup):
    from mitmproxy.http import Response
    root, flow = setup
    flow.response = Response.make(200, json.dumps({'code':20000,'data':{}}).encode(),
                                  {'Content-Type':'application/json'})
    capture.Refresh().response(flow)
    assert json.loads((root/'refresh-status.json').read_text())['state']=='session_refreshed'


def test_request_diagnostics_do_not_store_headers(setup):
    root, flow = setup
    capture.Refresh().request(flow)
    saved = (root/'refresh-traffic.json').read_text()
    assert 'official_request_seen' in saved and 'TEST_SECRET' not in saved
