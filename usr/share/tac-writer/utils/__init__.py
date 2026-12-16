"""
TAC Utils Package
Utility functions and helper classes for the TAC application

``_`` (tradução) é carregado na hora, porque é minúsculo e usado em todo lugar.
Os helpers e ``__version__`` só são importados quando alguém os pede (PEP 562).
Antes, este arquivo importava ``core.config`` e, com ele, o pacote ``core``
inteiro — e isso acontecia já na primeira linha de import do main.py
(``from utils.i18n import _``).
"""

import importlib

from .i18n import _

# nome público -> submódulo que o define
_LAZY_EXPORTS = {
    'FileHelper': 'helpers',
    'TextHelper': 'helpers',
    'ValidationHelper': 'helpers',
    'FormatHelper': 'helpers',
    'DebugHelper': 'helpers',
}

__all__ = list(_LAZY_EXPORTS) + ['_']


def __getattr__(name):
    if name == '__version__':
        try:
            from core.config import Config
            return Config.APP_VERSION
        except ImportError:
            return 'unknown'

    submodule = _LAZY_EXPORTS.get(name)
    if submodule is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    value = getattr(importlib.import_module(f'.{submodule}', __name__), name)
    globals()[name] = value  # próximas consultas não passam mais por aqui
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__) | {'__version__'})
