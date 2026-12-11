"""Registro de prompts versionado (ADR-011).

Modelo en una sola tabla DynamoDB (`pk` = PROMPT#<id>):

    sk = META                  dueño (equipo), última versión (contador), quién lo creó
    sk = V#000001              versión INMUTABLE: plantilla, variables, hash, autor, fecha
    sk = ALIAS#prod            puntero a una versión (+ la anterior, para rollback)
    sk = LOG#<fecha>#<alias>   historial de movimientos de alias (solo se agrega, nunca se edita)

Todo lo que cambia estado va en una transacción con condiciones: si dos personas publican o
promueven a la vez, una gana y la otra recibe un conflicto en lugar de pisarse en silencio.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import boto3
from botocore.exceptions import ClientError

PROMPT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{2,63}$")
ALIAS_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
VARIABLE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
MAX_TEMPLATE_CHARS = 20_000
DEFAULT_ALIAS = "prod"
MAX_TX_RETRIES = 3


class PromptError(Exception):
    """Base de los errores del registro."""


class InvalidPromptError(PromptError):
    """Datos inválidos (id, alias, plantilla o referencia mal formados)."""


class PromptNotFoundError(PromptError):
    """No existe, o pertenece a otro equipo (no se distingue: no revela qué existe)."""


class ConflictError(PromptError):
    """Otro cambio llegó primero, o el estado actual no permite la operación."""


class RenderError(PromptError):
    """Las variables enviadas no coinciden con las de la plantilla."""


@dataclass(frozen=True)
class PromptRef:
    prompt_id: str
    alias: str | None = None
    version: int | None = None

    def __str__(self) -> str:
        return f"{self.prompt_id}@{self.alias if self.version is None else self.version}"


def parse_ref(ref: str) -> PromptRef:
    """`id` → alias prod · `id@staging` → alias · `id@3` → versión fija."""
    prompt_id, _, target = ref.partition("@")
    validate_prompt_id(prompt_id)
    target = target or DEFAULT_ALIAS
    if target.isdigit():
        return PromptRef(prompt_id, version=int(target))
    validate_alias(target)
    return PromptRef(prompt_id, alias=target)


def validate_prompt_id(prompt_id: str) -> None:
    if not PROMPT_ID_RE.match(prompt_id or ""):
        raise InvalidPromptError(
            "prompt_id inválido: minúsculas, números, '_' o '-', de 3 a 64 caracteres"
        )


def validate_alias(alias: str) -> None:
    if not ALIAS_RE.match(alias or ""):
        raise InvalidPromptError("alias inválido: minúsculas, números o '-', hasta 32 caracteres")


def extract_variables(template: str) -> list[str]:
    return sorted(set(VARIABLE_RE.findall(template)))


def render(template: str, variables: dict[str, str]) -> str:
    """Reemplaza `{{var}}` en UNA sola pasada.

    Estricto a propósito: falta una variable o sobra una (típico error de tipeo) → error.
    Al ser una sola pasada, si un valor trae `{{otra}}` (p. ej. texto del usuario) NO se
    vuelve a expandir: el contenido de las variables nunca se interpreta como plantilla.
    """
    expected = set(extract_variables(template))
    given = set(variables)
    if missing := expected - given:
        raise RenderError(f"Faltan variables: {sorted(missing)}")
    if extra := given - expected:
        raise RenderError(f"Variables que la plantilla no usa: {sorted(extra)}")
    bad = [k for k, v in variables.items() if not isinstance(v, str)]
    if bad:
        raise RenderError(f"Las variables deben ser texto: {sorted(bad)}")
    return VARIABLE_RE.sub(lambda m: variables[m.group(1)], template)


def content_hash(template: str, model_policy: str | None) -> str:
    return hashlib.sha256(f"{model_policy or ''}\x00{template}".encode()).hexdigest()


def _pk(prompt_id: str) -> str:
    return f"PROMPT#{prompt_id}"


def _vsk(version: int) -> str:
    return f"V#{version:06d}"  # con ceros: el orden de texto coincide con el numérico


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _plain(item: dict) -> dict:
    """Item de DynamoDB → dict para la API (Decimal → int, sin claves internas)."""
    out = {k: v for k, v in item.items() if k not in ("pk", "sk")}
    for key in ("version", "latest_version", "previous_version", "from_version", "to_version"):
        if out.get(key) is not None:
            out[key] = int(out[key])
    return out


class PromptRegistry:
    def __init__(self, table=None):
        self._table = table or boto3.resource("dynamodb").Table(os.environ["PROMPTS_TABLE"])
        # El cliente de un "resource" acepta tipos de Python (str, int) también en transacciones.
        self._client = self._table.meta.client

    # ---------- lectura ----------

    def _meta(self, prompt_id: str, team_id: str) -> dict | None:
        item = self._table.get_item(
            Key={"pk": _pk(prompt_id), "sk": "META"}, ConsistentRead=True
        ).get("Item")
        if item and item["team_id"] != team_id:
            raise PromptNotFoundError(f"No existe el prompt '{prompt_id}'")
        return item

    def _require_meta(self, prompt_id: str, team_id: str) -> dict:
        validate_prompt_id(prompt_id)
        meta = self._meta(prompt_id, team_id)
        if not meta:
            raise PromptNotFoundError(f"No existe el prompt '{prompt_id}'")
        return meta

    def _version_item(self, prompt_id: str, version: int) -> dict | None:
        return self._table.get_item(Key={"pk": _pk(prompt_id), "sk": _vsk(version)}).get("Item")

    def _alias_item(self, prompt_id: str, alias: str) -> dict | None:
        return self._table.get_item(
            Key={"pk": _pk(prompt_id), "sk": f"ALIAS#{alias}"}, ConsistentRead=True
        ).get("Item")

    def get_version(self, prompt_id: str, version: int, team_id: str) -> dict:
        self._require_meta(prompt_id, team_id)
        item = self._version_item(prompt_id, version)
        if not item:
            raise PromptNotFoundError(f"No existe la versión {version} de '{prompt_id}'")
        return _plain(item)

    def resolve(self, ref: str | PromptRef, team_id: str) -> dict:
        """`id@alias` o `id@N` → la versión concreta (lo que usa el gateway al ejecutar)."""
        ref = parse_ref(ref) if isinstance(ref, str) else ref
        if ref.version is not None:
            return self.get_version(ref.prompt_id, ref.version, team_id)
        self._require_meta(ref.prompt_id, team_id)
        alias = self._alias_item(ref.prompt_id, ref.alias)
        if not alias:
            raise PromptNotFoundError(f"'{ref.prompt_id}' no tiene alias '{ref.alias}'")
        return self.get_version(ref.prompt_id, int(alias["version"]), team_id)

    def describe(self, prompt_id: str, team_id: str) -> dict:
        """Resumen: dueño, versiones (sin el texto completo), alias e historial."""
        meta = self._require_meta(prompt_id, team_id)
        items, kwargs = [], {"KeyConditionExpression": "pk = :pk"}
        kwargs["ExpressionAttributeValues"] = {":pk": _pk(prompt_id)}
        while True:
            page = self._table.query(**kwargs)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        versions = [
            {k: v for k, v in _plain(i).items() if k != "template"}
            for i in items
            if i["sk"].startswith("V#")
        ]
        return {
            **_plain(meta),
            "prompt_id": prompt_id,
            "versions": versions,
            "aliases": {
                i["sk"].removeprefix("ALIAS#"): _plain(i)
                for i in items
                if i["sk"].startswith("ALIAS#")
            },
            "history": [_plain(i) for i in items if i["sk"].startswith("LOG#")],
        }

    # ---------- escritura ----------

    def create_version(
        self,
        prompt_id: str,
        template: str,
        *,
        team_id: str,
        author: str,
        description: str | None = None,
        model_policy: str | None = None,
    ) -> tuple[dict, bool]:
        """Publica una versión nueva. Devuelve (versión, creada).

        Idempotente: si el contenido es igual al de la última versión, devuelve esa
        (creada=False) en lugar de generar una copia con otro número.
        """
        validate_prompt_id(prompt_id)
        if not template or not template.strip():
            raise InvalidPromptError("La plantilla está vacía")
        if len(template) > MAX_TEMPLATE_CHARS:
            raise InvalidPromptError(f"La plantilla supera {MAX_TEMPLATE_CHARS} caracteres")
        digest = content_hash(template, model_policy)

        for _ in range(MAX_TX_RETRIES):
            meta = self._meta(prompt_id, team_id)
            latest = int(meta["latest_version"]) if meta else 0
            if latest:
                last = self._version_item(prompt_id, latest)
                if last and last["content_hash"] == digest:
                    return _plain(last), False

            version, now = latest + 1, _now()
            item = {
                "pk": _pk(prompt_id),
                "sk": _vsk(version),
                "prompt_id": prompt_id,
                "version": version,
                "team_id": team_id,
                "template": template,
                "variables": extract_variables(template),
                "content_hash": digest,
                "description": description,
                "model_policy": model_policy,
                "created_by": author,
                "created_at": now,
            }
            if meta:  # el contador avanza solo si nadie lo movió desde que lo leímos
                meta_update = {
                    "UpdateExpression": "SET latest_version = :new",
                    "ConditionExpression": "team_id = :team AND latest_version = :prev",
                    "ExpressionAttributeValues": {
                        ":new": version,
                        ":prev": latest,
                        ":team": team_id,
                    },
                }
            else:  # primera versión: el equipo que lo crea queda como dueño
                meta_update = {
                    "UpdateExpression": (
                        "SET latest_version = :new, team_id = :team, "
                        "created_by = :author, created_at = :now"
                    ),
                    "ConditionExpression": "attribute_not_exists(pk)",
                    "ExpressionAttributeValues": {
                        ":new": version,
                        ":team": team_id,
                        ":author": author,
                        ":now": now,
                    },
                }
            try:
                self._client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": self._table.name,
                                "Key": {"pk": _pk(prompt_id), "sk": "META"},
                                **meta_update,
                            }
                        },
                        {
                            "Put": {
                                "TableName": self._table.name,
                                "Item": item,
                                "ConditionExpression": "attribute_not_exists(pk)",
                            }
                        },
                    ]
                )
                return _plain(item), True
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                # Otro publicó al mismo tiempo: se relee y se reintenta con el número siguiente.
        raise ConflictError("Demasiados cambios concurrentes sobre el prompt, reintentá")

    def set_alias(
        self,
        prompt_id: str,
        alias: str,
        version: int,
        *,
        team_id: str,
        author: str,
        expected_version: int | None = None,
        action: str = "promote",
    ) -> dict:
        """Mueve el alias a `version`. Si se pasa `expected_version`, solo lo mueve si el alias
        sigue apuntando ahí (evita pisar a alguien que promovió entre tu lectura y tu escritura).
        """
        validate_alias(alias)
        self._require_meta(prompt_id, team_id)
        if not self._version_item(prompt_id, version):
            raise PromptNotFoundError(f"No existe la versión {version} de '{prompt_id}'")

        current = self._alias_item(prompt_id, alias)
        current_version = int(current["version"]) if current else None
        if expected_version is not None and current_version != expected_version:
            raise ConflictError(
                f"El alias '{alias}' apunta a {current_version}, no a {expected_version}"
            )
        if current_version == version:
            return _plain(current)

        now = _now()
        alias_item = {
            "pk": _pk(prompt_id),
            "sk": f"ALIAS#{alias}",
            "alias": alias,
            "version": version,
            "previous_version": current_version,
            "updated_by": author,
            "updated_at": now,
        }
        if current:
            condition = {
                "ConditionExpression": "version = :cur",
                "ExpressionAttributeValues": {":cur": current_version},
            }
        else:
            condition = {"ConditionExpression": "attribute_not_exists(pk)"}
        log_item = {
            "pk": _pk(prompt_id),
            "sk": f"LOG#{now}#{alias}",
            "alias": alias,
            "action": action,
            "from_version": current_version,
            "to_version": version,
            "by": author,
            "at": now,
        }
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {"Put": {"TableName": self._table.name, "Item": alias_item, **condition}},
                    {
                        "Put": {
                            "TableName": self._table.name,
                            "Item": log_item,
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            raise ConflictError(f"El alias '{alias}' cambió mientras tanto, reintentá") from exc
        return _plain(alias_item)

    def rollback(self, prompt_id: str, alias: str, *, team_id: str, author: str) -> dict:
        """Vuelve el alias a la versión anterior. No borra ni edita versiones: solo mueve el
        puntero (y queda en el historial). Dos rollbacks seguidos = volver a donde estaba."""
        validate_alias(alias)
        self._require_meta(prompt_id, team_id)
        current = self._alias_item(prompt_id, alias)
        if not current or current.get("previous_version") is None:
            raise ConflictError(f"El alias '{alias}' no tiene una versión anterior")
        return self.set_alias(
            prompt_id,
            alias,
            int(current["previous_version"]),
            team_id=team_id,
            author=author,
            expected_version=int(current["version"]),
            action="rollback",
        )
