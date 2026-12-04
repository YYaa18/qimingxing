from __future__ import annotations

from pathlib import Path

import httpx
import yaml
from fastapi.testclient import TestClient

from brain.config import AppConfig, ProfileConfig, get_sanitized_settings, load_config, save_settings_to_yaml
from brain.main import create_app
from brain.providers import StepFunAdapter, resolve_provider_adapter


def _profile(model: str = "step-5", effort: str = "") -> ProfileConfig:
    return ProfileConfig(
        name="step_chat",
        label="StepFun",
        provider="openai_compatible",
        provider_id="stepfun",
        model=model,
        base_url="https://api.stepfun.com/step_plan/v1",
        api_key="sk-step-test",
        reasoning_effort=effort,
    )


def test_stepfun_adapter_resolution_and_request_shape() -> None:
    cfg = AppConfig()
    cfg.stepfun.reasoning_effort = "medium"
    profile = _profile()
    adapter = resolve_provider_adapter(profile)
    assert isinstance(adapter, StepFunAdapter)
    request = adapter.build_request(
        [{"role": "user", "content": "hi"}], [], profile, cfg
    )
    assert request.url == "https://api.stepfun.com/step_plan/v1/chat/completions"
    assert request.body["reasoning_effort"] == "medium"
    assert request.body["temperature"] == profile.temperature
    assert "thinking" not in request.body
    assert all(message["role"] != "latest_reminder" for message in request.body["messages"])


def test_stepfun_route_effort_overrides_global_and_none_omits() -> None:
    cfg = AppConfig()
    cfg.stepfun.reasoning_effort = "low"
    request = resolve_provider_adapter(_profile(effort="high")).build_request(
        [{"role": "user", "content": "hi"}], [], _profile(effort="high"), cfg
    )
    assert request.body["reasoning_effort"] == "high"
    request = resolve_provider_adapter(_profile(effort="none")).build_request(
        [{"role": "user", "content": "hi"}], [], _profile(effort="none"), cfg
    )
    assert "reasoning_effort" not in request.body


def test_stepfun_effort_is_normalized_per_model() -> None:
    cfg = AppConfig()
    cases = [
        ("step-5", "max", "max"),
        ("step-5", "xhigh", "xhigh"),
        ("step-5-preview", "max", "high"),
        ("step-3.7-flash", "xhigh", "high"),
        ("step-router-v1", "max", "high"),
        ("step-3.5-flash-2603", "medium", "high"),
        ("step-3.5-flash-2603", "low", "low"),
    ]
    for model, configured, expected in cases:
        cfg.stepfun.reasoning_effort = configured
        request = resolve_provider_adapter(_profile(model=model)).build_request(
            [{"role": "user", "content": "hi"}], [], _profile(model=model), cfg
        )
        assert request.body["reasoning_effort"] == expected


def test_stepfun_config_round_trip_and_invalid_fallback(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"stepfun": {"reasoning_effort": "MAX"}}), encoding="utf-8"
    )
    cfg = load_config(config_path)
    assert cfg.stepfun.reasoning_effort == "max"
    assert get_sanitized_settings(cfg)["stepfun"] == {"reasoning_effort": "max"}

    save_settings_to_yaml(
        {"stepfun": {"reasoning_effort": "medium"}}, config_path=config_path
    )
    assert load_config(config_path).stepfun.reasoning_effort == "medium"
    save_settings_to_yaml(
        {"stepfun": {"reasoning_effort": "invalid"}}, config_path=config_path
    )
    assert load_config(config_path).stepfun.reasoning_effort == "medium"


def _usage_payload() -> dict:
    return {
        "schema_version": 1,
        "observed_at_ms": 1767196800000,
        "scope": "personal_account",
        "plan": {
            "state": "known",
            "family": "token",
            "name": "Token-Plus",
            "subscription": {"id": "123", "expires_at_ms": 1769875200000},
        },
        "quota": {
            "state": "known",
            "allowed": True,
            "credit_buckets": [
                {
                    "type": "subscription",
                    "total": "1600000000",
                    "remaining": "983000000",
                    "used_percent": 38.5625,
                    "resets_at_ms": None,
                    "expires_at_ms": 1769875200000,
                }
            ],
        },
    }


