#!/usr/bin/env python3
"""
TAC - Continuous Argumentation Technique
Main entry point for the application
GTK4 + libadwaita academic text writing assistant
"""

import sys
import os
import traceback
import warnings
from pathlib import Path

# Suppress various system warnings for cleaner output
warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", category=DeprecationWarning)

# Fix for AppImage (dead keys)
if os.environ.get('APPIMAGE'):
    os.environ['GTK_IM_MODULE'] = 'gtk-im-context-simple'

# Identifica o ambiente gráfico e o tipo de sessão
current_desktop = os.environ.get('XDG_CURRENT_DESKTOP', '')
session_type = os.environ.get('XDG_SESSION_TYPE', '').lower()

# Fix for dead keys/accents in different Desktop Environments
if current_desktop in ('Hyprland', 'niri'):
    os.environ.setdefault('GTK_IM_MODULE', 'gtk-im-context-simple')
elif current_desktop == 'KDE':
    if session_type == 'wayland':
        # KDE Plasma 6+ (Wayland default)
        os.environ.setdefault('GTK_IM_MODULE', 'gtk-im-context-simple')
    else:
        # Legacy KDE Plasma (X11)
        os.environ.setdefault('GTK_IM_MODULE', 'xim')


# Suppress GTK and enchant warnings via environment variables
os.environ.setdefault('G_MESSAGES_DEBUG', '')
os.environ.setdefault('MESA_GLTHREAD', 'false')

# Suppress libenchant broker warnings
import logging
enchant_logger = logging.getLogger('enchant.broker')
enchant_logger.setLevel(logging.ERROR)

# Setup path for imports
app_dir = Path(__file__).parent.resolve()
if str(app_dir) not in sys.path:
    sys.path.insert(0, str(app_dir))

# Import modules
# Leve: o utils/__init__.py não carrega mais o pacote core. Com isso, a
# verificação do gi logo abaixo volta a funcionar (antes o core.ai_assistant
# já tinha importado o gi antes de chegar aqui).
from utils.i18n import _

try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Gtk, Adw
except ImportError as e:
    print(_("Erro: Dependências necessárias não encontradas: {}").format(e))
    print(_("Por favor instale: python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adwaita-1"))
    sys.exit(1)


def check_dependencies():
    """Check if required GTK version is available"""
    try:
        if Gtk.get_major_version() < 4:
            print(_("Erro: GTK 4.0 ou superior é necessário"))
            return False
        return True
        
    except Exception as e:
        print(_("Erro ao verificar dependências: {}").format(e))
        return False


def main():
    """Main application entry point"""
    try:
        # Check dependencies
        if not check_dependencies():
            return 1
        
        # Import and run application
        # TacApplication.__init__ é leve: configuração, banco de dados,
        # corretor e a janela são criados em startup/activate, que só rodam
        # na instância primária. Uma segunda abertura apenas repassa o
        # pedido ao app já aberto (via D-Bus) e termina rápido.
        from application import TacApplication

        app = TacApplication()
        status = app.run(sys.argv)

        # Falha ao criar Config/ProjectManager no startup: mantém o código
        # de saída de erro que existia quando isso ficava no __init__.
        if getattr(app, 'startup_failed', False):
            return 1
        return status
        
    except KeyboardInterrupt:
        print("\n" + _("Aplicação interrompida pelo usuário."))
        return 0
    except Exception as e:
        print(_("Erro crítico durante a inicialização: {}").format(e))
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
