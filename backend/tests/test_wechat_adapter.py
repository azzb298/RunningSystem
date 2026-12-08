import httpx
import pytest

from app import auth
from app.config import Settings
from app.errors import ApiError


@pytest.mark.parametrize(
    "case,expected",
    [
        ("ok", None),
        ("bad_code", 401),
        ("invalid_json", 401),
        ("timeout", 503),
        ("http_error", 503),
    ],
)
def test_wechat_exchange_with_offline_transport(case, expected, monkeypatch):
    real_client = httpx.Client
    settings = Settings(
        _env_file=None,
        wechat_app_id="fixture-app-id",
        wechat_app_secret="fixture-secret-not-live",
        token_signing_key="fixture-key-not-live",
    )

    def handle(request):
        assert request.url.host == "api.weixin.qq.com"
        assert request.url.params["grant_type"] == "authorization_code"
        if case == "timeout":
            raise httpx.ReadTimeout("fixture timeout")
        if case == "http_error":
            return httpx.Response(503)
        if case == "invalid_json":
            return httpx.Response(200, text="invalid")
        if case == "bad_code":
            return httpx.Response(200, json={"errcode": 40029})
        return httpx.Response(
            200,
            json={
                "openid": "fixture-openid-not-live",
                "session_key": "discard-this-key",
            },
        )

    monkeypatch.setattr(
        auth.httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw),
    )
    if expected:
        with pytest.raises(ApiError) as error:
            auth.exchange_wechat_code(settings, "fixture-code")
        assert error.value.status == expected
        assert "fixture-secret" not in error.value.message
    else:
        subject = auth.exchange_wechat_code(settings, "fixture-code")
        assert subject.startswith("wechat:") and "fixture-openid" not in subject
        assert len(subject) == len("wechat:") + 64
