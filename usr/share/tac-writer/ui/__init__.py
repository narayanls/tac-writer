"""
TAC UI Package
User interface components for the TAC application using GTK4 and libadwaita

Os nomes abaixo continuam disponíveis via ``from ui import X``, mas só são
importados quando alguém os pede (PEP 562). Importar ``ui.main_window``
deixa de executar ``components`` e ``dialogs`` só por causa deste arquivo.
"""

import importlib

# nome público -> submódulo que o define
_LAZY_EXPORTS = {
    # Main window
    'MainWindow': 'main_window',

    # Components
    'ParagraphEditor': 'components',
    'TextEditor': 'components',
    'ProjectListWidget': 'components',
    'WelcomeView': 'components',

    # Dialogs
    'NewProjectDialog': 'dialogs',
    'ExportDialog': 'dialogs',
    'PreferencesDialog': 'dialogs',
    'AboutDialog': 'dialogs',
    'BackupManagerDialog': 'dialogs',
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name):
    if name == '__version__':
        from core.config import Config
        return Config.APP_VERSION

    submodule = _LAZY_EXPORTS.get(name)
    if submodule is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    value = getattr(importlib.import_module(f'.{submodule}', __name__), name)
    globals()[name] = value  # próximas consultas não passam mais por aqui
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__) | {'__version__'})
