"""Tests del resolver API key -> equipo (API Gateway simulado con botocore Stubber)."""

import boto3
import pytest
from botocore.stub import Stubber

from gateway.teams import TeamResolutionError, TeamResolver


@pytest.fixture
def apigw():
    client = boto3.client("apigateway", region_name="us-east-1")
    with Stubber(client) as stub:
        yield client, stub


def key_response(tags: dict, enabled: bool = True) -> dict:
    return {"id": "k1", "name": "genai-platform-dev-soporte", "enabled": enabled, "tags": tags}


EXPECTED = {"apiKey": "k1", "includeValue": False}


def test_team_comes_from_key_tag(apigw):
    client, stub = apigw
    stub.add_response("get_api_key", key_response({"team": "soporte"}), EXPECTED)

    assert TeamResolver(client).team_for("k1") == "soporte"


def test_result_is_cached(apigw):
    client, stub = apigw
    stub.add_response("get_api_key", key_response({"team": "soporte"}), EXPECTED)
    resolver = TeamResolver(client)

    resolver.team_for("k1")
    resolver.team_for("k1")  # si no usara el caché, el Stubber fallaría (una sola respuesta)

    stub.assert_no_pending_responses()


def test_expired_cache_asks_again(apigw):
    client, stub = apigw
    stub.add_response("get_api_key", key_response({"team": "soporte"}), EXPECTED)
    stub.add_response("get_api_key", key_response({"team": "cobranzas"}), EXPECTED)
    resolver = TeamResolver(client, ttl_seconds=0)

    assert resolver.team_for("k1") == "soporte"
    assert resolver.team_for("k1") == "cobranzas"


@pytest.mark.parametrize("api_key_id", [None, ""])
def test_missing_key_is_rejected(apigw, api_key_id):
    client, _ = apigw

    with pytest.raises(TeamResolutionError):
        TeamResolver(client).team_for(api_key_id)


def test_key_without_team_tag_is_rejected(apigw):
    client, stub = apigw
    stub.add_response("get_api_key", key_response({"project": "genai-platform"}), EXPECTED)

    with pytest.raises(TeamResolutionError):
        TeamResolver(client).team_for("k1")


def test_disabled_key_is_rejected(apigw):
    client, stub = apigw
    stub.add_response("get_api_key", key_response({"team": "soporte"}, enabled=False), EXPECTED)

    with pytest.raises(TeamResolutionError):
        TeamResolver(client).team_for("k1")


def test_unknown_key_is_rejected(apigw):
    client, stub = apigw
    stub.add_client_error("get_api_key", "NotFoundException", http_status_code=404)

    with pytest.raises(TeamResolutionError):
        TeamResolver(client).team_for("k1")
