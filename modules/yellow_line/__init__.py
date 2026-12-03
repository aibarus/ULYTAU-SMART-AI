"""Yellow Line Guard module (markings 1.4, 1.10, 1.17)."""
from __future__ import annotations

from .module import YellowLineModule


def create_module() -> YellowLineModule:
    return YellowLineModule()


__all__ = ["create_module", "YellowLineModule"]
