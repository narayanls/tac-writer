"""
TAC Core Package
Core functionality for the TAC application including models, services and configuration

Os nomes abaixo continuam disponíveis via ``from core import X``, mas só são
importados quando alguém os pede (PEP 562). Assim, importar qualquer
submódulo (``core.config``, ``core.secret_store``...) não arrasta junto
``services`` e ``ai_assistant`` com suas dependências pesadas
(reportlab, pylatex, requests, pypdf).
"""

import importlib

# nome público -> submódulo que o define
_LAZY_EXPORTS = {
    # Configuration
    'Config': 'config',

    # Models
    'Project': 'models',
    'Paragraph': 'models',
    'ParagraphType': 'models',
    'DocumentTemplate': 'models',
    'ACADEMIC_ESSAY_TEMPLATE': 'models',
    'DEFAULT_TEMPLATES': 'models',

    # Services
    'ProjectManager': 'services',
    'ExportService': 'services',
    'WritingAiAssistant': 'ai_assistant',
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name):
    if name == '__version__':
        from .config import Config
        return Config.APP_VERSION

    submodule = _LAZY_EXPORTS.get(name)
    if submodule is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    value = getattr(importlib.import_module(f'.{submodule}', __name__), name)
    globals()[name] = value  # próximas consultas não passam mais por aqui
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__) | {'__version__'})
