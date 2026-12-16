"""
TAC Application Class

Main application controller using GTK4 and libadwaita
"""

# Standard library imports
import gettext
import locale
import os
import warnings
import traceback

# Third-party imports
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Gtk, Adw, Gio, Gdk, GLib

from importlib.util import find_spec

# Local imports
#
# Só o mínimo é importado aqui. Config, ProjectManager, MainWindow (e, com
# ela, components/dialogs) e o enchant são carregados em _on_startup() e
# _on_activate(), que só rodam na instância primária. Quando o app já está
# aberto e o usuário o abre de novo, o segundo processo apenas repassa o
# pedido via D-Bus ao primeiro e termina — sem pagar esses imports nem
# abrir banco de dados.
from utils.i18n import _

# Disponibilidade do corretor ortográfico.
# Os módulos não são executados aqui: find_spec só verifica se existem.
# O enchant é importado de fato em _check_spell_dependencies().
ENCHANT_AVAILABLE = find_spec('enchant') is not None
SPELL_CHECK_AVAILABLE = find_spec('gtkspellcheck') is not None
enchant = None


def setup_system_localization():
    """
    Configure automatic localization based on system locale
    for PyGTKSpellcheck and GTK translations
    """
    
    # Available languages mapping for spellchecker
    SPELLCHECK_LANGUAGES = ['pt_BR', 'en_US', 'en_GB', 'es_ES', 'fr_FR', 'de_DE', 'it_IT']
    FALLBACK_LANGUAGE = 'en_GB'
    
    def detect_system_locale():
        """Detect system locale using multiple sources"""
        
        # Method 1: Environment variables (gettext priority order)
        for env_var in ['LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'LANG']:
            locale_str = os.environ.get(env_var, '').strip()
            if locale_str:
                # Extract first language from list (format: pt_BR:pt:en)
                first_locale = locale_str.split(':')[0]
                if first_locale:
                    return first_locale
        
        # Method 2: locale.getdefaultlocale()
        try:
            default_locale, _ = locale.getdefaultlocale()
            if default_locale:
                return default_locale
        except Exception:
            pass
        
        # Method 3: locale.setlocale with empty string (user's default)
        try:
            current_locale = locale.setlocale(locale.LC_MESSAGES, '')
            if current_locale and current_locale != 'C':
                return current_locale
        except Exception:
            pass
        
        return None
    
    def map_locale_to_spellcheck_language(detected_locale):
        """Map system locale to available spellchecker language"""
        
        if not detected_locale:
            return FALLBACK_LANGUAGE
        
        # Normalize format: pt-BR -> pt_BR, pt.utf8 -> pt
        normalized = detected_locale.replace('-', '_').split('.')[0]
        
        # Direct verification
        if normalized in SPELLCHECK_LANGUAGES:
            return normalized
        
        # Map by language code (first two characters)
        language_code = normalized.split('_')[0].lower()
        
        language_mapping = {
            'pt': 'pt_BR',     # Portuguese -> Brazilian Portuguese
            'en': 'en_GB',     # English -> British English (specified fallback)
            'es': 'es_ES',     # Spanish -> Spain Spanish
            'fr': 'fr_FR',     # French -> France French
            'de': 'de_DE',     # German -> Germany German
            'it': 'it_IT',     # Italian -> Italy Italian
        }
        
        mapped_language = language_mapping.get(language_code, FALLBACK_LANGUAGE)
        return mapped_language
    
    # Detect system locale
    system_locale = detect_system_locale()
    target_language = map_locale_to_spellcheck_language(system_locale)
    
    # Configure system locale
    try:
        # Configure locale using automatic detection
        locale.setlocale(locale.LC_ALL, '')
    except locale.Error as e:
        # Fallback to C locale
        try:
            locale.setlocale(locale.LC_ALL, 'C.UTF-8')
        except locale.Error:
            try:
                locale.setlocale(locale.LC_ALL, 'C')
            except locale.Error as fallback_error:
                print(_("Aviso: Não foi possível definir localidade do sistema: {}").format(fallback_error))
    
    # Configure environment variables for GTK/GSpell translations
    detected_language = target_language.split('_')[0]  # pt_BR -> pt
    detected_country = target_language  # keep full format
    
    os.environ['LANGUAGE'] = f"{detected_country}:{detected_language}:en"
    os.environ['LC_MESSAGES'] = f"{detected_country}.UTF-8"
    
    # Configure gettext for system libraries (including PyGTKSpellcheck)
    try:
        # Configure known translation domains
        domains_to_configure = [
            'gedit',        # Gedit editor
            'gspell-1',     # GSpell (spell checking library)
            'gtkspell',     # Alternative GTKSpell
            'gtk30',        # GTK 3.0
            'gtk40',        # GTK 4.0
            'glib20',       # GLib
        ]
        
        for domain in domains_to_configure:
            try:
                gettext.bindtextdomain(domain, '/usr/share/locale')
            except Exception:
                pass 
    
    except Exception:
        pass  
    
    return target_language

# Call configuration function
DETECTED_SPELLCHECK_LANGUAGE = setup_system_localization()


class TacApplication(Adw.Application):
    """Main TAC application class"""
    
    def __init__(self):
        super().__init__(
            application_id='io.github.narayanls.tacwriter',
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS
        )
        GLib.set_prgname('io.github.narayanls.tacwriter')
        
        # Suppress various system warnings for cleaner output
        self._suppress_warnings()
        
        # Application components
        # Criados em _on_startup(), só na instância primária.
        self.config = None
        self.project_manager = None
        self.main_window = None

        # Fica True se Config/ProjectManager falharem no startup; o activate
        # então encerra o app e o main.py devolve código de saída 1.
        self.startup_failed = False
        
        # Connect signals
        self.connect('activate', self._on_activate)
        self.connect('startup', self._on_startup)

    def _init_core_services(self):
        """
        Cria configuração, banco de dados e verifica o corretor.

        Antes isso acontecia no __init__, ou seja, também na instância
        secundária, que só existe para repassar o pedido ao app já aberto.
        """
        from core.config import Config
        from core.services import ProjectManager

        self.config = Config()
        self.project_manager = ProjectManager()

        # Check spell checking availability
        self._check_spell_dependencies()
    
    def _suppress_warnings(self):
        """Suppress system warnings for cleaner output"""
        
        # Suppress mesa OpenGL warnings
        os.environ.setdefault('MESA_GLTHREAD', 'false')
        
        # Suppress GTK debug messages
        os.environ.setdefault('G_MESSAGES_DEBUG', '')
        
        
    def _check_spell_dependencies(self):
        """Check and configure spell checking dependencies"""
        global ENCHANT_AVAILABLE, enchant

        if not SPELL_CHECK_AVAILABLE:
            print(_("PyGTKSpellcheck não instalado - desativando verificação ortográfica"))
            self.config.set_spell_check_enabled(False)
            return
        
        if ENCHANT_AVAILABLE and enchant is None:
            try:
                import enchant
            except ImportError:
                ENCHANT_AVAILABLE = False

        if not ENCHANT_AVAILABLE:
            print(_("Backend Enchant não disponível - desativando verificação ortográfica"))
            self.config.set_spell_check_enabled(False)
            return
        
        try:
            # Debug: List found backends and dictionaries
            try:
                broker = enchant.Broker()
                print(f"DEBUG: Enchant Backends: {broker.describe()}")
                print(f"DEBUG: Enchant Provider: {broker.get_provider()}")
            except:
                pass

            # Check for available dictionaries
            # Arch Fix: Test both 'pt_BR' and 'pt-BR'
            target_langs = ['pt_BR', 'pt-BR', 'en_US', 'en-US', 'en_GB', 'es_ES', 'fr_FR', 'de_DE', 'it_IT']
            available_dicts = []
            
            for lang in target_langs:
                try:
                    if enchant.dict_exists(lang):
                        norm_lang = lang.replace('-', '_')
                        if norm_lang not in available_dicts:
                            available_dicts.append(norm_lang)
                except Exception as e:
                    print(f"DEBUG: Error checking dict {lang}: {e}")

            if available_dicts:
                print(f"DEBUG: Available spell check dictionaries: {available_dicts}")
                
                self.config.set('spell_check_available_languages', available_dicts)
                
                # Tries to use the detected language, but checks if it actually exists in the list
                if DETECTED_SPELLCHECK_LANGUAGE in available_dicts:
                    detected = DETECTED_SPELLCHECK_LANGUAGE
                elif DETECTED_SPELLCHECK_LANGUAGE.replace('-', '_') in available_dicts:
                    detected = DETECTED_SPELLCHECK_LANGUAGE.replace('-', '_')
                else:
                    detected = available_dicts[0]
                
                print(f"DEBUG: Setting spell language to: {detected}")
                self.config.set_spell_check_language(detected)
                
            else:
                print(_("Nenhum dicionário encontrado - desativando verificação ortográfica"))
                self.config.set_spell_check_enabled(False)
                
        except ImportError as e:
            print(_("Erro de importação ao verificar dependências ortográficas: {}").format(e))
            self.config.set_spell_check_enabled(False)
        except Exception as e:
            print(_("Erro inesperado ao verificar dependências ortográficas: {}").format(e))
            import traceback
            traceback.print_exc()
            self.config.set_spell_check_enabled(False)
    

    def _setup_icon_theme(self):
        """Setup custom icon theme path with PRIORITY"""
        try:
            # Get application's directory
            script_dir = os.path.dirname(os.path.abspath(__file__))
            icons_dir = os.path.join(script_dir, 'icons')

            # Check if icons directory exists
            if os.path.exists(icons_dir):
                # Get default icon theme
                icon_theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())

                # Get current search paths
                current_paths = icon_theme.get_search_path()

                # Prepend (not append) to ensure priority
                new_paths = [icons_dir] + current_paths
                icon_theme.set_search_path(new_paths)

                if os.environ.get('TAC_DEBUG'):
                    print(_("Ícones personalizados carregados com prioridade: {}").format(icons_dir))

        except Exception as e:
            if os.environ.get('TAC_DEBUG'):
                print(_("Aviso: Não foi possível configurar tema de ícones: {}").format(e))
    
    def _on_startup(self, app):
        """Called when application starts (only in the primary instance)"""
        # Configuração, banco e corretor. Uma falha aqui é fatal, como era
        # quando isso ficava no __init__.
        try:
            self._init_core_services()
        except Exception as e:
            print(_("Erro crítico durante a inicialização: {}").format(e))
            traceback.print_exc()
            self.startup_failed = True
            self.config = None
            self.project_manager = None
            return

        try:
            # Setup custom icon theme path FIRST
            self._setup_icon_theme()
            
            # Setup application actions
            self._setup_actions()
            
            # Setup application menu and shortcuts
            self._setup_menu()
            
            # Apply application theme
            self._setup_theme()
            
        except Exception as e:
            print(_("Erro durante inicialização da aplicação: {}: {}").format(type(e).__name__, e))
            traceback.print_exc()
    
    def _on_activate(self, app):
        """Called when application is activated"""
        if self.startup_failed:
            self.quit()
            return

        try:
            if not self.main_window:
                # Import tardio: main_window puxa components e dialogs, que
                # só fazem sentido na instância que de fato abre a janela.
                from ui.main_window import MainWindow

                self.main_window = MainWindow(
                    application=self,
                    project_manager=self.project_manager,
                    config=self.config
                )
                if os.environ.get('TAC_DEBUG'):
                    print(_("Janela principal criada"))
            
            self.main_window.present()
            if os.environ.get('TAC_DEBUG'):
                print(_("Janela principal apresentada"))
            
        except Exception as e:
            print(_("Erro ao ativar aplicação: {}: {}").format(type(e).__name__, e))
            traceback.print_exc()
            self.quit()
    
    def _setup_actions(self):
        """Setup application-wide actions"""
        actions = [
            ('new_project', self._action_new_project),
            ('open_project', self._action_open_project),
            ('save_project', self._action_save_project),
            ('export_project', self._action_export_project),
            ('preferences', self._action_preferences),
            ('about', self._action_about),
            ('quit', self._action_quit),
            ('ai_assistant', self._action_ai_assistant),
        ]
        
        try:
            for action_name, callback in actions:
                action = Gio.SimpleAction.new(action_name, None)
                action.connect('activate', callback)
                self.add_action(action)
        except Exception as e:
            print(_("Erro ao configurar ações: {}: {}").format(type(e).__name__, e))
            traceback.print_exc()
    
    def _setup_menu(self):
        """Setup application menu and keyboard shortcuts"""
        try:
            # Keyboard shortcuts
            shortcuts = [
                ('<Control>n', 'app.new_project'),
                ('<Control>o', 'app.open_project'),
                ('<Control>s', 'app.save_project'),
                ('<Control>e', 'app.export_project'),
                ('<Control>comma', 'app.preferences'),
                ('<Control>q', 'app.quit'),
                # Global undo/redo shortcuts (backup if window shortcuts fail)
                ('<Control>z', 'app.undo'),
                ('<Control><Shift>z', 'app.redo'),
                ('<Control><Shift>i', 'app.ai_assistant'),
            ]
            
            for accelerator, action in shortcuts:
                self.set_accels_for_action(action, [accelerator])
                
        except Exception as e:
            print(_("Erro ao configurar menu: {}: {}").format(type(e).__name__, e))
            traceback.print_exc()
    
    def _setup_theme(self):
        """Setup application theme"""
        try:
            style_manager = Adw.StyleManager.get_default()
            
            # Apply theme preference
            if self.config.get('use_dark_theme', False):
                style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            else:
                style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
            
            # Force GTK to reload translations with new locale
            try:
                # This forces GTK to reload translations
                display = Gtk.Widget.get_default_direction()
                
            except Exception:
                pass  # Silent failure for translation reload
            
            # Load custom CSS for drag and drop and spell checking
            css_provider = Gtk.CssProvider()
            css_data = '''
            .card.draggable-hover {
                background: alpha(@accent_color, 0.05);
                border: 1px solid alpha(@accent_color, 0.3);
                transition: all 200ms ease;
            }

            .card.dragging {
                opacity: 0.6;
                transform: scale(0.98);
                transition: all 150ms ease;
            }

            .card.drop-target {
                background: alpha(@accent_color, 0.1);
                border: 2px solid @accent_color;
                transition: all 200ms ease;
            }

            /* Spell check styles */
            .spell-error {
                text-decoration: underline;
                text-decoration-color: red;
                text-decoration-style: wavy;
            }

            /* Undo/redo feedback styles */
            .undo-feedback {
                background: alpha(@success_color, 0.1);
                border: 1px solid alpha(@success_color, 0.3);
                transition: all 300ms ease;
            }

            .redo-feedback {
                background: alpha(@warning_color, 0.1);
                border: 1px solid alpha(@warning_color, 0.3);
                transition: all 300ms ease;
            }

            /* Wiki help button highlight */
            .wiki-help-button {
                background: alpha(@accent_color, 0.15);
                border: 1px solid alpha(@accent_color, 0.4);
                border-radius: 6px;
                transition: all 200ms ease;
            }

            .wiki-help-button:hover {
                background: alpha(@accent_color, 0.25);
                border: 1px solid alpha(@accent_color, 0.5);
            }

            .wiki-help-button:hover {
                background: alpha(@warning_color, 0.45);
                border: 1px solid alpha(@warning_color, 0.6);
            }

            /* Footnote badge styles */
            .footnote-badge {
                background: @accent_bg_color;
                color: @accent_fg_color;
                font-size: 10px;
                font-weight: bold;
                min-width: 16px;
                min-height: 16px;
                padding: 2px 4px;
                border-radius: 8px;
                box-shadow: 0 1px 2px alpha(black, 0.2);
            }
            '''
            
            css_provider.load_from_data(css_data.encode())
            
            # Apply CSS safely
            try:
                display = Gdk.Display.get_default()
                if display:
                    Gtk.StyleContext.add_provider_for_display(
                        display,
                        css_provider,
                        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                    )
            except Exception as e:
                if os.environ.get('TAC_DEBUG'):
                    print(_("Não foi possível aplicar CSS: {}").format(e))
                    
        except Exception as e:
            print(_("Erro ao configurar tema: {}: {}").format(type(e).__name__, e))
            traceback.print_exc()
    
    # Existing action methods
    def _action_new_project(self, action, param):
        """Handle new project action"""
        try:
            if self.main_window:
                self.main_window.show_new_project_dialog()
        except Exception as e:
            print(_("Erro ao mostrar diálogo de novo projeto: {}: {}").format(type(e).__name__, e))
    
    def _action_open_project(self, action, param):
        """Handle open project action"""
        try:
            if self.main_window:
                self.main_window.show_open_project_dialog()
        except Exception as e:
            print(_("Erro ao mostrar diálogo de abrir projeto: {}: {}").format(type(e).__name__, e))
    
    def _action_save_project(self, action, param):
        """Handle save project action"""
        try:
            if self.main_window:
                self.main_window.save_current_project()
        except Exception as e:
            print(_("Erro ao salvar projeto: {}: {}").format(type(e).__name__, e))
    
    def _action_export_project(self, action, param):
        """Handle export project action"""
        try:
            if self.main_window:
                self.main_window.show_export_dialog()
        except Exception as e:
            print(_("Erro ao mostrar diálogo de exportação: {}: {}").format(type(e).__name__, e))
    
    def _action_preferences(self, action, param):
        """Handle preferences action"""
        try:
            if self.main_window:
                self.main_window.show_preferences_dialog()
        except Exception as e:
            print(_("Erro ao mostrar diálogo de preferências: {}: {}").format(type(e).__name__, e))
    
    def _action_about(self, action, param):
        """Handle about action"""
        try:
            if self.main_window:
                self.main_window.show_about_dialog()
        except Exception as e:
            print(_("Erro ao mostrar diálogo sobre: {}: {}").format(type(e).__name__, e))

    def _action_ai_assistant(self, action, param):
        """Handle AI assistant action"""
        try:
            if self.main_window:
                self.main_window.open_ai_assistant_prompt()
        except Exception as e:
            print(_("Erro ao abrir assistente de IA: {}: {}").format(type(e).__name__, e))
    
    def _action_quit(self, action, param):
        """Handle quit action"""
        try:
            self.quit()
        except Exception as e:
            print(_("Erro ao sair da aplicação: {}: {}").format(type(e).__name__, e))
    
    def do_shutdown(self):
        """Called when application shuts down"""
        try:
            # Save configuration
            if self.config:
                self.config.save()
                if os.environ.get('TAC_DEBUG'):
                    print(_("Configuração salva"))
            
            # Call parent shutdown
            Adw.Application.do_shutdown(self)
            
            if os.environ.get('TAC_DEBUG'):
                print(_("Encerramento da aplicação completo"))
                
        except Exception as e:
            print(_("Erro durante encerramento: {}: {}").format(type(e).__name__, e))
            traceback.print_exc()
    
    # Utility methods for debugging
    def debug_spell_config(self):
        """Debug method to print spell check configuration"""
        if self.config:
            self.config.debug_spell_config()
        else:
            print(_("Sem configuração disponível para debug ortográfico"))
    
    def get_main_window(self):
        """Get reference to main window"""
        return self.main_window
    
    def is_spell_check_available(self):
        """Check if spell checking is available"""
        return (SPELL_CHECK_AVAILABLE and self.config is not None
                and self.config.get_spell_check_enabled())
