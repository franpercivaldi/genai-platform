"""Tests del router con botocore Stubber: simula respuestas de Bedrock sin red ni costo."""

from decimal import Decimal

import boto3
import pytest
from botocore.stub import ANY, Stubber

from gateway.catalog import ModelPolicy, estimate_cost, load_policies
from gateway.router import GatewayError, ModelRouter

POLICY = ModelPolicy(
    name="test",
    models=["us.anthropic.claude-haiku-5-5", "us.amazon.nova-micro-v1:0"],
    max_tokens=100,
)
MESSAGES = [{"role": "user", "content": [{"text": "hola"}]}]


def ok_response(text="respuesta", input_tokens=10, output_tokens=5):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "totalTokens": input_tokens + output_tokens,
        },
        "metrics": {"latencyMs": 100},
    }


@pytest.fixture
def stubbed():
    client = boto3.client("bedrock-runtime", region_name="us-east-1")
    with Stubber(client) as stubber:
        yield ModelRouter(bedrock_client=client), stubber
        stubber.assert_no_pending_responses()


def expected(model_id, **extra):
    params = {"modelId": model_id, "messages": MESSAGES, "inferenceConfig": ANY}
    params.update(extra)
    return params


def test_primary_model_answers(stubbed):
    router, stubber = stubbed
    stubber.add_response(
        "converse", ok_response("hola!"), expected("us.anthropic.claude-haiku-5-5")
    )

    result = router.converse(POLICY, MESSAGES)

    assert result.text == "hola!"
    assert result.model_id == "us.anthropic.claude-haiku-5-5"
    assert not result.used_fallback
    assert result.cost_usd == estimate_cost("us.anthropic.claude-haiku-5-5", 10, 5)


def test_throttling_falls_back_to_next_model(stubbed):
    router, stubber = stubbed
    stubber.add_client_error(
        "converse",
        "ThrottlingException",
        http_status_code=429,
        expected_params=expected("us.anthropic.claude-haiku-5-5"),
    )
    stubber.add_response(
        "converse", ok_response("desde nova"), expected("us.amazon.nova-micro-v1:0")
    )

    result = router.converse(POLICY, MESSAGES)

    assert result.model_id == "us.amazon.nova-micro-v1:0"
    assert result.used_fallback
    assert [a.error_code for a in result.attempts] == ["ThrottlingException", None]


def test_validation_error_does_not_fall_back(stubbed):
    router, stubber = stubbed
    stubber.add_client_error(
        "converse",
        "ValidationException",
        http_status_code=400,
        expected_params=expected("us.anthropic.claude-haiku-5-5"),
    )

    with pytest.raises(GatewayError) as exc_info:
        router.converse(POLICY, MESSAGES)

    assert exc_info.value.error_code == "ValidationException"
    assert len(exc_info.value.attempts) == 1


def test_all_models_failing_raises(stubbed):
    router, stubber = stubbed
    for model in POLICY.models:
        stubber.add_client_error(
            "converse",
            "ServiceUnavailableException",
            http_status_code=503,
            expected_params=expected(model),
        )

    with pytest.raises(GatewayError) as exc_info:
        router.converse(POLICY, MESSAGES)

    assert len(exc_info.value.attempts) == 2


def test_temperature_only_sent_to_models_that_accept_it(stubbed):
    router, stubber = stubbed
    stubber.add_client_error(
        "converse",
        "ThrottlingException",
        http_status_code=429,
        expected_params=expected(
            "us.anthropic.claude-haiku-5-5", inferenceConfig={"maxTokens": 100}
        ),
    )
    stubber.add_response(
        "converse",
        ok_response(),
        expected(
            "us.amazon.nova-micro-v1:0", inferenceConfig={"maxTokens": 100, "temperature": 0.2}
        ),
    )

    router.converse(POLICY, MESSAGES, temperature=0.2)


def test_text_extraction_ignores_non_text_blocks(stubbed):
    router, stubber = stubbed
    response = ok_response()
    response["output"]["message"]["content"] = [
        {"reasoningContent": {"reasoningText": {"text": ""}}},
        {"text": "parte 1 "},
        {"text": "parte 2"},
    ]
    stubber.add_response("converse", response, expected("us.anthropic.claude-haiku-5-5"))

    assert router.converse(POLICY, MESSAGES).text == "parte 1 parte 2"


def test_cost_uses_per_million_prices():
    # Nova Micro: 0.035 USD / 1M input, 0.14 USD / 1M output
    assert estimate_cost("us.amazon.nova-micro-v1:0", 1_000_000, 1_000_000) == Decimal("0.175")


def test_all_policies_reference_catalog_models():
    policies = load_policies()
    assert {"premium", "standard", "economy"} <= set(policies)
