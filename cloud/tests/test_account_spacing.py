from datetime import datetime, timedelta
import threading
import time
import pytest
import batch_claim as batch
import cloud_handler as cloud
import jingan


def test_business_code_alone_is_not_rate_limit():
    result={'state':'business_rejected','code':40000,'message':'ordinary rejection'}
    assert batch.rate_limit_delay(result)==0
    assert batch.rate_limit_evidence(result) is None


@pytest.mark.parametrize('message,evidence,delay', [
    ('请1分钟后再试','retry_after_one_minute',60),
    ('操作过于频繁','explicit_too_frequent_message',1)])
def test_explicit_rate_limit_has_safe_evidence(message,evidence,delay):
    result={'state':'business_rejected','code':40000,'message':message}
    assert batch.rate_limit_delay(result)==delay
    assert batch.rate_limit_evidence(result)==evidence
