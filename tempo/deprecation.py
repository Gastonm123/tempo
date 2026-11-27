"""Marca de API deprecada: sigue existiendo, pero el codigo vivo ya no la usa.

`tempo_deprecated` equivale a `warnings.deprecated` (PEP 702), que recien existe
en Python 3.13: emite un `DeprecationWarning` en cada llamada y deja el motivo en
`__deprecated__`. Los tests corren con `-W error::DeprecationWarning`, asi que si
el codigo vivo llama a algo deprecado, el test falla.
"""

from __future__ import annotations

import functools
import warnings
from collections.abc import Callable
from typing import ParamSpec, TypeVar

# Motivo comun de todo lo deprecado de proyectos.
PROJECTS_DEPRECATED = "las sesiones se registran a un cliente; los proyectos ya no se usan"

P = ParamSpec("P")
R = TypeVar("R")


def tempo_deprecated(reason: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            warnings.warn(f"{func.__qualname__} esta deprecado: {reason}",
                          DeprecationWarning, stacklevel=2)
            return func(*args, **kwargs)

        wrapper.__deprecated__ = reason  # type: ignore[attr-defined]
        return wrapper

    return decorate
