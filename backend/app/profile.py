"""Perfiles de descripción por petición: «Breu» y «Extensa» (estudio de creadores).

Un perfil son los ajustes del motor que cambian en una ejecución concreta sin tocar `config.py`:
se activa con un `ContextVar` (cada tarea e hilo hereda el suyo, como la ficha de contexto) y el
nombre del perfil entra en los parámetros de la caché, así que cada perfil tiene su propia caché.

- Breu: solo atenuación (nunca pausa ni micropausa), solo importancia >= 2 (más los momentos clave),
  huecos de al menos 2 s y densidad baja (objetivo 3 AD/min, máximo 5).
- Extensa: pausas permitidas, también micropausas más largas y frecuentes, importancia 1 admitida
  y densidad alta (objetivo 6,5 AD/min, máximo 10).

Sin perfil activo (`None`) todo vale lo que dice `config.py`: es el comportamiento de siempre.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator

from . import config


@dataclass(frozen=True)
class Profile:
    name: str
    pauses: bool  # ¿se permite parar el vídeo (pausa y micropausa)?
    micro_pauses: bool
    min_importance: int  # importancia mínima de un evento no clave
    min_gap: float | None  # None: el de config.min_gap()
    target_per_min: float
    max_per_min: float
    micro_pause_max_seconds: float
    micro_pause_interval: float


BRIEF = Profile("brief", pauses=False, micro_pauses=False, min_importance=2, min_gap=2.0,
                target_per_min=3.0, max_per_min=5.0,
                micro_pause_max_seconds=config.MICRO_PAUSE_MAX_SECONDS,
                micro_pause_interval=config.MICRO_PAUSE_INTERVAL_SECONDS)
EXTENDED = Profile("extended", pauses=True, micro_pauses=True, min_importance=1, min_gap=None,
                   target_per_min=6.5, max_per_min=10.0, micro_pause_max_seconds=6.0,
                   micro_pause_interval=6.0)
PROFILES: dict[str, Profile] = {p.name: p for p in (BRIEF, EXTENDED)}

ACTIVE: ContextVar[Profile | None] = ContextVar("descriu_profile", default=None)


def get(name: str) -> Profile:
    """Perfil por nombre; ValueError si no existe."""
    try:
        return PROFILES[name]
    except KeyError:
        raise ValueError(f"perfil desconocido: {name!r}") from None


@contextmanager
def use(name: str | None) -> Iterator[Profile | None]:
    """Activa un perfil (o ninguno, con None) mientras dure el bloque."""
    profile = get(name) if name else None
    token = ACTIVE.set(profile)
    try:
        yield profile
    finally:
        ACTIVE.reset(token)


def pauses_allowed() -> bool:
    p = ACTIVE.get()
    return p is None or p.pauses


def micro_pauses_allowed() -> bool:
    p = ACTIVE.get()
    return p is None or p.micro_pauses


def min_importance() -> int:
    p = ACTIVE.get()
    return 0 if p is None else p.min_importance


def min_gap() -> float:
    p = ACTIVE.get()
    return config.min_gap() if p is None or p.min_gap is None else p.min_gap


def target_per_min() -> float:
    p = ACTIVE.get()
    return config.AD_TARGET_PER_MIN if p is None else p.target_per_min


def max_per_min() -> float:
    p = ACTIVE.get()
    return config.AD_MAX_PER_MIN if p is None else p.max_per_min


def micro_pause_max_seconds() -> float:
    p = ACTIVE.get()
    return config.MICRO_PAUSE_MAX_SECONDS if p is None else p.micro_pause_max_seconds


def micro_pause_interval() -> float:
    p = ACTIVE.get()
    return config.MICRO_PAUSE_INTERVAL_SECONDS if p is None else p.micro_pause_interval


def min_gap_for(name: str | None) -> float:
    """Hueco mínimo para un perfil por nombre (sin activarlo)."""
    p = get(name) if name else None
    return config.min_gap() if p is None or p.min_gap is None else p.min_gap
