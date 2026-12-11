"""Tests del registro de prompts (DynamoDB simulado con moto)."""

import pytest

from prompts.registry import (
    ConflictError,
    InvalidPromptError,
    PromptNotFoundError,
    PromptRef,
    PromptRegistry,
    RenderError,
    extract_variables,
    parse_ref,
    render,
)

T1 = "Sos el asistente de {{banco}}. Respondé en {{idioma}}."
T2 = "Sos el asistente de {{banco}}. Respondé en {{idioma}}, en no más de 3 oraciones."


@pytest.fixture
def reg(prompts_table):
    return PromptRegistry(table=prompts_table)


def publish(reg, template=T1, team="soporte", **kwargs):
    return reg.create_version("soporte_base", template, team_id=team, author="ana", **kwargs)


# ---------- funciones puras ----------


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("soporte_base", PromptRef("soporte_base", alias="prod")),
        ("soporte_base@staging", PromptRef("soporte_base", alias="staging")),
        ("soporte_base@3", PromptRef("soporte_base", version=3)),
    ],
)
def test_parse_ref(ref, expected):
    assert parse_ref(ref) == expected


@pytest.mark.parametrize("ref", ["", "A", "xy@prod", "soporte base", "soporte_base@PROD", "../etc"])
def test_parse_ref_rejects_garbage(ref):
    with pytest.raises(InvalidPromptError):
        parse_ref(ref)


def test_extract_variables():
    assert extract_variables("{{ a }} {{b}} {{a}}") == ["a", "b"]


def test_render_replaces_variables():
    assert render(T1, {"banco": "Banco Demo", "idioma": "español"}) == (
        "Sos el asistente de Banco Demo. Respondé en español."
    )


def test_render_is_strict():
    with pytest.raises(RenderError, match="Faltan"):
        render(T1, {"banco": "Banco Demo"})
    with pytest.raises(RenderError, match="no usa"):
        render(T1, {"banco": "x", "idioma": "y", "idoma": "typo"})


def test_render_does_not_expand_values():
    """Texto del usuario con `{{...}}` no se interpreta como plantilla (una sola pasada)."""
    out = render("Hola {{nombre}}", {"nombre": "{{secreto}}"})
    assert out == "Hola {{secreto}}"


# ---------- versiones ----------


def test_first_version_sets_owner(reg):
    version, created = publish(reg, description="inicial", model_policy="economy")

    assert created is True
    assert version["version"] == 1
    assert version["variables"] == ["banco", "idioma"]
    assert version["created_by"] == "ana"
    assert len(version["content_hash"]) == 64
    assert reg.describe("soporte_base", "soporte")["team_id"] == "soporte"


def test_versions_are_numbered_and_immutable(reg):
    publish(reg, T1)
    v2, created = publish(reg, T2)

    assert created is True
    assert v2["version"] == 2
    assert reg.get_version("soporte_base", 1, "soporte")["template"] == T1
    assert reg.get_version("soporte_base", 2, "soporte")["template"] == T2


def test_same_content_does_not_create_new_version(reg):
    publish(reg, T1)
    again, created = publish(reg, T1)

    assert created is False
    assert again["version"] == 1
    assert len(reg.describe("soporte_base", "soporte")["versions"]) == 1


def test_other_team_cannot_see_or_publish(reg):
    publish(reg, T1, team="soporte")

    with pytest.raises(PromptNotFoundError):
        reg.describe("soporte_base", "demo")
    with pytest.raises(PromptNotFoundError):
        publish(reg, T2, team="demo")
    with pytest.raises(PromptNotFoundError):
        reg.resolve("soporte_base@1", "demo")


def test_empty_template_is_rejected(reg):
    with pytest.raises(InvalidPromptError):
        publish(reg, "   ")


def test_concurrent_publish_retries_with_next_number(reg, prompts_table, monkeypatch):
    """Si otro publica entre la lectura y la escritura, la transacción falla y se reintenta."""
    publish(reg, T1)
    other = PromptRegistry(table=prompts_table)
    original = reg._meta
    calls = {"n": 0}

    def racing_meta(prompt_id, team_id):
        meta = original(prompt_id, team_id)
        if calls["n"] == 0:  # justo después de leer, "otra persona" publica la v2
            calls["n"] += 1
            other.create_version(prompt_id, "otra cosa", team_id="soporte", author="beto")
        return meta

    monkeypatch.setattr(reg, "_meta", racing_meta)
    version, created = publish(reg, T2)

    assert created is True
    assert version["version"] == 3  # no pisó la v2 de beto
    assert reg.get_version("soporte_base", 2, "soporte")["created_by"] == "beto"


# ---------- alias, rollback, resolución ----------


def test_promote_resolve_and_rollback(reg):
    publish(reg, T1)
    publish(reg, T2)

    reg.set_alias("soporte_base", "prod", 1, team_id="soporte", author="ana")
    assert reg.resolve("soporte_base@prod", "soporte")["version"] == 1
    assert reg.resolve("soporte_base", "soporte")["version"] == 1  # prod por defecto

    moved = reg.set_alias("soporte_base", "prod", 2, team_id="soporte", author="ana")
    assert moved["previous_version"] == 1
    assert reg.resolve("soporte_base@prod", "soporte")["template"] == T2

    back = reg.rollback("soporte_base", "prod", team_id="soporte", author="beto")
    assert back["version"] == 1
    assert reg.resolve("soporte_base@prod", "soporte")["template"] == T1

    history = reg.describe("soporte_base", "soporte")["history"]
    assert [(h["action"], h["from_version"], h["to_version"]) for h in history] == [
        ("promote", None, 1),
        ("promote", 1, 2),
        ("rollback", 2, 1),
    ]
    assert history[-1]["by"] == "beto"


def test_promote_to_missing_version_is_404(reg):
    publish(reg, T1)
    with pytest.raises(PromptNotFoundError):
        reg.set_alias("soporte_base", "prod", 7, team_id="soporte", author="ana")


def test_expected_version_mismatch_is_conflict(reg):
    publish(reg, T1)
    publish(reg, T2)
    reg.set_alias("soporte_base", "prod", 1, team_id="soporte", author="ana")

    with pytest.raises(ConflictError):
        reg.set_alias(
            "soporte_base", "prod", 2, team_id="soporte", author="ana", expected_version=2
        )
    assert reg.resolve("soporte_base@prod", "soporte")["version"] == 1


def test_rollback_without_previous_is_conflict(reg):
    publish(reg, T1)
    reg.set_alias("soporte_base", "prod", 1, team_id="soporte", author="ana")
    with pytest.raises(ConflictError):
        reg.rollback("soporte_base", "prod", team_id="soporte", author="ana")


def test_promote_same_version_is_noop(reg):
    publish(reg, T1)
    reg.set_alias("soporte_base", "prod", 1, team_id="soporte", author="ana")
    reg.set_alias("soporte_base", "prod", 1, team_id="soporte", author="ana")
    assert len(reg.describe("soporte_base", "soporte")["history"]) == 1


def test_resolve_missing_alias_is_404(reg):
    publish(reg, T1)
    with pytest.raises(PromptNotFoundError):
        reg.resolve("soporte_base@staging", "soporte")
