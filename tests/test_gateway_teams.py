"""Tests de identidad: claims del JWT -> usuario y equipo."""

import pytest

from gateway.teams import TeamResolutionError, caller_from_claims, parse_groups


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (["team-soporte", "admins"], ["team-soporte", "admins"]),  # JWT crudo (lista)
        ("team-soporte", ["team-soporte"]),  # un solo grupo
        ("team-soporte,admins", ["team-soporte", "admins"]),  # REST: separado por comas
        ("[team-soporte admins]", ["team-soporte", "admins"]),  # lista aplanada con corchetes
        ('["team-soporte","admins"]', ["team-soporte", "admins"]),  # JSON como texto
        (None, []),
        ("", []),
    ],
)
def test_parse_groups_handles_every_format(raw, expected):
    assert parse_groups(raw) == expected


def claims(**overrides):
    base = {"sub": "7f3e-9c21", "username": "ana-soporte", "cognito:groups": "team-soporte"}
    return {**base, **overrides}


def test_team_and_user_come_from_claims():
    caller = caller_from_claims(claims())

    assert caller.team_id == "soporte"
    assert caller.user_id == "7f3e-9c21"
    assert caller.username == "ana-soporte"


def test_non_team_groups_are_ignored():
    assert caller_from_claims(claims(**{"cognito:groups": "admins,team-demo"})).team_id == "demo"


@pytest.mark.parametrize(
    "groups",
    [
        None,  # sin grupos
        "admins",  # grupos, pero ninguno de equipo
        "team-",  # prefijo sin nombre
        "team-soporte,team-demo",  # ambiguo: ¿a quién se le cobra?
    ],
)
def test_user_must_belong_to_exactly_one_team(groups):
    with pytest.raises(TeamResolutionError):
        caller_from_claims(claims(**{"cognito:groups": groups}))


@pytest.mark.parametrize("bad", [None, {}, {"cognito:groups": "team-soporte"}])
def test_missing_identity_is_rejected(bad):
    with pytest.raises(TeamResolutionError):
        caller_from_claims(bad)