def test_stepfun_usage_endpoint_returns_credit_progress_without_key(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["stepfun"].api_key = "sk-step-secret"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert str(request.url) == "https://api.stepfun.com/step_plan/v1/usage"
        assert request.headers["Authorization"] == "Bearer sk-step-secret"
        return httpx.Response(200, json=_usage_payload())

    app = create_app(config=cfg, probe_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/api/config/stepfun/usage")
    assert response.status_code == 200
    assert "sk-step-secret" not in response.text
    body = response.json()
    assert body["ok"] is True
    assert body["plan"]["name"] == "Token-Plus"
    assert body["quota"]["credit_buckets"][0]["remaining"] == 983000000
    assert body["quota"]["credit_buckets"][0]["used_percent"] == 38.5625
    assert len(seen) == 1


def test_stepfun_usage_endpoint_handles_missing_key_and_unauthorized(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["stepfun"].api_key = ""
    app = create_app(config=cfg)
    with TestClient(app) as client:
        missing = client.get("/api/config/stepfun/usage")
    assert missing.json()["error_code"] == "MISSING_API_KEY"

    cfg.providers["stepfun"].api_key = "sk-step-secret"
    app = create_app(
        config=cfg,
        probe_transport=httpx.MockTransport(lambda request: httpx.Response(401, json={"error": "bad key"})),
    )
    with TestClient(app) as client:
        unauthorized = client.get("/api/config/stepfun/usage")
    assert unauthorized.json()["error_code"] == "INVALID_API_KEY"
    assert "sk-step-secret" not in unauthorized.text


def test_stepfun_usage_endpoint_rejects_non_loopback(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    app = create_app(config=cfg)
    with TestClient(app, client=("198.51.100.10", 50000)) as client:
        response = client.get("/api/config/stepfun/usage")
    assert response.status_code == 403


def test_deepseek_balance_endpoint_returns_available_balance_without_key(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["deepseek"].api_key = "sk-deepseek-secret"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert str(request.url) == "https://api.deepseek.com/user/balance"
        assert request.headers["Authorization"] == "Bearer sk-deepseek-secret"
        return httpx.Response(
            200,
            json={
                "is_available": True,
                "balance_infos": [
                    {
                        "currency": "CNY",
                        "total_balance": "88.50",
                        "granted_balance": "12.00",
                        "topped_up_balance": "76.50",
                    }
                ],
            },
        )

    app = create_app(config=cfg, probe_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/api/config/deepseek/balance")
    assert response.status_code == 200
    assert "sk-deepseek-secret" not in response.text
    body = response.json()
    assert body["ok"] is True
    assert body["is_available"] is True
    assert body["balance_infos"] == [
        {
            "currency": "CNY",
            "total_balance": 88.5,
            "granted_balance": 12.0,
            "topped_up_balance": 76.5,
        }
    ]
    assert len(seen) == 1


def test_deepseek_balance_endpoint_handles_missing_key_and_unauthorized(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["deepseek"].api_key = ""
    app = create_app(config=cfg)
    with TestClient(app) as client:
        missing = client.get("/api/config/deepseek/balance")
    assert missing.json()["error_code"] == "MISSING_API_KEY"

    cfg.providers["deepseek"].api_key = "sk-deepseek-secret"
    app = create_app(
        config=cfg,
        probe_transport=httpx.MockTransport(lambda request: httpx.Response(401, json={"error": "bad key"})),
    )
    with TestClient(app) as client:
        unauthorized = client.get("/api/config/deepseek/balance")
    assert unauthorized.json()["error_code"] == "INVALID_API_KEY"
    assert "sk-deepseek-secret" not in unauthorized.text


def test_deepseek_balance_endpoint_rejects_non_loopback(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    app = create_app(config=cfg)
    with TestClient(app, client=("198.51.100.10", 50000)) as client:
        response = client.get("/api/config/deepseek/balance")
    assert response.status_code == 403


def test_auxiliary_usage_endpoints_tolerate_malformed_payloads(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["stepfun"].api_key = "sk-step-secret"
    cfg.providers["deepseek"].api_key = "sk-deepseek-secret"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/usage"):
            return httpx.Response(
                200,
                json={
                    "quota": {
                        "credit_buckets": 123,
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "is_available": True,
                "balance_infos": {
                    "currency": "CNY",
                    "total_balance": "NaN",
                },
            },
        )

    app = create_app(config=cfg, probe_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        usage = client.get("/api/config/stepfun/usage")
        balance = client.get("/api/config/deepseek/balance")
    assert usage.status_code == 200
    assert usage.json()["quota"]["credit_buckets"] == []
    assert balance.status_code == 200
    assert balance.json()["balance_infos"] == []


def test_auxiliary_usage_endpoints_reject_non_finite_numbers(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["stepfun"].api_key = "sk-step-secret"
    cfg.providers["deepseek"].api_key = "sk-deepseek-secret"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/usage"):
            return httpx.Response(
                200,
                json={
                    "quota": {
                        "credit_buckets": [{
                            "type": "subscription",
                            "total": "NaN",
                            "remaining": "Infinity",
                            "used_percent": "NaN",
                        }]
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "is_available": True,
                "balance_infos": [{
                    "currency": "CNY",
                    "total_balance": "Infinity",
                    "granted_balance": "NaN",
                    "topped_up_balance": "12.50",
                }],
            },
        )

    app = create_app(config=cfg, probe_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        usage = client.get("/api/config/stepfun/usage").json()
        balance = client.get("/api/config/deepseek/balance").json()
    assert usage["quota"]["credit_buckets"][0]["total"] == 0
    assert usage["quota"]["credit_buckets"][0]["remaining"] == 0
    assert usage["quota"]["credit_buckets"][0]["used_percent"] == 0
    assert balance["balance_infos"][0]["total_balance"] == 0
    assert balance["balance_infos"][0]["granted_balance"] == 0
    assert balance["balance_infos"][0]["topped_up_balance"] == 12.5


def test_deepseek_balance_invalid_base_url_returns_error_not_500(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.providers["deepseek"].api_key = "sk-deepseek-secret"
    cfg.providers["deepseek"].base_url = "http://[invalid"
    app = create_app(config=cfg)
    with TestClient(app) as client:
        response = client.get("/api/config/deepseek/balance")
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error_code"] == "NETWORK_ERROR"
