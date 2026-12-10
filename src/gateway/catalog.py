"""Catálogo de modelos y políticas, cargado desde los JSON de `config/`.

Se usa `Decimal` para precios y costos: los floats acumulan errores de redondeo y,
además, DynamoDB no acepta floats (exige Decimal).
"""

from __future__ import annotations

import json
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field

CONFIG_DIR = Path(__file__).parent / "config"
MILLION = Decimal(1_000_000)


class ModelInfo(BaseModel):
    model_id: str
    provider: str
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    supports_temperature: bool = True


class ModelPolicy(BaseModel):
    name: str
    models: list[str] = Field(min_length=1)
    max_tokens: int = Field(gt=0)


class UnknownPolicyError(KeyError):
    pass


@lru_cache
def load_models() -> dict[str, ModelInfo]:
    raw = json.loads((CONFIG_DIR / "models.json").read_text())
    return {mid: ModelInfo(model_id=mid, **info) for mid, info in raw["models"].items()}


@lru_cache
def load_policies() -> dict[str, ModelPolicy]:
    raw = json.loads((CONFIG_DIR / "policies.json").read_text())
    models = load_models()
    policies = {}
    for name, cfg in raw["policies"].items():
        policy = ModelPolicy(name=name, **cfg)
        missing = [m for m in policy.models if m not in models]
        if missing:
            raise ValueError(f"La política '{name}' usa modelos fuera del catálogo: {missing}")
        policies[name] = policy
    return policies


def get_policy(name: str) -> ModelPolicy:
    try:
        return load_policies()[name]
    except KeyError as exc:
        raise UnknownPolicyError(name) from exc


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int) -> Decimal:
    """Costo en USD de una llamada, según la tabla de precios del catálogo."""
    info = load_models()[model_id]
    cost = (
        Decimal(input_tokens) * info.input_per_mtok + Decimal(output_tokens) * info.output_per_mtok
    ) / MILLION
    return cost.quantize(Decimal("0.00000001"))
