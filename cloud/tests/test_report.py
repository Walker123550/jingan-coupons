import json
from datetime import datetime
import pytest
import report_handler as report


def test_report_removes_private_fields():
    now = datetime(2026,12,10,11,3,tzinfo=report.CN)
    data = {'mode':'claim','state':'completed','target':now.isoformat(),
            'Token':'SECRET', 'results':[
                {'coupon_id':4,'state':'success','attempts':1,'message':'SECRET'},
                {'coupon_id':5,'state':'result_unknown','attempts':2,'location':'SECRET'}]}
    result=report.sanitize(data,now)
    assert 'SECRET' not in json.dumps(result)
    assert result['results'][1]['state']=='result_unknown'
    data['mode']='preflight'
    with pytest.raises(ValueError): report.sanitize(data,now)


def test_unauthorized_request_does_not_read_oss(monkeypatch):
    monkeypatch.setenv('REPORT_ACCESS_KEY','a'*43)
    monkeypatch.setattr(report,'read_report',lambda *a:pytest.fail('OSS read'))
    assert report.handler({'queryParameters':{'key':'wrong'}},None)['statusCode']==403


def test_report_blocks_non_get_and_arbitrary_object_key(monkeypatch):
    monkeypatch.setenv('REPORT_ACCESS_KEY','a'*43)
    event={'queryParameters':{'key':'a'*43,'path':'private/session.json'},
           'requestContext':{'http':{'method':'POST'}}}
    monkeypatch.setattr(report,'read_report',lambda *a:pytest.fail('OSS read'))
    assert report.handler(event,None)['statusCode']==405
    assert report.object_key(datetime(2026,12,10,11,3,tzinfo=report.CN)).endswith('.json.result.json')


def test_missing_report_is_unconfirmed(monkeypatch):
    monkeypatch.setenv('REPORT_ACCESS_KEY','a'*43)
    def fail(*args): raise RuntimeError('SECRET')
    monkeypatch.setattr(report,'read_report',fail)
    result=report.handler({'queryParameters':{'key':'a'*43},
                           'requestContext':{'http':{'method':'GET'}}},None)
    assert result['statusCode']==503
    assert 'SECRET' not in result['body']
    assert 'unconfirmed' in result['body']
