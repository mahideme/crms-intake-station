"""Server errors reach staff in plain words (crms_desktop/messages.py)."""

import httpx
import pytest

from crms_desktop.messages import friendly_error
from crms_service_client import CRMSApiError, CRMSServiceClient


def _client(status, body):
    c = CRMSServiceClient("http://127.0.0.1:8000")
    c._client = httpx.Client(base_url="http://127.0.0.1:8000",
                             transport=httpx.MockTransport(lambda req: httpx.Response(status, json=body)))
    return c


@pytest.mark.parametrize("detail, words", [
    ("Invalid credentials", "Wrong user name or password."),
    ("Insufficient role permission", "Your account can't do this"),
])
def test_server_detail_is_translated(detail, words):
    with pytest.raises(CRMSApiError) as err:
        _client(401, {"detail": detail}).login("u", "p")
    assert err.value.detail == detail
    assert friendly_error(err.value)[0].startswith(words)


def test_field_errors_are_plain():
    body = {"detail": [{"type": "string_pattern_mismatch", "loc": ["body", "area_code"], "msg": "String should"}]}
    with pytest.raises(CRMSApiError) as err:
        _client(422, body).create_area("ABCDE", "R")
    assert friendly_error(err.value)[0] == "Please check what you typed:\narea code: is not in the right format"
