import json
from datetime import datetime
import pytest
import report_handler as report


def result():
    now=datetime.now(report.CN)
    return {'mode':'claim','state':'completed','target':now.isoformat(),
            'Token':'SECRET','results':[
                {'coupon_id':5,'state':'success','attempts':1,'message':'SECRET'},
                {'coupon_id':4,'state':'not_attempted','attempts':0,'diagnostic_message':'SECRET'}]}


@pytest.mark.parametrize('event', [
    {'mode':'emit_mail_report'},
    {'payload':'{"mode":"emit_mail_report"}'},
    b'{"mode":"emit_mail_report"}'])
def test_internal_report_reads_only_current_result(monkeypatch,capsys,event):
    calls=[]
    monkeypatch.setattr(report,'read_report',lambda key,context:calls.append(key) or result())
    row=report.handler(event,None)
    assert row['mode']=='claim_report' and row['report_tag']=='JINGAN_COUPONS_RESULT_V1'
    assert row['results'][0]['state']=='success'
    assert len(calls)==1 and calls[0].endswith('.json.result.json')
    assert 'SECRET' not in json.dumps(row)+capsys.readouterr().out


def test_public_http_cannot_enter_internal_mode(monkeypatch,capsys):
    monkeypatch.setattr(report,'read_report',lambda *args:pytest.fail('OSS read'))
    row=report.handler({'mode':'emit_mail_report','requestContext':{'http':{'method':'GET'}},
                        'queryParameters':{'mode':'emit_mail_report'}},None)
    assert row['statusCode']==403
    assert 'JINGAN_COUPONS_RESULT_V1' not in capsys.readouterr().out


def test_absent_report_is_unconfirmed_not_failed_claim(monkeypatch,capsys):
    def fail(*args): raise RuntimeError('SECRET')
    monkeypatch.setattr(report,'read_report',fail)
    row=report.handler({'mode':'emit_mail_report'},None)
    assert row['state']=='result_unavailable_or_unconfirmed'
    assert 'SECRET' not in capsys.readouterr().out
