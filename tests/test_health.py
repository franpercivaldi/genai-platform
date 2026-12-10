import json
from dataclasses import dataclass

from health.app import handler


@dataclass
class FakeContext:
    function_name: str = "health"
    memory_limit_in_mb: int = 128
    invoked_function_arn: str = "arn:aws:lambda:us-east-1:000000000000:function:health"
    aws_request_id: str = "test-request"


def test_health_returns_ok(monkeypatch):
    monkeypatch.setenv("ENV", "test")

    response = handler({}, FakeContext())

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "status": "ok",
        "service": "genai-platform",
        "env": "test",
    }
