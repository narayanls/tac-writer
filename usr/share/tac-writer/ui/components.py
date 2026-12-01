"""
TAC UI Components
Reusable UI components for the TAC application
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

import re
import math

from gi.repository import Gtk, Adw, GObject, Gdk, GLib, Gio, Pango, Graphene, Gsk
from datetime import datetime

from core.models import Paragraph, ParagraphType, DEFAULT_TEMPLATES
from core.services import ProjectManager
from utils.helpers import TextHelper, FormatHelper
from utils.i18n import _

_CURRENT_DRAG_ID = None

# Try to load enchant for spell checking (GTK4-native)
import os, sys

# Help pyenchant find the enchant C library on MSYS2/MINGW
if 'PYENCHANT_LIBRARY_PATH' not in os.environ:
    _mingw_prefix = os.environ.get('MINGW_PREFIX', '/mingw64')
    for _dll_name in ['libenchant-2-2.dll', 'libenchant-2.dll', 'libenchant.dll']:
        _dll_path = os.path.join(_mingw_prefix, 'bin', _dll_name)
        if os.path.exists(_dll_path):
            os.environ['PYENCHANT_LIBRARY_PATH'] = _dll_path
            print(f"Enchant DLL found: {_dll_path}", flush=True)
            break

try:
    import enchant
    SPELL_CHECK_AVAILABLE = True
    _enchant_broker = enchant.Broker()
    _enchant_dicts = [d[0] for d in _enchant_broker.list_dicts()]
    print(f"Enchant available - dictionaries: {_enchant_dicts}", flush=True)
    if not _enchant_dicts:
        print("WARNING: No dictionaries found! Install hunspell dictionaries.", flush=True)
except ImportError as e:
    SPELL_CHECK_AVAILABLE = False
    print(f"Enchant not available - spell checking disabled: {e}", flush=True)
    
    
_css_cache = {}

def get_cached_css_provider(font_family: str, font_size: int) -> dict:
    """Get or create cached CSS provider"""
    key = f"{font_family}_{font_size}"
    
    if key not in _css_cache:
        css_provider = Gtk.CssProvider()
        class_name = f'paragraph-text-view-{key.replace(" ", "_").replace("\'", "")}'
        css = f"""
        .{class_name} {{
            font-family: '{font_family}';
            font-size: {font_size}pt;
        }}
        """
        css_provider.load_from_data(css, -1)
        _css_cache[key] = {
            'provider': css_provider,
            'class_name': class_name
        }
    
    return _css_cache[key]

class Gtk4SpellChecker:
    """
    GTK4-native spell checker using pyenchant directly.
    Replaces pygtkspellcheck (which is GTK3-only).
    """

    WORD_RE = re.compile(r'[a-zA-ZÀ-öø-ÿĀ-ž]+')

    def __init__(self, text_view, language='pt_BR'):
        self.text_view = text_view
        self.buffer = text_view.get_buffer()
        self.language = language
        self._enabled = True
        self._dict = None
        self._tag = None
        self._check_timeout_id = None
        self._current_popover = None
        self._handled_click = False

        self._init_dictionary(language)
        self._create_tag()
        self._connect_signals()

        # Initial check after widget settles
        GLib.idle_add(self._check_spelling)

    # --- enabled property (compatible with old API) ---
    @property
    def enabled(self):
        return self._enabled

    @enabled.setter
    def enabled(self, value):
        self._enabled = value
        if not value:
            self._clear_tags()
        else:
            GLib.idle_add(self._check_spelling)

    # --- Initialization ---
    def _init_dictionary(self, language):
        """Try to load dictionary with fallbacks"""
        try:
            self._dict = enchant.Dict(language)
            print(f"Spell check: using '{language}' dictionary", flush=True)
            return
        except enchant.errors.DictNotFoundError:
            pass

        # Build fallback list
        alternatives = []
        if '_' in language:
            alternatives.append(language.replace('_', '-'))
        elif '-' in language:
            alternatives.append(language.replace('-', '_'))
        base = language.split('_')[0].split('-')[0]
        if base != language:
            alternatives.append(base)

        for alt in alternatives:
            try:
                self._dict = enchant.Dict(alt)
                self.language = alt
                print(f"Spell check: using fallback '{alt}' dictionary", flush=True)
                return
            except enchant.errors.DictNotFoundError:
                continue

        print(f"Spell check: no dictionary found for '{language}'", flush=True)

    def _create_tag(self):
        """Create the red wavy underline tag for misspelled words"""
        tag_table = self.buffer.get_tag_table()
        self._tag = tag_table.lookup('misspelled')
        if not self._tag:
            self._tag = self.buffer.create_tag(
                'misspelled',
                underline=Pango.Underline.ERROR
            )

    def _connect_signals(self):
        """Connect buffer change and right-click signals"""
        self.buffer.connect('changed', self._on_buffer_changed)

        # Right-click for suggestions
        click = Gtk.GestureClick()
        click.set_button(3)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        
        # Conectamos as duas ações separadamente!
        click.connect('pressed', self._on_right_click_pressed)
        click.connect('released', self._on_right_click_released)
        
        self.text_view.add_controller(click)

    # --- Core spell checking ---
    def _on_buffer_changed(self, buffer):
        """Debounced spell check on text change"""
        if not self._enabled:
            return
        if self._check_timeout_id:
            GLib.source_remove(self._check_timeout_id)
        self._check_timeout_id = GLib.timeout_add(500, self._check_spelling)

    def _clear_tags(self):
        """Remove all misspelled tags"""
        start = self.buffer.get_start_iter()
        end = self.buffer.get_end_iter()
        self.buffer.remove_tag(self._tag, start, end)

    def _check_spelling(self):
        """Check spelling of entire buffer and apply misspelled tags"""
        self._check_timeout_id = None

        if not self._enabled or not self._dict:
            return False

        start = self.buffer.get_start_iter()
        end = self.buffer.get_end_iter()
        self.buffer.remove_tag(self._tag, start, end)

        text = self.buffer.get_text(start, end, False)
        if not text:
            return False

        for match in self.WORD_RE.finditer(text):
            word = match.group()
            if len(word) <= 1:
                continue
            if not self._dict.check(word):
                ws = self.buffer.get_iter_at_offset(match.start())
                we = self.buffer.get_iter_at_offset(match.end())
                self.buffer.apply_tag(self._tag, ws, we)

        return False  # Don't repeat

    # --- Right-click suggestions ---
    def _get_iter_at_click(self, x, y):
        """Função auxiliar para pegar a posição do texto no clique"""
        bx, by = self.text_view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        result = self.text_view.get_iter_at_location(bx, by)
        if isinstance(result, tuple):
            return result[1] if result[0] else None
        return result

    def _on_right_click_pressed(self, gesture, n_press, x, y):
        """PASSO 1: Botão ABAIXOU. Verificamos se há erro e bloqueamos o menu padrão."""
        self._handled_click = False  # Reseta o estado
        
        if not self._enabled or not self._dict:
            return

        text_iter = self._get_iter_at_click(x, y)
        if not text_iter:
            return

        if text_iter.has_tag(self._tag):
            # A palavra tem erro! Reivindicamos o evento AQUI.
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._handled_click = True  # Avisa o 'released' que nós dominamos este clique
        else:
            # Palavra correta. Deixa o GTK abrir o menu padrão normalmente.
            pass

    def _on_right_click_released(self, gesture, n_press, x, y):
        """PASSO 2: Botão LEVANTOU. Abrimos o pop-up com segurança."""
        # Se não dominamos o clique no 'pressed', ignoramos e saímos
        if not self._handled_click:
            return

        self._handled_click = False  # Reseta para o próximo clique

        text_iter = self._get_iter_at_click(x, y)
        if not text_iter:
            return

        self._show_popover(text_iter, x, y)

    def _show_popover(self, text_iter, x, y):
        """Constrói e exibe o pop-up clicável"""
        if self._current_popover:
            self._current_popover.popdown()
            self._current_popover.unparent()
            self._current_popover = None

        word_start = text_iter.copy()
        word_end = text_iter.copy()
        if not word_start.starts_word():
            word_start.backward_word_start()
        if not word_end.ends_word():
            word_end.forward_word_end()

        misspelled = self.buffer.get_text(word_start, word_end, False)
        if not misspelled:
            return

        suggestions = self._dict.suggest(misspelled)[:7]

        popover = Gtk.Popover()
        popover.set_parent(self.text_view)
        popover.set_autohide(True)

        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        if suggestions:
            for s in suggestions:
                btn = Gtk.Button(label=s)
                btn.add_css_class("flat")
                btn.connect('clicked', self._replace_word,
                           word_start.get_offset(), word_end.get_offset(),
                           s, popover)
                box.append(btn)
        else:
            lbl = Gtk.Label(label=_("Sem sugestões"))
            lbl.add_css_class("dim-label")
            box.append(lbl)

        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        add_btn = Gtk.Button(label=_("Adicionar ao dicionário"))
        add_btn.add_css_class("flat")
        add_btn.connect('clicked', self._add_to_dict, misspelled, popover)
        box.append(add_btn)

        popover.set_child(box)
        self._current_popover = popover
        popover.popup()

    def _replace_word(self, btn, start_off, end_off, replacement, popover):
        """Replace misspelled word with selected suggestion"""
        s = self.buffer.get_iter_at_offset(start_off)
        e = self.buffer.get_iter_at_offset(end_off)
        self.buffer.begin_user_action()
        self.buffer.delete(s, e)
        s = self.buffer.get_iter_at_offset(start_off)
        self.buffer.insert(s, replacement)
        self.buffer.end_user_action()
        popover.popdown()

    def _add_to_dict(self, btn, word, popover):
        """Add word to personal dictionary"""
        if self._dict:
            self._dict.add(word)
            GLib.idle_add(self._check_spelling)
        popover.popdown()


class PomodoroTimer(GObject.Object):
    """Pomodoro Timer to help with focus during writing sessions"""
    
    __gtype_name__ = 'TacPomodoroTimer'
    __gsignals__ = {
        'timer-finished': (GObject.SIGNAL_RUN_FIRST, None, (str,)),
        'timer-tick': (GObject.SIGNAL_RUN_FIRST, None, (int,)),
        'session-changed': (GObject.SIGNAL_RUN_FIRST, None, (int, str)),
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        
        # Timer state
        self.current_session = 1
        self.is_running = False
        self.is_work_time = True
        self.timer_id = None
        
        # Duration in seconds
        self.work_duration = 25 * 60
        self.short_break_duration = 5 * 60
        self.long_break_duration = 15 * 60
        self.max_sessions = 4
        
        # Current remaining time
        self.time_remaining = self.work_duration

    def start_timer(self):
        """Start the timer"""
        if not self.is_running:
            self.is_running = True
            self._start_countdown()

    def stop_timer(self):
        """Stop the timer"""
        if self.is_running:
            self.is_running = False
            if self.timer_id:
                GLib.source_remove(self.timer_id)
                self.timer_id = None

    def reset_timer(self):
        """Reset the timer to initial state"""
        self.stop_timer()
        self.current_session = 1
        self.is_work_time = True
        self.time_remaining = self.work_duration
        self.emit('session-changed', self.current_session, 'work')

    def _start_countdown(self):
        """Start the countdown"""
        if self.timer_id:
            GLib.source_remove(self.timer_id)
        
        self.timer_id = GLib.timeout_add(1000, self._countdown_tick)

    def _countdown_tick(self):
        """Execute every second of countdown"""
        if not self.is_running:
            return False
            
        self.time_remaining -= 1
        self.emit('timer-tick', self.time_remaining)
        
        if self.time_remaining <= 0:
            self._timer_finished()
            return False
            
        return True

    def _timer_finished(self):
        """Called when timer finishes"""
        self.is_running = False
        
        if self.is_work_time:
            # Work period finished, start break
            self.emit('timer-finished', 'work')
            self.is_work_time = False
            
            # Determine break duration
            if self.current_session >= self.max_sessions:
                self.time_remaining = self.long_break_duration
            else:
                self.time_remaining = self.short_break_duration
                
            self.emit('session-changed', self.current_session, 'break')
            
        else:
            # Break period finished
            self.emit('timer-finished', 'break')
            
            if self.current_session >= self.max_sessions:
                # Completed all sessions
                self.reset_timer()
            else:
                # Next work session
                self.current_session += 1
                self.is_work_time = True
                self.time_remaining = self.work_duration
                self.emit('session-changed', self.current_session, 'work')

    def get_time_string(self):
        """Return formatted time as MM:SS string"""
        minutes = self.time_remaining // 60
        seconds = self.time_remaining % 60
        return f"{minutes:02d}:{seconds:02d}"

    def get_session_info(self):
        """Return current session information"""
        if self.is_work_time:
            return {
                'title': _("Sessão {}").format(self.current_session),
                'type': 'work',
                'session': self.current_session
            }
        else:
            if self.current_session >= self.max_sessions:
                return {
                    'title': _("Pausa Longa"),
                    'type': 'long_break',
                    'session': self.current_session
                }
            else:
                return {
                    'title': _("Tempo de Descanso"),
                    'type': 'short_break',
                    'session': self.current_session
                }


class PomodoroDialog(Adw.Window):
    """Pomodoro timer dialog with enhanced design"""
    
    def __init__(self, parent, timer, **kwargs):
        super().__init__(**kwargs)
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_title(_("Temporizador Pomodoro"))
        self.set_default_size(450, 350)
        self.set_resizable(False)
        
        self.timer = timer
        self.parent_window = parent
        
        # Connect timer signals
        self.timer.connect('timer-tick', self._on_timer_tick)
        self.timer.connect('timer-finished', self._on_timer_finished)
        self.timer.connect('session-changed', self._on_session_changed)
        
        self._setup_ui()
        self._setup_styles()
        self._update_display()
        
        # Connect close signal
        self.connect('close-request', self._on_close_request)
    
    def _setup_ui(self):
        """Setup user interface with improved design"""
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        
        # Custom header with minimize button
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        header_box.set_size_request(-1, 50)
        header_box.set_margin_start(20)
        header_box.set_margin_end(15)
        header_box.set_margin_top(15)
        header_box.add_css_class("header-area")
        
        # Spacer to push button to right
        header_spacer = Gtk.Box()
        header_spacer.set_hexpand(True)
        header_box.append(header_spacer)
        
        # Minimize button in top right corner
        self.minimize_button = Gtk.Button()
        self.minimize_button.set_icon_name('tac-window-minimize-symbolic')
        self.minimize_button.set_tooltip_text(_("Minimizar"))
        self.minimize_button.add_css_class("circular")
        self.minimize_button.set_size_request(34, 34)
        self.minimize_button.set_hexpand(False)
        self.minimize_button.set_vexpand(False)
        self.minimize_button.set_halign(Gtk.Align.CENTER)
        self.minimize_button.set_valign(Gtk.Align.CENTER)
        self.minimize_button.connect('clicked', self._on_minimize_clicked)
        header_box.append(self.minimize_button)
        
        main_box.append(header_box)
        
        # Main content area
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=30)
        content_box.set_margin_start(40)
        content_box.set_margin_end(40)
        content_box.set_margin_top(10)
        content_box.set_margin_bottom(40)
        content_box.set_vexpand(True)
        content_box.set_valign(Gtk.Align.CENTER)
        
        # Session title header
        self.session_label = Gtk.Label()
        self.session_label.add_css_class('title-2')
        self.session_label.set_halign(Gtk.Align.CENTER)
        content_box.append(self.session_label)
        
        # Time display with enhanced styling
        time_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        time_container.set_halign(Gtk.Align.CENTER)
        
        self.time_label = Gtk.Label()
        self.time_label.add_css_class('timer-display')
        self.time_label.set_halign(Gtk.Align.CENTER)
        time_container.append(self.time_label)
        
        content_box.append(time_container)
        
        # Control buttons with circular design
        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=15)
        button_box.set_halign(Gtk.Align.CENTER)
        button_box.set_margin_top(10)
        
        # Start/Stop button with circular design
        self.start_stop_button = Gtk.Button()
        self.start_stop_button.add_css_class('pill')
        self.start_stop_button.add_css_class('suggested-action')
        self.start_stop_button.set_size_request(120, 45)
        self.start_stop_button.connect('clicked', self._on_start_stop_clicked)
        button_box.append(self.start_stop_button)
        
        # Reset button with circular design
        self.reset_button = Gtk.Button(label=_("Reiniciar"))
        self.reset_button.add_css_class('pill')
        self.reset_button.add_css_class('destructive-action')
        self.reset_button.set_size_request(100, 45)
        self.reset_button.connect('clicked', self._on_reset_clicked)
        button_box.append(self.reset_button)
        
        content_box.append(button_box)
        
        main_box.append(content_box)
        
        # Add to window
        self.set_content(main_box)
        
        # Update initial button state
        self._update_buttons()
    
    def _setup_styles(self):
        """Setup custom CSS styles"""
        try:
            css_provider = Gtk.CssProvider()
            css_data = """
            .timer-display {
                font-size: 72px;
                font-weight: bold;
                font-family: 'SF Mono', 'Monaco', 'Inconsolata', 'Fira Code', monospace;
                color: @accent_color;
                text-shadow: 0 2px 4px rgba(0,0,0,0.1);
            }
            
            .header-area {
                background: transparent;
            }
            
            .timer-container {
                background: alpha(@accent_color, 0.1);
                border-radius: 20px;
                padding: 20px;
                box-shadow: inset 0 1px 2px rgba(0,0,0,0.05);
            }
            
            button.pill {
                border-radius: 25px;
                font-weight: 600;
                font-size: 16px;
                transition: all 0.2s ease;
            }
            
            button.pill:hover {
                transform: translateY(-1px);
                box-shadow: 0 4px 8px rgba(0,0,0,0.15);
            }
            
            button.pill:active {
                transform: translateY(0);
                box-shadow: 0 2px 4px rgba(0,0,0,0.1);
            }
            
            button.circular {
                border-radius: 15px;
                min-width: 34px;
                min-height: 34px;
                max-width: 34px;
                max-height: 34px;
                padding: 0;
            }
            
            button.circular:hover {
                background: alpha(@accent_color, 0.1);
            }
            """
            
            css_provider.load_from_data(css_data, -1)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        except Exception as e:
            print(_("Erro ao configurar estilos do Pomodoro: {}").format(e))
    
    def _update_display(self):
        """Update dialog display with current timer information"""
        session_info = self.timer.get_session_info()
        time_str = self.timer.get_time_string()
        
        self.session_label.set_text(session_info['title'])
        self.time_label.set_text(time_str)
    
    def _force_display_update(self):
        """Force complete display update"""
        session_info = self.timer.get_session_info()
        time_str = self.timer.get_time_string()
        
        # Update labels directly
        self.session_label.set_text(session_info['title'])
        self.time_label.set_text(time_str)
        
        # Force interface redraw
        self.session_label.queue_draw()
        self.time_label.queue_draw()
        self.queue_draw()
        
        return False
    
    def _update_buttons(self):
        """Update button states"""
        if self.timer.is_running:
            self.start_stop_button.set_label(_("⏸ Pausar"))
            self.start_stop_button.remove_css_class('suggested-action')
            self.start_stop_button.add_css_class('destructive-action')
        else:
            self.start_stop_button.set_label(_("▶ Iniciar"))
            self.start_stop_button.remove_css_class('destructive-action')
            self.start_stop_button.add_css_class('suggested-action')
    
    def _on_timer_tick(self, timer, time_remaining):
        """Update only time during execution"""
        if time_remaining > 0:
            time_str = self.timer.get_time_string()
            self.time_label.set_text(time_str)
    
    def _on_timer_finished(self, timer, timer_type):
        """Handle timer finished - show window again"""
        GLib.idle_add(self._force_display_update)
        GLib.idle_add(self._show_timer_finished, timer_type)
    
    def _on_session_changed(self, timer, session, session_type):
        """Handle session change"""
        GLib.idle_add(self._force_display_update)
        GLib.idle_add(self._update_buttons)
    
    def _show_timer_finished(self, timer_type):
        """Show window when timer finishes"""
        self._force_display_update()
        self._update_buttons()
        
        # Show the window
        self.present()
        
        # Add visual effect
        self._add_finish_animation()
        
        return False
    
    def _add_finish_animation(self):
        """Add visual effect when timer finishes"""
        def blink_effect(count=0):
            if count < 6:
                if count % 2 == 0:
                    self.time_label.add_css_class('accent')
                else:
                    self.time_label.remove_css_class('accent')
                
                GLib.timeout_add(300, lambda: blink_effect(count + 1))
            else:
                self.time_label.remove_css_class('accent')
        
        blink_effect()
    
    def _on_start_stop_clicked(self, button):
        """Handle Start/Stop button"""
        if self.timer.is_running:
            self.timer.stop_timer()
        else:
            self.timer.start_timer()
        
        self._update_buttons()
    
    def _on_reset_clicked(self, button):
        """Handle Reset button"""
        self.timer.reset_timer()
        self._force_display_update()
        self._update_buttons()
    
    def _on_minimize_clicked(self, button):
        """Handle Minimize button"""
        self.set_visible(False)
    
    def _on_close_request(self, window):
        """Handle window close"""
        self.set_visible(False)
        return True
    
    def show_dialog(self):
        """Show the dialog"""
        self._force_display_update()
        self._update_buttons()
        self.present()


class SpellCheckHelper:
    """Helper class for spell checking using Gtk4SpellChecker + enchant"""

    def __init__(self, config=None):
        self.config = config
        self.available_languages = []
        self.spell_checkers = {}
        self._load_available_languages()

    def _load_available_languages(self):
        """Load available spell check languages"""
        if not SPELL_CHECK_AVAILABLE:
            return
        try:
            candidates = ['pt_BR', 'pt-BR', 'pt', 'en_US', 'en-US', 'en', 'es_ES', 'es']
            for lang in candidates:
                try:
                    if enchant.dict_exists(lang):
                        self.available_languages.append(lang)
                except Exception:
                    pass
            print(f"Spell check languages available: {self.available_languages}", flush=True)
        except Exception as e:
            print(f"Error loading spell check languages: {e}", flush=True)

    def setup_spell_check(self, text_view, language=None):
        """Setup spell checking for a GTK4 TextView"""
        if not SPELL_CHECK_AVAILABLE:
            return None
        try:
            if language:
                target_lang = language
            elif self.config:
                target_lang = self.config.get_spell_check_language()
            else:
                target_lang = 'pt_BR'

            checker = Gtk4SpellChecker(text_view, language=target_lang)

            if checker._dict:
                self.spell_checkers[id(text_view)] = checker
                print(f"Spell checker attached to widget {id(text_view)}, lang: {checker.language}", flush=True)
                return checker
            else:
                print("Spell checker: no dictionary loaded, skipping.", flush=True)
                return None
        except Exception as e:
            print(f"Spell check setup failed: {e}", flush=True)
            return None

    def enable_spell_check(self, text_view, enabled=True):
        """Enable or disable spell checking for a TextView"""
        checker = self.spell_checkers.get(id(text_view))
        if checker:
            checker.enabled = enabled


class AnimatedPencil(Gtk.Widget):
    """Lápis da tela inicial escrevendo "tac" em letra cursiva.

    Ciclo: escreve t-a-c num traço contínuo -> levanta e corta o "t" ->
    pausa mostrando a palavra -> a palavra some e o lápis volta.
    O lápis é o mesmo ícone simbólico de antes (cor do texto) e a escrita
    usa a cor de acento. Só anima enquanto está visível e respeita a
    preferência do sistema de desativar animações (nesse caso mostra a
    palavra pronta, parada).
    """

    __gtype_name__ = 'TacAnimatedPencil'

    ICON_NAME = 'tac-document-edit-symbolic'
    WIDTH, HEIGHT = 290, 162
    PENCIL_SIZE = 88
    # Ponta do lápis dentro do ícone (coordenadas do SVG de 16x16)
    TIP = (1.0 / 16.0, 15.0 / 16.0)

    # "tac" cursivo — unidades: altura-x = 1, linha de base y = 0.
    # Pontos repetidos geram cantos vivos (topo do t, do a e do c).
    WORD_MAIN = (
        (-0.12, 0.04), (0.10, 0.50), (0.27, 1.15), (0.36, 1.60), (0.36, 1.60),
        (0.31, 1.15), (0.27, 0.60), (0.27, 0.22),
        (0.36, 0.01), (0.56, 0.03), (0.74, 0.36), (0.90, 0.74),
        (1.08, 0.91), (1.30, 0.87), (1.30, 0.87),
        (1.10, 0.90), (0.94, 0.72), (0.89, 0.36), (0.99, 0.06),
        (1.17, 0.00), (1.32, 0.18), (1.40, 0.55), (1.43, 0.92), (1.43, 0.92),
        (1.42, 0.55), (1.43, 0.16), (1.53, 0.00),
        (1.64, 0.20), (1.70, 0.56), (1.78, 0.86),
        (1.90, 0.95), (1.98, 0.86), (1.98, 0.86),
        (1.85, 0.92), (1.70, 0.80), (1.63, 0.50), (1.65, 0.17),
        (1.79, 0.00), (1.98, 0.03), (2.17, 0.26),
    )
    WORD_CROSS = ((0.04, 1.00), (0.32, 1.06), (0.64, 1.11))
    WORD_SLANT = 0.14      # inclinação para a direita
    WORD_SCALE = 40.0      # px por altura-x
    WORD_ORIGIN = (0.0, 148.0)   # x é recalculado para centralizar a palavra

    # Linha do tempo (segundos)
    T_WRITE, T_TO_CROSS, T_CROSS, T_HOLD, T_RETURN, T_REST = 2.3, 0.35, 0.3, 0.9, 0.6, 0.45
    CYCLE = T_WRITE + T_TO_CROSS + T_CROSS + T_HOLD + T_RETURN + T_REST

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.set_size_request(self.WIDTH, self.HEIGHT)
        self.set_halign(Gtk.Align.CENTER)
        self._tick_id = 0
        self._start_time = None
        self._phase = 0.0
        self._icon_cache = {}
        self._main = self._build_path(self.WORD_MAIN)
        self._cross = self._build_path(self.WORD_CROSS)
        self._center_word()
        self.connect('map', self._on_map)
        self.connect('unmap', self._on_unmap)

        # Reage na hora se o usuário ligar/desligar animações no sistema
        self._settings = Gtk.Settings.get_default()
        self._settings_handler = None
        if self._settings is not None:
            self._settings_handler = self._settings.connect(
                'notify::gtk-enable-animations', self._on_animation_setting_changed)
        self.connect('destroy', self._on_destroy)

    # ---- traçado -------------------------------------------------------
    def _build_path(self, control_points, samples_per_seg=14):
        """Curva Catmull-Rom pelos pontos -> lista de pontos e comprimentos"""
        import math
        ox, oy = self.WORD_ORIGIN
        sc, sl = self.WORD_SCALE, self.WORD_SLANT
        pts = [(ox + (x + sl * y) * sc, oy - y * sc) for x, y in control_points]
        ext = [pts[0]] + pts + [pts[-1]]
        curve = []
        for i in range(1, len(ext) - 2):
            p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
            for k in range(samples_per_seg):
                t = k / samples_per_seg
                t2, t3 = t * t, t * t * t
                curve.append(tuple(
                    0.5 * (2 * p1[j] + (-p0[j] + p2[j]) * t
                           + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * t2
                           + (-p0[j] + 3 * p1[j] - 3 * p2[j] + p3[j]) * t3)
                    for j in (0, 1)))
        curve.append(pts[-1])
        lengths = [0.0]
        for (x1, y1), (x2, y2) in zip(curve, curve[1:]):
            lengths.append(lengths[-1] + math.hypot(x2 - x1, y2 - y1))
        return curve, lengths

    def _center_word(self):
        """Desloca o traço para a palavra ficar centralizada no widget
        (e, portanto, alinhada ao título abaixo dela)"""
        xs = [x for x, _ in self._main[0] + self._cross[0]]
        dx = self.WIDTH / 2.0 - (min(xs) + max(xs)) / 2.0
        self._main = ([(x + dx, y) for x, y in self._main[0]], self._main[1])
        self._cross = ([(x + dx, y) for x, y in self._cross[0]], self._cross[1])

    @staticmethod
    def _partial(path, fraction):
        """Pedaço inicial do traço (por comprimento) e o ponto final"""
        curve, lengths = path
        if fraction >= 1.0:
            return curve, curve[-1]
        target = max(0.0, fraction) * lengths[-1]
        i = 1
        while i < len(lengths) and lengths[i] < target:
            i += 1
        if i >= len(lengths):
            return curve, curve[-1]
        seg = lengths[i] - lengths[i - 1] or 1.0
        f = (target - lengths[i - 1]) / seg
        (x1, y1), (x2, y2) = curve[i - 1], curve[i]
        end = (x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)
        return curve[:i] + [end], end

    @staticmethod
    def _ease(t):
        t = max(0.0, min(1.0, t))
        return t * t * (3.0 - 2.0 * t)

    @staticmethod
    def _lerp(a, b, t):
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    # ---- ciclo de vida -------------------------------------------------
    def _animations_enabled(self):
        settings = Gtk.Settings.get_default()
        try:
            return settings is None or settings.props.gtk_enable_animations
        except Exception:
            return True

    def _on_map(self, widget):
        if self._animations_enabled() and not self._tick_id:
            self._start_time = None
            self._tick_id = self.add_tick_callback(self._on_tick)

    def _on_unmap(self, widget):
        if self._tick_id:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = 0

    def _on_animation_setting_changed(self, settings, pspec):
        if self._animations_enabled():
            if self.get_mapped():
                self._on_map(self)
        else:
            self._on_unmap(self)
            self.queue_draw()   # volta à imagem parada

    def _on_destroy(self, widget):
        if self._settings is not None and self._settings_handler:
            self._settings.disconnect(self._settings_handler)
            self._settings_handler = None

    def _on_tick(self, widget, frame_clock):
        now = frame_clock.get_frame_time() / 1_000_000.0
        if self._start_time is None:
            self._start_time = now
        self._phase = (now - self._start_time) % self.CYCLE
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    # ---- desenho -------------------------------------------------------
    def _colors(self):
        try:
            fg = self.get_color()                     # GTK >= 4.10
        except Exception:
            fg = self.get_style_context().get_color()
        accent = None
        try:
            found, rgba = self.get_style_context().lookup_color('accent_color')
            if found:
                accent = rgba
        except Exception:
            pass
        return fg, accent or fg

    def _icon(self):
        scale = self.get_scale_factor()
        key = (scale, self.get_direction())
        if key not in self._icon_cache:
            theme = Gtk.IconTheme.get_for_display(self.get_display())
            self._icon_cache[key] = theme.lookup_icon(
                self.ICON_NAME, None, self.PENCIL_SIZE, scale, self.get_direction(), 0)
        return self._icon_cache[key]

    def _state(self):
        """(fração do traço principal, fração do corte, opacidade, ponta, rotação)"""
        main_end = self._main[0][-1]
        cross_start, cross_end = self._cross[0][0], self._cross[0][-1]
        rest = self._lerp(main_end, (main_end[0] + 6.0, main_end[1] - 10.0), 1.0)
        start = self._main[0][0]

        if not self._tick_id:
            # Sem animação: palavra pronta, lápis parado ao lado
            return 1.0, 1.0, 1.0, rest, -4.0

        t = self._phase
        if t < self.T_WRITE:
            f = t / self.T_WRITE
            _, tip = self._partial(self._main, f)
            # leve balanço da mão conforme a altura da ponta
            angle = 4.0 * ((self.WORD_ORIGIN[1] - tip[1]) / self.WORD_SCALE - 0.5)
            return f, 0.0, 1.0, tip, angle
        t -= self.T_WRITE
        if t < self.T_TO_CROSS:
            q = self._ease(t / self.T_TO_CROSS)
            tip = self._lerp(main_end, cross_start, q)
            tip = (tip[0], tip[1] - 14.0 * math.sin(math.pi * q))   # levanta no caminho
            return 1.0, 0.0, 1.0, tip, -3.0 * math.sin(math.pi * q)
        t -= self.T_TO_CROSS
        if t < self.T_CROSS:
            f = self._ease(t / self.T_CROSS)
            _, tip = self._partial(self._cross, f)
            return 1.0, f, 1.0, tip, 2.0
        t -= self.T_CROSS
        if t < self.T_HOLD:
            q = self._ease(min(1.0, t / 0.4))
            return 1.0, 1.0, 1.0, self._lerp(cross_end, rest, q), -4.0 * q
        t -= self.T_HOLD
        if t < self.T_RETURN:
            q = self._ease(t / self.T_RETURN)
            tip = self._lerp(rest, start, q)
            tip = (tip[0], tip[1] - 10.0 * math.sin(math.pi * q))
            return 1.0, 1.0, 1.0 - q, tip, -4.0 * (1.0 - q)
        t -= self.T_RETURN
        bob = 1.5 * math.sin(2.0 * math.pi * t / self.T_REST)
        return 0.0, 0.0, 0.0, (start[0], start[1] - bob), 0.0

    def _draw_stroke(self, snapshot, points, color, width=2.6):
        """Desenha a linha: Gsk (GTK >= 4.14) > cairo > pontinhos"""
        # 1) Caminho vetorial do próprio GTK
        if hasattr(Gsk, 'PathBuilder') and hasattr(snapshot, 'append_stroke'):
            try:
                builder = Gsk.PathBuilder.new()
                builder.move_to(*points[0])
                for x, y in points[1:]:
                    builder.line_to(x, y)
                stroke = Gsk.Stroke.new(width)
                stroke.set_line_cap(Gsk.LineCap.ROUND)
                stroke.set_line_join(Gsk.LineJoin.ROUND)
                snapshot.append_stroke(builder.to_path(), stroke, color)
                return
            except Exception:
                pass
        # 2) cairo (precisa de python3-gi-cairo)
        try:
            cr = snapshot.append_cairo(Graphene.Rect().init(0, 0, self.WIDTH, self.HEIGHT))
            cr.set_source_rgba(color.red, color.green, color.blue, color.alpha)
            cr.set_line_width(width)
            cr.set_line_cap(1)    # cairo.LINE_CAP_ROUND
            cr.set_line_join(1)   # cairo.LINE_JOIN_ROUND
            cr.move_to(*points[0])
            for x, y in points[1:]:
                cr.line_to(x, y)
            cr.stroke()
            return
        except Exception:
            pass
        # 3) Último recurso: pontinhos redondos ao longo do traço
        r = width / 2.0
        size = Graphene.Size().init(r, r)
        for x, y in points[::2]:
            rect = Graphene.Rect().init(x - r, y - r, width, width)
            rounded = Gsk.RoundedRect()
            rounded.init(rect, size, size, size, size)
            snapshot.push_rounded_clip(rounded)
            snapshot.append_color(color, rect)
            snapshot.pop()

    def do_snapshot(self, snapshot):
        main_f, cross_f, alpha, tip, angle = self._state()
        fg, accent = self._colors()

        # Escrita
        if alpha > 0.0:
            color = Gdk.RGBA()
            color.red, color.green, color.blue = accent.red, accent.green, accent.blue
            color.alpha = accent.alpha * 0.92 * alpha
            if main_f > 0.0:
                points, _ = self._partial(self._main, main_f)
                if len(points) > 1:
                    self._draw_stroke(snapshot, points, color)
            if cross_f > 0.0:
                points, _ = self._partial(self._cross, cross_f)
                if len(points) > 1:
                    self._draw_stroke(snapshot, points, color)

        # Lápis (girando levemente em torno da ponta)
        icon = self._icon()
        if icon is None:
            return
        size = self.PENCIL_SIZE
        snapshot.save()
        snapshot.translate(Graphene.Point().init(tip[0], tip[1]))
        if angle:
            snapshot.rotate(angle)
        snapshot.translate(Graphene.Point().init(-self.TIP[0] * size, -self.TIP[1] * size))
        if hasattr(icon, 'snapshot_symbolic'):          # GTK >= 4.6
            icon.snapshot_symbolic(snapshot, size, size, [fg])
        else:
            icon.snapshot(snapshot, size, size)
        snapshot.restore()


class WelcomeView(Gtk.Box):
    """Welcome view shown when no project is open"""

    __gtype_name__ = 'TacWelcomeView'

    __gsignals__ = {
        'create-project': (GObject.SIGNAL_RUN_FIRST, None, (str,)),
        'open-project': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
    }

    def __init__(self, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, **kwargs)
        self.set_vexpand(True)
        self.set_hexpand(True)
        self.set_valign(Gtk.Align.CENTER)
        self.set_halign(Gtk.Align.CENTER)
        self.set_spacing(24)

        # Main welcome content
        self._create_welcome_content()
        # Template selection
        self._create_template_section()
        # Recent projects (if any)
        self._create_recent_section()

    def _create_welcome_content(self):
        """Create main welcome content"""
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content_box.set_halign(Gtk.Align.CENTER)

        # Icon: lápis animado "escrevendo"
        icon = AnimatedPencil()
        icon.add_css_class("welcome-icon")
        content_box.append(icon)

        # Title
        title = Gtk.Label()
        title.set_markup("<span size='x-large' weight='bold'>" + _("Bem-vindo a TAC") + "</span>")
        title.set_halign(Gtk.Align.CENTER)
        content_box.append(title)

        # Subtitle
        subtitle = Gtk.Label()
        subtitle.set_markup("<span size='medium'>" + _("Técnica da Argumentação Contínua") + "</span>")
        subtitle.set_halign(Gtk.Align.CENTER)
        subtitle.add_css_class("dim-label")
        content_box.append(subtitle)

        # Description
        description = Gtk.Label()
        description.set_text(_("Crie textos acadêmicos estruturados com parágrafos guiados"))
        description.set_halign(Gtk.Align.CENTER)
        description.set_wrap(True)
        description.set_max_width_chars(50)
        content_box.append(description)

        # Help link section
        help_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        help_box.set_halign(Gtk.Align.CENTER)
        help_box.set_margin_top(16)
        
        wiki_button = Gtk.Button()
        wiki_button.set_label(_("Wiki Como Fazer"))
        wiki_button.set_icon_name('tac-help-browser-symbolic')
        wiki_button.add_css_class("flat")
        wiki_button.add_css_class("wiki-help-button")
        wiki_button.set_tooltip_text(_("Acesse a documentação online e tutoriais"))
        wiki_button.connect('clicked', self._on_wiki_clicked)
        help_box.append(wiki_button)
        
        content_box.append(help_box)

        self.append(content_box)


    def _create_template_section(self):
        """Create template selection section"""
        template_group = Adw.PreferencesGroup()
        template_group.set_title(_("Comece a Escrever"))
        template_group.set_description(_("Escolha um modelo para começar"))

        # Template cards
        # 1. Deafult
        row_std = Adw.ActionRow()
        row_std.set_title(_("Ensaio Acadêmico"))
        row_std.set_subtitle(_("Estrutura padrão (Humanas, Biológicas, etc.)"))

        btn_std = Gtk.Button()
        btn_std.set_label(_("Iniciar"))
        btn_std.add_css_class("suggested-action")
        btn_std.set_valign(Gtk.Align.CENTER)
        # Send 'standard' to main_window
        btn_std.connect('clicked', lambda btn: self.emit('create-project', 'standard'))

        row_std.add_suffix(btn_std)
        template_group.add(row_std)

        # 2. LaTeX
        row_latex = Adw.ActionRow()
        row_latex.set_title(_("Ensaio LaTeX"))
        row_latex.set_subtitle(_("Otimizado para Exatas (Suporte a fórmulas)"))

        btn_latex = Gtk.Button()
        btn_latex.set_label(_("Iniciar"))
        btn_latex.add_css_class("suggested-action") 
        btn_latex.set_valign(Gtk.Align.CENTER)
        # Send 'latex' to main_window
        btn_latex.connect('clicked', lambda btn: self.emit('create-project', 'latex'))

        row_latex.add_suffix(btn_latex)
        template_group.add(row_latex)

        # 3. IT Essay (New Implementation)
        row_it = Adw.ActionRow()
        row_it.set_title(_("Ensaio T.I."))
        row_it.set_subtitle(_("Focado em tecnologia (Suporte a blocos de código)"))

        btn_it = Gtk.Button()
        btn_it.set_label(_("Iniciar"))
        btn_it.add_css_class("suggested-action")
        btn_it.set_valign(Gtk.Align.CENTER)
        # Send 'it_essay' to main_window
        btn_it.connect('clicked', lambda btn: self.emit('create-project', 'it_essay'))

        row_it.add_suffix(btn_it)
        template_group.add(row_it)

        self.append(template_group)

    def _on_wiki_clicked(self, button):
        """Handle wiki button click - open external browser"""
        wiki_url = "https://github.com/narayanls/tac-writer/wiki"
        
        try:
            # Try Gtk.UriLauncher (GTK 4.10+)
            launcher = Gtk.UriLauncher.new(uri=wiki_url)
            launcher.launch(self.get_root(), None, None)
        except AttributeError:
            # Fallback
            try:
                Gio.AppInfo.launch_default_for_uri(wiki_url, None)
            except Exception as e:
                print(_("Não foi possível abrir URL da wiki: {}").format(e))
        except Exception as e:
            print(_("Erro ao lançar navegador: {}").format(e))

    def _create_recent_section(self):
        """Create recent projects section"""
        # TODO: Implement recent projects display
        pass


class ProjectListWidget(Gtk.Box):
    """Widget for displaying and selecting projects"""

    __gtype_name__ = 'TacProjectListWidget'

    __gsignals__ = {
        'project-selected': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
        'project-renamed':  (GObject.SIGNAL_RUN_FIRST, None, (str, str,)),  # (project_id, new_name)
    }

    def __init__(self, project_manager: ProjectManager, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, **kwargs)
        self.project_manager = project_manager
        self.set_vexpand(True)

        # ID do projeto aberto no editor (recebe a bolinha de acento)
        self._active_project_id = None

        # Search entry
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Pesquisar projetos..."))
        self.search_entry.set_hexpand(False)
        self.search_entry.set_margin_top(2)
        self.search_entry.set_margin_bottom(6)
        self.search_entry.set_margin_start(12)
        self.search_entry.set_margin_end(12)
        self.search_entry.connect('search-changed', self._on_search_changed)
        self.append(self.search_entry)

        # Scrolled window for project list
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)

        # Project list
        self.project_list = Gtk.ListBox()
        self.project_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.project_list.add_css_class("tac-project-list")
        self.project_list.connect('row-activated', self._on_project_activated)
        self.project_list.set_filter_func(self._filter_projects)

        scrolled.set_child(self.project_list)
        self.append(scrolled)

        # Load projects
        self.refresh_projects()

    def refresh_projects(self):
        """Refresh the project list"""
        # Clear existing projects
        child = self.project_list.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.project_list.remove(child)
            child = next_child

        # Load projects
        projects = self.project_manager.list_projects()

        for project_info in projects:
            row = self._create_project_row(project_info)
            self.project_list.append(row)
            
    def update_project_statistics(self, project_id: str, stats: dict):
        """Update statistics for a specific project without full refresh"""
        child = self.project_list.get_first_child()
        while child:
            if hasattr(child, 'project_info') and child.project_info['id'] == project_id:
                # Update the project info
                child.project_info['statistics'] = stats
                
                # Update the stats label if it exists
                if hasattr(child, 'stats_label'):
                    words = stats.get('total_words', 0)
                    paragraphs = stats.get('total_paragraphs', 0)
                    stats_text = FormatHelper.format_project_stats(words, paragraphs)
                    child.stats_label.set_text(stats_text)
                break
            child = child.get_next_sibling()

    def _create_project_row(self, project_info):
        """Create a row for a project"""
        row = Gtk.ListBoxRow()
        row.project_info = project_info
        row.add_css_class("tac-project-row")

        # Linha: [bolinha] [nome/estatísticas]
        # O espaço da bolinha é reservado em todas as linhas para que os
        # nomes não "pulem" quando o projeto ativo muda.
        outer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer_box.set_margin_start(6)

        active_dot = Gtk.Box()
        active_dot.add_css_class("tac-active-dot")
        active_dot.set_valign(Gtk.Align.START)
        active_dot.set_halign(Gtk.Align.CENTER)
        active_dot.set_margin_top(14)  # centraliza na linha do nome
        outer_box.append(active_dot)
        row.active_dot = active_dot

        # Main box
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_hexpand(True)
        box.set_margin_end(12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)

        # Header with name and date
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)

        # Project name
        name_label = Gtk.Label()
        name_label.set_text(project_info['name'])
        name_label.set_halign(Gtk.Align.START)
        name_label.set_ellipsize(3)
        name_label.add_css_class("heading")
        header_box.append(name_label)

        # Spacer
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header_box.append(spacer)

        # Action buttons (initially hidden)
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions_box.set_visible(False)

        # Edit button
        edit_button = Gtk.Button()
        edit_button.set_icon_name('tac-edit-symbolic')
        edit_button.set_tooltip_text(_("Renomear projeto"))
        edit_button.add_css_class("flat")
        edit_button.add_css_class("circular")
        edit_button.connect('clicked', lambda b: self._on_edit_project(project_info))
        actions_box.append(edit_button)

        # Delete button
        delete_button = Gtk.Button()
        delete_button.set_icon_name('tac-user-trash-symbolic')
        delete_button.set_tooltip_text(_("Excluir projeto"))
        delete_button.add_css_class("flat")
        delete_button.add_css_class("circular")
        delete_button.connect('clicked', lambda b: self._on_delete_project(project_info))
        actions_box.append(delete_button)

        header_box.append(actions_box)

        # Modification date
        if project_info.get('modified_at'):
            try:
                modified_dt = datetime.fromisoformat(project_info['modified_at'])
                date_label = Gtk.Label()
                date_label.set_text(FormatHelper.format_datetime(modified_dt, 'short'))
                date_label.add_css_class("caption")
                date_label.add_css_class("dim-label")
                header_box.append(date_label)
            except (ValueError, TypeError):
                pass

        box.append(header_box)

        # Statistics
        stats = project_info.get('statistics', {})
        if stats:
            stats_label = Gtk.Label()
            words = stats.get('total_words', 0)
            paragraphs = stats.get('total_paragraphs', 0)
            stats_text = FormatHelper.format_project_stats(words, paragraphs)
            stats_label.set_text(stats_text)
            stats_label.set_halign(Gtk.Align.START)
            stats_label.add_css_class("caption")
            stats_label.add_css_class("dim-label")
            box.append(stats_label)
            
            # Store reference to stats label for easy updating
            row.stats_label = stats_label

        # Setup hover effect
        hover_controller = Gtk.EventControllerMotion()
        hover_controller.connect('enter', lambda c, x, y: actions_box.set_visible(True))
        hover_controller.connect('leave', lambda c: actions_box.set_visible(False))
        row.add_controller(hover_controller)

        outer_box.append(box)
        row.set_child(outer_box)
        self._apply_active_state(row)
        return row

    def set_active_project(self, project_id):
        """Marca o projeto aberto no editor (None = nenhum)"""
        self._active_project_id = project_id
        child = self.project_list.get_first_child()
        while child:
            if hasattr(child, 'active_dot'):
                self._apply_active_state(child)
            child = child.get_next_sibling()

    def _apply_active_state(self, row):
        """Liga/desliga a bolinha pulsante de uma linha"""
        is_active = (
            self._active_project_id is not None
            and row.project_info.get('id') == self._active_project_id
        )
        if is_active:
            row.active_dot.add_css_class("active")
            row.add_css_class("tac-active")
        else:
            row.active_dot.remove_css_class("active")
            row.remove_css_class("tac-active")

    def _on_project_activated(self, listbox, row):
        """Handle project activation"""
        if row and hasattr(row, 'project_info'):
            self.emit('project-selected', row.project_info)

    def _on_search_changed(self, search_entry):
        """Handle search text change"""
        self.project_list.invalidate_filter()

    def _filter_projects(self, row):
        """Filter projects based on search text"""
        search_text = self.search_entry.get_text().lower()
        if not search_text:
            return True

        if hasattr(row, 'project_info'):
            project_name = row.project_info.get('name', '').lower()
            project_desc = row.project_info.get('description', '').lower()
            return search_text in project_name or search_text in project_desc

        return True

    def _on_edit_project(self, project_info):
        """Handle project rename"""
        parent = self.get_root()

        entry = Gtk.Entry()
        entry.set_text(project_info['name'])
        entry.set_margin_start(20)
        entry.set_margin_end(20)
        entry.set_margin_top(10)
        entry.set_margin_bottom(10)

        def do_rename(dlg):
            new_name = entry.get_text().strip()
            if new_name and new_name != project_info['name']:
                project = self.project_manager.load_project(project_info['id'])
                if project:
                    project.name = new_name
                    self.project_manager.save_project(project)
                    self.refresh_projects()
                    self.emit('project-renamed', project_info['id'], new_name)

        if hasattr(Adw, 'AlertDialog'):
            dialog = Adw.AlertDialog(
                heading=_("Renomear Projeto"),
                body=_("Digite novo nome para '{}'").format(project_info['name']),
                close_response="cancel",
            )
            dialog.set_extra_child(entry)
            dialog.add_response("cancel", _("Cancelar"))
            dialog.add_response("rename", _("Renomear"))
            dialog.set_response_appearance("rename", Adw.ResponseAppearance.SUGGESTED)

            def on_choose(d, result):
                try:
                    resp = d.choose_finish(result)
                except Exception:
                    resp = "cancel"
                if resp == "rename":
                    do_rename(d)

            entry.connect('activate', lambda e: dialog.response("rename"))
            dialog.choose(parent, None, on_choose)
        else:
            dialog = Adw.MessageDialog.new(
                parent,
                _("Renomear Projeto"),
                _("Digite novo nome para '{}'").format(project_info['name'])
            )
            dialog.set_extra_child(entry)
            dialog.add_response("cancel", _("Cancelar"))
            dialog.add_response("rename", _("Renomear"))
            dialog.set_response_appearance("rename", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("rename")

            def on_response(d, response):
                if response == "rename":
                    do_rename(d)
                d.destroy()

            entry.connect('activate', lambda e: on_response(dialog, "rename"))
            dialog.connect('response', on_response)
            dialog.present()

    def _on_delete_project(self, project_info):
        """Handle project deletion"""
        parent = self.get_root()
        if hasattr(Adw, 'AlertDialog'):
            dialog = Adw.AlertDialog(
                heading=_("Excluir '{}'?").format(project_info['name']),
                body=_("Este projeto será movido para a lixeira e pode ser recuperado."),
                close_response="cancel",
            )
            dialog.add_response("cancel", _("Cancelar"))
            dialog.add_response("delete", _("Excluir"))
            dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

            def on_choose(d, result):
                try:
                    resp = d.choose_finish(result)
                except Exception:
                    resp = "cancel"
                if resp == "delete":
                    success = self.project_manager.delete_project(project_info['id'])
                    if success:
                        self.refresh_projects()

            dialog.choose(parent, None, on_choose)
        else:
            dialog = Adw.MessageDialog.new(
                parent,
                _("Excluir '{}'?").format(project_info['name']),
                _("Este projeto será movido para a lixeira e pode ser recuperado.")
            )
            dialog.add_response("cancel", _("Cancelar"))
            dialog.add_response("delete", _("Excluir"))
            dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")

            def on_response(dialog, response):
                if response == "delete":
                    success = self.project_manager.delete_project(project_info['id'])
                    if success:
                        self.refresh_projects()
                dialog.destroy()

            dialog.connect('response', on_response)
            dialog.present()


class ParagraphEditor(Gtk.Box):
    """Editor for individual paragraphs"""

    __gtype_name__ = 'TacParagraphEditor'

    __gsignals__ = {
        'content-changed': (GObject.SIGNAL_RUN_FIRST, None, ()),
        'remove-requested': (GObject.SIGNAL_RUN_FIRST, None, (str,)),
        'paragraph-reorder': (GObject.SIGNAL_RUN_FIRST, None, (str, str, str)),
        'type-change-requested': (GObject.SIGNAL_RUN_FIRST, None, (str, str)),
        'insert-after-requested': (GObject.SIGNAL_RUN_FIRST, None, (str, str)),
    }

    def __init__(self, paragraph: Paragraph, config=None, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, **kwargs)
        self.paragraph = paragraph
        self.config = config
        self.text_view = None
        self.text_buffer = None
        self.is_dragging = False

        self.drag_start_x = 0
        self.drag_start_y = 0
        
        # Spell check components - initialize once
        self.spell_checker = None
        self.spell_helper = None
        self._spell_check_setup = False
        
        # Footnote badge reference
        self.footnote_badge = None
        
        self.set_spacing(8)
        self.add_css_class("card")
        self.set_margin_start(4)
        self.set_margin_end(4)
        self.set_margin_top(4)
        self.set_margin_bottom(4)

        # Create text editor
        self._create_text_editor()
        # Create header
        self._create_header()
        # Setup drag and drop
        self._setup_drag_and_drop()
        
        # Use 'map' instead of 'realize'
        self.connect('map', self._on_map)

    def _on_map(self, widget):
        """Called when widget is mapped to screen (visible)"""
        try:
            formatting = self.paragraph.formatting
            
            # Logic for LaTeX
            if self.paragraph.type == ParagraphType.LATEX:
                font_family = 'Monospace'
                font_size = formatting.get('font_size', 11)
                
                # Add specific visual style
                css_provider = Gtk.CssProvider()
                css = """
                .latex-view {
                    font-family: 'Monospace';
                    background-color: alpha(@theme_fg_color, 0.05);
                    border-radius: 4px;
                    padding: 6px;
                }
                """
                css_provider.load_from_data(css, -1)
                self.text_view.get_style_context().add_provider(
                    css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )
                self.text_view.add_css_class("latex-view")
                
            # Logic for Code Block
            elif self.paragraph.type == ParagraphType.CODE:
                font_family = 'Monospace'
                font_size = formatting.get('font_size', 10)
                
                # Add specific visual style for Code
                css_provider = Gtk.CssProvider()
                css = """
                .code-view {
                    font-family: 'Monospace';
                    background-color: #f3f3f3;
                    color: #2e3436;
                    border: 1px solid alpha(#000000, 0.1);
                    border-radius: 4px;
                    padding: 8px;
                }
                """

                css_provider.load_from_data(css, -1)
                self.text_view.get_style_context().add_provider(
                    css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )
                self.text_view.add_css_class("code-view")

            else:
                # Default type
                font_family = formatting.get('font_family', 'Adwaita Sans')
                font_size = formatting.get('font_size', 12)

            # Use CSS cache instead of creating individual provider
            css_cache = get_cached_css_provider(font_family, font_size)
            self.text_view.add_css_class(css_cache['class_name'])

            # CORREÇÃO: Aplica o CSS de forma segura, evitando bugs de interface em múltiplas fontes
            if not css_cache.get('applied', False):
                display = Gdk.Display.get_default()
                if display:
                    Gtk.StyleContext.add_provider_for_display(
                        display,
                        css_cache['provider'],
                        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                    )
                css_cache['applied'] = True

            self._apply_formatting()
            
        except Exception as e:
            print(f"Error during paragraph editor initialization: {e}", flush=True)


    def _setup_spell_check(self):
        """Setup spell check once when text view is ready"""
        # If LATEX or CODE disable spellcheck
        if self.paragraph.type in [ParagraphType.LATEX, ParagraphType.CODE]:
            return False
        # DEBUG: Call tracking
        print(f"DEBUG: Tentando setup spell check para {self.paragraph.id[:8]}...", flush=True)

        if self._spell_check_setup or not self.text_view:
            return False # Retorna False para parar o timeout
        
        print(f"DEBUG: self.config = {self.config}", flush=True)
        print(f"DEBUG: self.config type = {type(self.config)}", flush=True)
        if self.config:
            print(f"DEBUG: spell_check_enabled = {self.config.get_spell_check_enabled()}", flush=True)
        if not self.config or not self.config.get_spell_check_enabled():
            print("DEBUG: Spell check desabilitado na config ou config ausente.", flush=True)
        
            return False
        
        try:
            # Try to get the helper from the main window, otherwise it will create a new one
            root = self.get_root()
            if root and hasattr(root, 'spell_helper'):
                self.spell_helper = root.spell_helper
            else:
                if not hasattr(self, 'local_spell_helper'):
                    self.local_spell_helper = SpellCheckHelper(self.config)
                self.spell_helper = self.local_spell_helper
            
            self.spell_checker = self.spell_helper.setup_spell_check(self.text_view)
            
            if self.spell_checker:
                self._spell_check_setup = True
            
        except Exception as e:
            print(f"Spell check setup failed: {e}", flush=True)
            import traceback
            traceback.print_exc()
            
        return False

    def _create_header(self):
        """Create paragraph header with type and controls"""
        # Setup action group for type change and insert operations
        self._setup_paragraph_actions()

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_box.set_margin_start(12)
        header_box.set_margin_end(12)
        header_box.set_margin_top(8)
        header_box.set_margin_bottom(4)

        # Drag Handle
        self.drag_handle = Gtk.Button()
        self.drag_handle.set_icon_name('open-menu-symbolic')
        self.drag_handle.set_icon_name('view-grid-symbolic') 
        self.drag_handle.add_css_class("flat")
        self.drag_handle.add_css_class("drag-handle")
        self.drag_handle.set_tooltip_text(_("Arraste para mover"))
        self.drag_handle.set_cursor(Gdk.Cursor.new_from_name("grab", None))
        header_box.append(self.drag_handle)
        
        # Type change menu button (click to change paragraph type)
        self.type_menu_button = Gtk.MenuButton()
        self.type_menu_button.set_label(self._get_type_label())
        self.type_menu_button.add_css_class("flat")
        self.type_menu_button.add_css_class("caption")
        self.type_menu_button.set_tooltip_text(_("Clique para alterar o tipo"))
        self.type_menu_button.set_halign(Gtk.Align.START)

        if self.paragraph.type not in Paragraph._STRUCTURED_TYPES:
            change_type_menu = self._build_type_menu('para.change_type')
            self.type_menu_button.set_menu_model(change_type_menu)
        else:
            self.type_menu_button.set_sensitive(False)

        header_box.append(self.type_menu_button)

        # Spacer
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header_box.append(spacer)

        # References Button (Introduction, Argument, Quote, Resumption, Conclusion)
        citation_types = [
            ParagraphType.INTRODUCTION, 
            ParagraphType.ARGUMENT, 
            ParagraphType.QUOTE, 
            ParagraphType.ARGUMENT_RESUMPTION, 
            ParagraphType.CONCLUSION
        ]
        
        if self.paragraph.type in citation_types:
            citation_btn = Gtk.Button()
            citation_btn.set_icon_name('tac-user-bookmarks-symbolic')
            citation_btn.set_tooltip_text(_("Inserir Citação do Catálogo"))
            citation_btn.add_css_class("flat")
            citation_btn.connect('clicked', self._on_citation_clicked)
            header_box.append(citation_btn)

        # Footnote button with badge (only for specific types)
        if self.paragraph.type in [ParagraphType.INTRODUCTION, ParagraphType.ARGUMENT, ParagraphType.CONCLUSION, ParagraphType.ARGUMENT_RESUMPTION]:
            # Horizontal container for button + badge
            footnote_container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            footnote_container.set_halign(Gtk.Align.CENTER)
            footnote_container.set_valign(Gtk.Align.CENTER)
            
            # Footnote button
            footnote_button = Gtk.Button()
            footnote_button.set_icon_name('tac-text-x-generic-symbolic')
            footnote_button.set_tooltip_text(_("Gerenciar notas de rodapé"))
            footnote_button.add_css_class("flat")
            footnote_button.connect('clicked', self._on_footnote_clicked)
            footnote_container.append(footnote_button)
            
            # Badge (small, next to button)
            self.footnote_badge = Gtk.Label()
            self.footnote_badge.add_css_class("footnote-badge")
            self.footnote_badge.set_halign(Gtk.Align.CENTER)
            self.footnote_badge.set_valign(Gtk.Align.CENTER)
            self.footnote_badge.set_opacity(0.0)  # Start invisible
            footnote_container.append(self.footnote_badge)
            
            header_box.append(footnote_container)
            
            # Update badge with initial count
            self._update_footnote_badge()
        else:
            # Initialize badge as None for other types
            self.footnote_badge = None

        # Container for buttons (Lazy Loading)
        self.format_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.format_box.add_css_class("linked")
        
        # Flag to know if the buttons have already been created
        self._formatting_buttons_created = False
        
        header_box.append(self.format_box)

        # Spell check toggle button
        if SPELL_CHECK_AVAILABLE and self.config and self.paragraph.type not in [ParagraphType.LATEX, ParagraphType.CODE]:
            self.spell_button = Gtk.ToggleButton()
            self.spell_button.set_icon_name('tac-tools-check-spelling-symbolic')
            self.spell_button.set_tooltip_text(_("Alternar verificação ortográfica"))
            self.spell_button.add_css_class("flat")
            self.spell_button.set_active(self.config.get_spell_check_enabled())
            self.spell_button.connect('toggled', self._on_spell_check_toggled)
            header_box.append(self.spell_button)

        # Word count
        self.word_count_label = Gtk.Label()
        self.word_count_label.add_css_class("caption")
        self.word_count_label.add_css_class("dim-label")
        self._update_word_count()
        header_box.append(self.word_count_label)

        # Insert paragraph after this one
        insert_button = Gtk.MenuButton()
        insert_button.set_icon_name('tac-list-add-symbolic')
        insert_button.set_tooltip_text(_("Inserir novo parágrafo após este"))
        insert_button.add_css_class("flat")
        insert_menu = self._build_type_menu('para.insert_after')
        insert_button.set_menu_model(insert_menu)
        header_box.append(insert_button)

        # Remove button
        remove_button = Gtk.Button()
        remove_button.set_icon_name('tac-edit-delete-symbolic')
        remove_button.set_tooltip_text(_("Remover parágrafo"))
        remove_button.add_css_class("flat")
        remove_button.connect('clicked', self._on_remove_clicked)
        header_box.append(remove_button)

        self.append(header_box)

    def _on_format_clicked(self, button, tag_name):
        """Handle formatting button clicks"""
        bounds = self.text_buffer.get_selection_bounds()
        if not bounds:
            # Show popover warning
            popover = Gtk.Popover()
            label = Gtk.Label(label=_("Selecione uma palavra ou seção para formatar primeiro."))
            label.set_margin_start(10)
            label.set_margin_end(10)
            label.set_margin_top(10)
            label.set_margin_bottom(10)
            popover.set_child(label)
            popover.set_parent(button)
            popover.popup()
            return
        
        start, end = bounds
        
        # Check if tag is present at the start of selection to toggle
        tag = self.text_buffer.get_tag_table().lookup(tag_name)
        if not tag:
            return

        # Simple toggle logic: if start has tag, remove from whole selection. Else apply.
        if start.has_tag(tag):
            self.text_buffer.remove_tag_by_name(tag_name, start, end)
        else:
            self.text_buffer.apply_tag_by_name(tag_name, start, end)

        # Forces update for saving tags <b>, <i>, etc.
        self._on_text_changed(self.text_buffer)

    def _on_spell_check_toggled(self, button):
        """Handle spell check toggle"""
        if not self.spell_helper or not self.text_view:
            return

        enabled = button.get_active()

        # Save config BEFORE setup
        if self.config:
            self.config.set_spell_check_enabled(enabled)

        if enabled and not self._spell_check_setup:
            self._setup_spell_check()
        elif self.spell_checker:
            try:
                self.spell_helper.enable_spell_check(self.text_view, enabled)
            except Exception as e:
                print(_("Erro ao alternar verificação ortográfica: {}").format(e))

    def _create_text_editor(self):
        """Create the text editing area"""
        # Text buffer
        self.text_buffer = Gtk.TextBuffer()

        # Define Formatting Tags
        tag_table = self.text_buffer.get_tag_table()
        if not tag_table.lookup('bold'):
            self.text_buffer.create_tag('bold', weight=Pango.Weight.BOLD)
        if not tag_table.lookup('italic'):
            self.text_buffer.create_tag('italic', style=Pango.Style.ITALIC)
        if not tag_table.lookup('underline'):
            self.text_buffer.create_tag('underline', underline=Pango.Underline.SINGLE)
        # ------------------------------

        # Use new method for formatting text
        self._set_content_from_storage(self.paragraph.content)

        # Connect signal AFTER loading text
        self.text_buffer.connect('changed', self._on_text_changed)

        # Text view
        self.text_view = Gtk.TextView()
        self.text_view.add_css_class("paragraph-text-view")
        self.text_view.set_buffer(self.text_buffer)
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD)
        self.text_view.set_accepts_tab(False)
        self.text_view.set_margin_start(12)
        self.text_view.set_margin_end(12)
        self.text_view.set_margin_top(8)
        self.text_view.set_margin_bottom(12)

        # Scrolled window
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(100)
        scrolled.set_max_content_height(300)
        scrolled.set_child(self.text_view)

        self.append(scrolled)

        # Detect focus to create toolbar on demand
        focus_controller = Gtk.EventControllerFocus()
        focus_controller.connect("enter", self._on_focus_enter)
        self.text_view.add_controller(focus_controller)

    def _on_focus_enter(self, controller):
        """Called when text view gains focus"""
        self._ensure_formatting_buttons()

        # Active spellcheck only when focus
        if not self._spell_check_setup:
            GLib.idle_add(self._setup_spell_check)

    def _ensure_formatting_buttons(self):
        """Create formatting buttons only when needed"""
        if self._formatting_buttons_created:
            return

        # If LaTeX or CODE, do not create text formatting buttons
        if self.paragraph.type in [ParagraphType.LATEX, ParagraphType.CODE]:
            return

        # Bold
        img_bold = Gtk.Image.new_from_icon_name('tac-format-text-bold-symbolic')
        img_bold.set_pixel_size(24)
        btn_bold = Gtk.Button()
        btn_bold.set_child(img_bold)
        btn_bold.set_tooltip_text(_("Negrito"))
        btn_bold.add_css_class("flat")
        btn_bold.connect('clicked', lambda b: self._on_format_clicked(b, 'bold'))
        self.format_box.append(btn_bold)
        
        # Italic
        btn_italic = Gtk.Button(icon_name='tac-format-text-italic-symbolic')
        btn_italic.set_tooltip_text(_("Itálico"))
        btn_italic.add_css_class("flat")
        btn_italic.connect('clicked', lambda b: self._on_format_clicked(b, 'italic'))
        self.format_box.append(btn_italic)
        
        # Underline
        btn_underline = Gtk.Button(icon_name='tac-format-text-underline-symbolic')
        btn_underline.set_tooltip_text(_("Sublinhado"))
        btn_underline.add_css_class("flat")
        btn_underline.connect('clicked', lambda b: self._on_format_clicked(b, 'underline'))
        self.format_box.append(btn_underline)

        self._formatting_buttons_created = True

    # NEW DEFS FOR FORMATTING PERSISTENCE
    def _get_content_for_storage(self) -> str:
        """
        Serializes the buffer content into a string with HTML-like tags 
        (<b>, <i>, <u>) for storage.
        """
        if not self.text_buffer:
            return ""

        start_iter = self.text_buffer.get_start_iter()
        end_iter = self.text_buffer.get_end_iter()
        
        if start_iter.equal(end_iter):
            return ""

        output = []
        current_iter = start_iter
        
        while not current_iter.is_end():
            # Find the next point where tags change or the end of text
            next_iter = current_iter.copy()
            if not next_iter.forward_to_tag_toggle(None):
                next_iter = end_iter

            # Get the text from this segment
            text_segment = self.text_buffer.get_text(current_iter, next_iter, False)
            
            # Check which tags are active at the beginning of this segment
            tags = current_iter.get_tags()
            tag_names = [t.get_property('name') for t in tags]
            
            # Apply opening tags
            if 'bold' in tag_names: output.append('<b>')
            if 'italic' in tag_names: output.append('<i>')
            if 'underline' in tag_names: output.append('<u>')
            
            output.append(text_segment)
            
            # Aplicar tags de fechamento (na ordem inversa)
            if 'underline' in tag_names: output.append('</u>')
            if 'italic' in tag_names: output.append('</i>')
            if 'bold' in tag_names: output.append('</b>')
            
            current_iter = next_iter

        return "".join(output)

    def _set_content_from_storage(self, html_content: str):
        """
        Parses the stored string with tags and applies them to the buffer.
        """
        if not self.text_buffer:
            return

        # Clear current buffer
        self.text_buffer.set_text("")
        
        if not html_content:
            return

        # Regex to separate tags from text
        # Capture <b>, </b>, <i>, </i>, <u>, </u>
        parts = re.split(r'(</?[biu]>)', html_content)
        
        active_tags = set()
        
        for part in parts:
            if not part:
                continue
                
            if part == '<b>':
                active_tags.add('bold')
            elif part == '</b>':
                active_tags.discard('bold')
            elif part == '<i>':
                active_tags.add('italic')
            elif part == '</i>':
                active_tags.discard('italic')
            elif part == '<u>':
                active_tags.add('underline')
            elif part == '</u>':
                active_tags.discard('underline')
            else:
                iter_loc = self.text_buffer.get_end_iter()
                
                if active_tags:
                    # Native GTK method: inserts and applies tags at once
                    self.text_buffer.insert_with_tags_by_name(iter_loc, part, *list(active_tags))
                else:
                    self.text_buffer.insert(iter_loc, part)

    def _setup_dnd_styles(self):
        """Setup specific Drag and Drop visual styles (Efeito Kanri - Margens)"""
        css_provider = Gtk.CssProvider()
        
        # Using margin instead of border
        css = """
        .drop-target-top {
            margin-top: 60px;
            transition: margin 0.15s ease-out;
            background-image: linear-gradient(to bottom, @accent_color 2px, transparent 2px);
        }
        
        .drop-target-bottom {
            margin-bottom: 60px;
            transition: margin 0.15s ease-out;
            background-image: linear-gradient(to top, @accent_color 2px, transparent 2px);
        }
        
        .dragging {
            opacity: 0.15;
        }
        """
        try:
            css_provider.load_from_data(css, -1)
            self.get_style_context().add_provider(
                css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        except Exception as e:
            print(f"Erro ao carregar estilos DnD: {e}")

    def _setup_drag_and_drop(self):
        """Setup drag and drop functionality using Global State for stability"""
        
        # DRAG SOURCE
        drag_source = Gtk.DragSource()
        drag_source.set_actions(Gdk.DragAction.MOVE)
        
        drag_source.connect('prepare', self._on_drag_prepare)
        drag_source.connect('drag-begin', self._on_drag_begin)
        drag_source.connect('drag-end', self._on_drag_end)
        
        if hasattr(self, 'drag_handle'):
            self.drag_handle.add_controller(drag_source)
        else:
            self.add_controller(drag_source)

    def _on_drag_prepare(self, drag_source, x, y):
        """Prepare drag - Set global state and return dummy content"""
        global _CURRENT_DRAG_ID

        self.drag_start_x = x
        self.drag_start_y = y

        # Saves the ID to the Python global variable
        _CURRENT_DRAG_ID = self.paragraph.id
        return Gdk.ContentProvider.new_for_value("")

    def _on_drag_begin(self, drag_source, drag):
        """Start drag operation"""
        self.is_dragging = True
        self.add_css_class("dragging")
        
        if hasattr(self, 'drag_handle'):
            self.drag_handle.set_cursor(Gdk.Cursor.new_from_name("grabbing", None))

        try:
            paintable = Gtk.WidgetPaintable.new(self)
            
            # Try "grab" middle card
            icon_x = self.get_width() // 2
            icon_y = 20 # Top card
            
            drag_source.set_icon(paintable, icon_x, icon_y)
                
        except Exception as e:
            print(f"Erro no drag icon: {e}")

    def _on_drag_end(self, drag_source, drag, delete_data):
        """End drag operation - Clear global state"""
        global _CURRENT_DRAG_ID
        self.is_dragging = False
        self.remove_css_class("dragging")
        
        # Clears the global variable
        _CURRENT_DRAG_ID = None
        
        if hasattr(self, 'drag_handle'):
            self.drag_handle.set_cursor(Gdk.Cursor.new_from_name("grab", None))

    def _get_type_label(self) -> str:
        """Get display label for paragraph type"""
        type_labels = {
            ParagraphType.TITLE_1: _("Título 1"),
            ParagraphType.TITLE_2: _("Título 2"),
            ParagraphType.EPIGRAPH: _("Epígrafe"),
            ParagraphType.INTRODUCTION: _("Introdução"),
            ParagraphType.ARGUMENT: _("Argumento"),
            ParagraphType.ARGUMENT_RESUMPTION: _("Retomada do Argumento"),
            ParagraphType.QUOTE: _("Citação"),
            ParagraphType.CONCLUSION: _("Conclusão"),
            ParagraphType.LATEX: _("Equação LaTeX"),
            ParagraphType.CODE: _("Bloco de Código")
        }
        return type_labels.get(self.paragraph.type, _("Parágrafo"))

    def _setup_paragraph_actions(self):
        """Setup action group for paragraph-level operations (type change, insert)"""
        action_group = Gio.SimpleActionGroup()

        change_action = Gio.SimpleAction.new('change_type', GLib.VariantType.new('s'))
        change_action.connect('activate', self._on_change_type_activated)
        action_group.add_action(change_action)

        insert_action = Gio.SimpleAction.new('insert_after', GLib.VariantType.new('s'))
        insert_action.connect('activate', self._on_insert_after_activated)
        action_group.add_action(insert_action)

        self.insert_action_group('para', action_group)

    def _build_type_menu(self, action_name):
        """Build a Gio.Menu listing all text-based paragraph types"""
        menu = Gio.Menu()
        for label, ptype in [
            (_("Título 1"), ParagraphType.TITLE_1),
            (_("Título 2"), ParagraphType.TITLE_2),
            (_("Epígrafe"), ParagraphType.EPIGRAPH),
            (_("Introdução"), ParagraphType.INTRODUCTION),
            (_("Argumento"), ParagraphType.ARGUMENT),
            (_("Retomada do Argumento"), ParagraphType.ARGUMENT_RESUMPTION),
            (_("Citação"), ParagraphType.QUOTE),
            (_("Conclusão"), ParagraphType.CONCLUSION),
            (_("Equação LaTeX"), ParagraphType.LATEX),
            (_("Bloco de Código"), ParagraphType.CODE),
        ]:
            menu.append(label, f"{action_name}('{ptype.value}')")
        return menu

    def _on_change_type_activated(self, action, param):
        """Handle paragraph type change request"""
        new_type = param.get_string()
        self.emit('type-change-requested', self.paragraph.id, new_type)

    def _on_insert_after_activated(self, action, param):
        """Handle insert paragraph after this one request"""
        new_type = param.get_string()
        self.emit('insert-after-requested', self.paragraph.id, new_type)

    def _apply_formatting(self):
        """Apply formatting using TextBuffer tags (GTK4 mode)"""
        if not self.text_buffer or not self.text_view:
            return
    
        formatting = self.paragraph.formatting

        # Create text tags
        tag_table = self.text_buffer.get_tag_table()

        # Usar um nome de tag único para garantir isolamento total
        tag_name = f"base_format_{id(self)}"
        
        existing_tag = tag_table.lookup(tag_name)
        if existing_tag:
            tag_table.remove(existing_tag)

        # Create new formatting tag
        format_tag = self.text_buffer.create_tag(tag_name)
        # PRIORIDADE 0 para permitir que os botões de negrito/itálico do usuário funcionem por cima
        format_tag.set_priority(0)

        # -- PROTEÇÃO CONTRA VAZAMENTO --
        is_quote_epigraph = self.paragraph.type in [ParagraphType.QUOTE, ParagraphType.EPIGRAPH]
        is_title = self.paragraph.type in [ParagraphType.TITLE_1, ParagraphType.TITLE_2]
        
        # Weight (Negrito)
        if is_title or formatting.get('bold', False):
            format_tag.set_property("weight", Pango.Weight.BOLD)
        else:
            format_tag.set_property("weight", Pango.Weight.NORMAL)

        # Style (Itálico)
        if is_quote_epigraph:
            format_tag.set_property("style", Pango.Style.ITALIC)
        else:
            format_tag.set_property("style", Pango.Style.NORMAL)
            
        # Underline
        if formatting.get('underline', False):
            format_tag.set_property("underline", Pango.Underline.SINGLE)
        else:
            format_tag.set_property("underline", Pango.Underline.NONE)

        # Apply tag to all text
        start_iter = self.text_buffer.get_start_iter()
        end_iter = self.text_buffer.get_end_iter()
        self.text_buffer.apply_tag(format_tag, start_iter, end_iter)

        # Apply margins - protegendo o recuo padrão da Citação ABNT
        left_margin = 4.0 if self.paragraph.type == ParagraphType.QUOTE else formatting.get('indent_left', 0.0)
        right_margin = formatting.get('indent_right', 0.0)
        
        self.text_view.set_left_margin(int(left_margin * 28))
        self.text_view.set_right_margin(int(right_margin * 28))

    def _update_word_count(self):
        """Update word count display"""
         # Check if label already exist before use it
        if not hasattr(self, 'word_count_label') or self.word_count_label is None:
            return
        word_count = TextHelper.count_words(self.paragraph.content)
        self.word_count_label.set_text(_("{count} palavras").format(count=word_count))

    def _on_text_changed(self, buffer):
        """Handle text changes"""
        # Use method that capture formatting tags
        formatted_text = self._get_content_for_storage()

        self.paragraph.update_content(formatted_text)
        self._update_word_count()
        self.emit('content-changed')

    def _on_remove_clicked(self, button):
        """Handle remove button click"""
        parent = self.get_root()
        if hasattr(Adw, 'AlertDialog'):
            dialog = Adw.AlertDialog(
                heading=_("Remover Parágrafo?"),
                body=_("Esta ação não pode ser desfeita."),
                close_response="cancel",
            )
            dialog.add_response("cancel", _("Cancelar"))
            dialog.add_response("remove", _("Remover"))
            dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

            def on_choose(d, result):
                try:
                    resp = d.choose_finish(result)
                except Exception:
                    resp = "cancel"
                if resp == "remove":
                    self.emit('remove-requested', self.paragraph.id)

            dialog.choose(parent, None, on_choose)
        else:
            dialog = Adw.MessageDialog.new(
                parent,
                _("Remover Parágrafo?"),
                _("Esta ação não pode ser desfeita.")
            )
            dialog.add_response("cancel", _("Cancelar"))
            dialog.add_response("remove", _("Remover"))
            dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.connect('response', self._on_remove_confirmed)
            dialog.present()

    def _on_remove_confirmed(self, dialog, response):
        """Handle remove confirmation (fallback for old libadwaita)"""
        if response == "remove":
            self.emit('remove-requested', self.paragraph.id)
        dialog.destroy()
        
    def _on_footnote_clicked(self, button):
        """Handle footnote button click"""
        dialog = FootnoteDialog(self.get_root(), self.paragraph)
        dialog.connect('footnotes-updated', self._on_footnotes_updated)
        dialog.present()

    def _on_citation_clicked(self, button):
        """Handle citation insertion click"""
        # 1. Access references from MainWindow -> CurrentProject
        root = self.get_root()
        if not hasattr(root, 'current_project') or not root.current_project:
            return

        refs = root.current_project.metadata.get('references', [])
        
        # 2. Check if list is empty
        if not refs:
            popover = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            box.set_margin_top(12); box.set_margin_bottom(12)
            box.set_margin_start(12); box.set_margin_end(12)
            
            lbl = Gtk.Label(label=_("Nenhuma referência cadastrada."))
            box.append(lbl)
            
            link_btn = Gtk.Button(label=_("Abrir Catálogo"))
            link_btn.add_css_class("suggested-action")
            # Calls the global action defined in MainWindow to open the dialog
            link_btn.connect("clicked", lambda b: (popover.popdown(), root.activate_action("win.references", None)))
            box.append(link_btn)
            
            popover.set_child(box)
            popover.set_parent(button)
            popover.popup()
            return

        # 3. Create Selection Popover
        self._create_citation_popover(button, refs)

    def _create_citation_popover(self, parent_button, references):
        """Create the popover to select author and page"""
        popover = Gtk.Popover()
        popover.set_position(Gtk.PositionType.BOTTOM)
        
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        main_box.set_margin_top(12)
        main_box.set_margin_bottom(12)
        main_box.set_margin_start(12)
        main_box.set_margin_end(12)
        main_box.set_size_request(250, -1)

        # Title
        title = Gtk.Label(label=_("Inserir Citação"))
        title.add_css_class("heading")
        main_box.append(title)

        # Author Combo
        combo = Gtk.ComboBoxText()
        # Sort references
        sorted_refs = sorted(references, key=lambda x: x.get('author', '').lower())
        
        for i, ref in enumerate(sorted_refs):
            display = f"{ref.get('author', '?')} ({ref.get('year', '?')})"
            combo.append(str(i), display)
        
        combo.set_active(0)
        main_box.append(combo)

        # Page Entry
        page_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        page_lbl = Gtk.Label(label=_("Pág:"))
        page_entry = Gtk.Entry()
        page_entry.set_placeholder_text("Ex: 42")
        page_entry.set_width_chars(6)
        
        page_box.append(page_lbl)
        page_box.append(page_entry)
        main_box.append(page_box)

        # Insert Button
        insert_btn = Gtk.Button(label=_("Inserir"))
        insert_btn.add_css_class("suggested-action")
        
        def on_insert_clicked(btn):
            active_id = combo.get_active_id()
            if active_id is None: 
                return
                
            idx = int(active_id)
            selected_ref = sorted_refs[idx]
            
            author = selected_ref.get('author', '').upper()
            year = selected_ref.get('year', '')
            page = page_entry.get_text().strip()
            
            # Format: (AUTHOR, Year, p. Page)
            if page:
                citation_text = f"({author}, {year}, p. {page})"
            else:
                citation_text = f"({author}, {year})"
            
            # Insert at cursor
            if self.text_view and self.text_buffer:
                self.text_buffer.insert_at_cursor(citation_text + " ")
                self.text_view.grab_focus()
            
            popover.popdown()

        insert_btn.connect("clicked", on_insert_clicked)
        main_box.append(insert_btn)

        popover.set_child(main_box)
        popover.set_parent(parent_button)
        popover.popup()

    def _on_footnotes_updated(self, dialog):
        """Handle footnotes update"""
        self._update_footnote_badge()
        self.emit('content-changed')
        
    def _update_footnote_badge(self):
        """Update the footnote count badge"""
        if not self.footnote_badge:
            return
        
        # Get footnote count
        footnote_count = len(self.paragraph.footnotes) if hasattr(self.paragraph, 'footnotes') and self.paragraph.footnotes else 0
        
        if footnote_count > 0:
            # Show badge with count
            self.footnote_badge.set_text(str(footnote_count))
            self.footnote_badge.set_opacity(1.0)  # Fade in
            
            # Update tooltip
            if footnote_count == 1:
                self.footnote_badge.set_tooltip_text(_("1 nota de rodapé"))
            else:
                self.footnote_badge.set_tooltip_text(_("{} notas de rodapé").format(footnote_count))
        else:
            # Hide badge but keep space reserved
            self.footnote_badge.set_text("")
            self.footnote_badge.set_opacity(0.0)  # Fade out
            self.footnote_badge.set_tooltip_text("")


class TextEditor(Gtk.Box):
    """Advanced text editor component"""

    __gtype_name__ = 'TacTextEditor'

    __gsignals__ = {
        'content-changed': (GObject.SIGNAL_RUN_FIRST, None, (str,)),
    }

    def __init__(self, initial_text: str = "", config=None, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, **kwargs)
        self.config = config
        
        self.spell_checker = None
        self.spell_helper = SpellCheckHelper(config) if config else None

        self.text_buffer = Gtk.TextBuffer()
        self.text_buffer.set_text(initial_text)
        self.text_buffer.connect('changed', self._on_text_changed)

        self.text_view = Gtk.TextView()
        self.text_view.set_buffer(self.text_buffer)
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD)
        self.text_view.set_accepts_tab(True)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(self.text_view)
        scrolled.set_vexpand(True)

        self.append(scrolled)
        
        GLib.idle_add(self._setup_spell_check_delayed)

    def _setup_spell_check_delayed(self):
        """Setup spell checking after widget is realized"""
        if not self.spell_helper or not self.text_view:
            return False
        
        if self.config and self.config.get_spell_check_enabled():
            try:
                self.spell_checker = self.spell_helper.setup_spell_check(self.text_view)
            except Exception as e:
                print(_("Erro ao configurar verificação ortográfica: {}").format(e))
        
        return False

    def _on_text_changed(self, buffer):
        """Handle text buffer changes"""
        # Using new serialization method
        formatted_text = self._get_content_for_storage()

        self.paragraph.update_content(formatted_text)
        self._update_word_count()
        self.emit('content-changed')
        
        
    def get_text(self) -> str:
        """Get current text content"""
        start_iter = self.text_buffer.get_start_iter()
        end_iter = self.text_buffer.get_end_iter()
        return self.text_buffer.get_text(start_iter, end_iter, False)

    def set_text(self, text: str):
        """Set text content"""
        self.text_buffer.set_text(text)

        
class FootnoteDialog(Adw.Window):
    """Dialog for managing footnotes"""

    __gtype_name__ = 'TacFootnoteDialog'

    __gsignals__ = {
        'footnotes-updated': (GObject.SIGNAL_RUN_FIRST, None, ()),
    }

    def __init__(self, parent, paragraph, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Gerenciar Notas de Rodapé"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(500, 400)
        
        self.paragraph = paragraph
        
        # Initialize footnotes list if it doesn't exist
        if not hasattr(self.paragraph, 'footnotes'):
            self.paragraph.footnotes = []
        
        self._create_ui()

    def _create_ui(self):
        """Create the footnote dialog UI"""
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        
        cancel_button = Gtk.Button()
        cancel_button.set_label(_("Cancelar"))
        cancel_button.connect('clicked', lambda x: self.destroy())
        header_bar.pack_start(cancel_button)

        save_button = Gtk.Button()
        save_button.set_label(_("Salvar"))
        save_button.add_css_class("suggested-action")
        save_button.connect('clicked', self._on_save_clicked)
        header_bar.pack_end(save_button)

        content_box.append(header_bar)

        # Main content
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_box.set_margin_start(20)
        main_box.set_margin_end(20)
        main_box.set_margin_top(20)
        main_box.set_margin_bottom(20)
        main_box.set_spacing(16)

        # Instructions
        instruction_label = Gtk.Label()
        instruction_label.set_text(_("Adicione notas de rodapé que aparecerão como referências numeradas:"))
        instruction_label.set_wrap(True)
        instruction_label.set_halign(Gtk.Align.START)
        main_box.append(instruction_label)

        # Footnotes list
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(200)

        self.footnotes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scrolled.set_child(self.footnotes_box)
        main_box.append(scrolled)

        # Add footnote button
        add_button = Gtk.Button()
        add_button.set_label(_("Adicionar Nota"))
        add_button.set_icon_name('tac-list-add-symbolic')
        add_button.add_css_class("suggested-action")
        add_button.connect('clicked', self._on_add_footnote)
        main_box.append(add_button)

        content_box.append(main_box)

        # Load existing footnotes
        self._load_footnotes()

    def _load_footnotes(self):
        """Load existing footnotes"""
        # Calculate global footnote offset based on previous paragraphs
        global_offset = self._calculate_global_footnote_offset()
        
        for i, footnote_text in enumerate(self.paragraph.footnotes):
            self._add_footnote_row(footnote_text, global_offset + i)

    def _calculate_global_footnote_offset(self) -> int:
        """Calculate how many footnotes exist before this paragraph"""
        if not hasattr(self, 'paragraph') or not hasattr(self.paragraph, 'id'):
            return 0
        
        # Find the project that contains this paragraph
        try:
            # Try to get project from parent window
            parent = self.get_transient_for()
            if hasattr(parent, 'current_project') and parent.current_project:
                project = parent.current_project
                total_footnotes = 0
                
                for p in project.paragraphs:
                    if p.id == self.paragraph.id:
                        break
                    if hasattr(p, 'footnotes') and p.footnotes:
                        total_footnotes += len(p.footnotes)
                
                return total_footnotes
        except Exception:
            pass
        
        return 0

    def _add_footnote_row(self, text="", index=None):
        """Add a footnote row"""
        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row_box.set_margin_bottom(4)

        # Number label
        num_label = Gtk.Label()
        
        # Count current children correctly
        if index is not None:
            num_label.set_text(f"{index + 1}.")
        else:
            # Calculate global offset + current children count
            global_offset = self._calculate_global_footnote_offset()
            child_count = 0
            child = self.footnotes_box.get_first_child()
            while child:
                child_count += 1
                child = child.get_next_sibling()
            num_label.set_text(f"{global_offset + child_count + 1}.")
        
        num_label.set_halign(Gtk.Align.START)
        num_label.set_size_request(30, -1)
        row_box.append(num_label)

        # Text entry
        entry = Gtk.Entry()
        entry.set_text(text)
        entry.set_hexpand(True)
        entry.set_placeholder_text(_("Digite o texto da nota..."))
        row_box.append(entry)

        # Remove button
        remove_button = Gtk.Button()
        remove_button.set_icon_name('tac-edit-delete-symbolic')
        remove_button.add_css_class("flat")
        remove_button.connect('clicked', lambda btn: self._remove_footnote_row(row_box))
        row_box.append(remove_button)

        self.footnotes_box.append(row_box)

    def _on_add_footnote(self, button):
        """Add a new footnote"""
        self._add_footnote_row()

    def _remove_footnote_row(self, row_box):
        """Remove a footnote row"""
        self.footnotes_box.remove(row_box)
        self._renumber_footnotes()

    def _renumber_footnotes(self):
        """Renumber footnote labels"""
        global_offset = self._calculate_global_footnote_offset()
        child = self.footnotes_box.get_first_child()
        index = 1
        while child:
            # Get the first child (number label)
            label = child.get_first_child()
            if isinstance(label, Gtk.Label):
                label.set_text(f"{global_offset + index}.")
            child = child.get_next_sibling()
            index += 1

    def _on_save_clicked(self, button):
        """Save footnotes"""
        footnotes = []
        
        child = self.footnotes_box.get_first_child()
        while child:
            # Get the entry (second child)
            entry_child = child.get_first_child().get_next_sibling()
            if isinstance(entry_child, Gtk.Entry):
                text = entry_child.get_text().strip()
                if text:  # Only add non-empty footnotes
                    footnotes.append(text)
            child = child.get_next_sibling()

        self.paragraph.footnotes = footnotes
        self.emit('footnotes-updated')
        self.destroy()


class FirstRunTour:
    """Interactive tour for first-time users with multiple steps"""

    def __init__(self, main_window, config):
        self.main_window = main_window
        self.config = config
        self.current_step = 0
        self.popover = None

        # Define tour steps with target widget and message
        self.steps = [
            {
                'target': 'sidebar_toggle_button',
                'title': _("Mostrar e Ocultar Projetos"),
                'message': _("Oculte ou mostre a barra lateral com seus projetos a qualquer momento. Ao lado, o botão de Modo foco (ou o atalho F11) coloca o editor em tela cheia."),
                'position': Gtk.PositionType.BOTTOM,
            },       
            {
                'target': 'new_project_button',
                'title': _("Criar Novo Projeto"),
                'message': _("Clicando aqui, você também pode criar um novo projeto."),
                'position': Gtk.PositionType.RIGHT,
            },
            {
                'target': 'sidebar',
                'title': _("Biblioteca de Projetos"),
                'message': _("Todos seus projetos estão aqui. Você pode pesquisar, renomear ou excluir a qualquer momento. Também pode ajustar a largura da barra, se quiser."),
                'position': Gtk.PositionType.RIGHT,
            },
            {
                'target': 'pomodoro_button',
                'title': _("Temporizador Pomodoro"),
                'message': _("Mantenha o foco com o Pomodoro integrado. Perfeito para sessões de escrita"),
                'position': Gtk.PositionType.BOTTOM,
            },
            {
                'target': 'tools_button',
                'title': _("Ferramentas"),
                'message': _("Metas e Estatísticas, Mapa Mental e Plano Guiado e a Sincronização com o Dropbox ficam reunidos aqui. Metas e Mapa Mental são funções Premium da Versão do Apoiador."),
                'position': Gtk.PositionType.BOTTOM,
            },
            {
                'target': 'references_button',
                'title': _("Catálogo de Referências"),
                'message': _("Adicione os autores que serão mencionados no projeto para fácil inserção durante uma citação."),
                'position': Gtk.PositionType.BOTTOM,
            },
            {
                'target': 'dictionary_button',
                'title': _("Dicionário de Sinônimos e Antônimos"),
                'message': _("Enriqueça seu texto e evite repetições excessivas. Pesquise por uma palavra (ex. portanto) e consulte sinônimos e antônimos na hora."),
                'position': Gtk.PositionType.BOTTOM,
            },
            {
                'target': 'ai_button',
                'title': _("Assistente de IA"),
                'message': _("Use IA para revisar seu texto. Configure em Preferências. Leia a wiki para ajuda."),
                'position': Gtk.PositionType.BOTTOM,
            },
            {
                'target': 'save_button',
                'title': _("Salve Seu Trabalho"),
                'message': _("Não se preocupe! O salvamento automático é padrão, mas você pode salvar manualmente aqui."),
                'position': Gtk.PositionType.BOTTOM,
            },
        ]

        # Add CSS for overlay
        self._setup_css()

    def _setup_css(self):
        """Setup CSS for tour overlay"""
        css_provider = Gtk.CssProvider()
        css_provider.load_from_data("""
            /* Dark overlay that covers everything - 50% opacity to see interface */
            .dark-overlay {
                background-color: rgba(0, 0, 0, 0.5);
            }

            /* Popover stays visible and bright */
            popover {
                opacity: 1.0;
            }
        """, -1)

        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display,
            css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def start(self):
        """Start the tour by showing first step"""
        # Simply show the dark overlay (already created in main_window)
        if hasattr(self.main_window, 'tour_dark_overlay'):
            self.main_window.tour_dark_overlay.set_visible(True)

        # Show first step
        GLib.timeout_add(100, lambda: self.show_step(0))

    def show_step(self, step_index):
        """Show a specific step of the tour"""
        if step_index < 0 or step_index >= len(self.steps):
            self.end_tour()
            return

        self.current_step = step_index
        step = self.steps[step_index]

        # Close previous popover if exists
        if self.popover:
            self.popover.popdown()
            self.popover.unparent()
            self.popover = None

        # Get target widget
        target_widget = self._get_target_widget(step['target'])

        if not target_widget:
            # Skip to next step if target not found
            self.show_step(step_index + 1)
            return

        # Create new popover
        self.popover = Gtk.Popover()
        self.popover.set_position(step['position'])
        self.popover.set_autohide(False)  # Don't close when clicking outside
        self.popover.set_has_arrow(True)
        self.popover.add_css_class('tour-popover')

        # Create content
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content_box.set_margin_top(20)
        content_box.set_margin_bottom(20)
        content_box.set_margin_start(20)
        content_box.set_margin_end(20)

        # Title
        title_label = Gtk.Label()
        title_label.set_markup(f"<span size='large' weight='bold'>{step['title']}</span>")
        title_label.set_wrap(True)
        title_label.set_max_width_chars(35)
        title_label.set_justify(Gtk.Justification.CENTER)
        content_box.append(title_label)

        # Message
        message_label = Gtk.Label()
        message_label.set_text(step['message'])
        message_label.set_wrap(True)
        message_label.set_max_width_chars(35)
        message_label.set_justify(Gtk.Justification.CENTER)
        content_box.append(message_label)

        # Progress indicator
        progress_label = Gtk.Label()
        progress_label.set_markup(
            f"<span size='small' alpha='60%'>{step_index + 1} / {len(self.steps)}</span>"
        )
        progress_label.set_halign(Gtk.Align.CENTER)
        content_box.append(progress_label)

        # Buttons box
        buttons_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons_box.set_halign(Gtk.Align.CENTER)

        # Skip button (only on first step)
        if step_index == 0:
            skip_button = Gtk.Button.new_with_label(_("Pular Tour"))
            skip_button.connect('clicked', lambda b: self.end_tour())
            buttons_box.append(skip_button)

        # Previous button (if not first step)
        if step_index > 0:
            prev_button = Gtk.Button.new_with_label(_("Anterior"))
            prev_button.connect('clicked', lambda b: self.show_step(step_index - 1))
            buttons_box.append(prev_button)

        # Next/Finish button
        if step_index < len(self.steps) - 1:
            next_button = Gtk.Button.new_with_label(_("Próximo"))
            next_button.add_css_class("suggested-action")
            next_button.connect('clicked', lambda b: self.show_step(step_index + 1))
        else:
            next_button = Gtk.Button.new_with_label(_("Concluir"))
            next_button.add_css_class("suggested-action")
            next_button.connect('clicked', lambda b: self.end_tour())

        buttons_box.append(next_button)
        content_box.append(buttons_box)

        self.popover.set_child(content_box)

        # If target widget is disabled, use window as parent
        if target_widget.get_sensitive():
            # Widget is enabled - use it as parent (normal behavior)
            self.popover.set_parent(target_widget)
        else:
            # Widget is DISABLED - use main window as parent
            self.popover.set_parent(self.main_window)
            self.popover.set_pointing_to(self._get_widget_rect(target_widget))

        self.popover.popup()

    def _get_widget_rect(self, widget):
        """Get the rectangle position of a widget relative to window"""
        # Get widget size
        width = widget.get_width()
        height = widget.get_height()

        # Get widget position relative to window
        result = widget.compute_point(self.main_window, Graphene.Point().init(0, 0))

        if result and result[0]:  # Check if successful
            point = result[1]
            rect = Gdk.Rectangle()
            rect.x = int(point.x)
            rect.y = int(point.y)
            rect.width = width
            rect.height = height
            return rect

        # Fallback - use approximate position
        rect = Gdk.Rectangle()
        rect.x = 100
        rect.y = 100
        rect.width = width if width > 0 else 100
        rect.height = height if height > 0 else 40
        return rect

    def _get_target_widget(self, target_name):
        """Get widget by name from main window"""
        if hasattr(self.main_window, target_name):
            return getattr(self.main_window, target_name)
        return None

    def end_tour(self):
        """End the tour and restore normal UI"""
        # Close popover
        if self.popover:
            self.popover.popdown()
            self.popover.unparent()
            self.popover = None

        # Hide dark overlay
        if hasattr(self.main_window, 'tour_dark_overlay'):
            self.main_window.tour_dark_overlay.set_visible(False)

        # Save config to not show tour again
        self.config.set('show_first_run_tutorial', False)
        self.config.save()

class ReorderableParagraphRow(Gtk.Box):
    """
    Wrapper around ParagraphEditor that implements Planify-style 
    fluid drag and drop with expanding landing pads.
    """
    __gtype_name__ = 'TacReorderableParagraphRow'
    
    # Forwards the reordering signal coming from the drop target
    __gsignals__ = {
        'paragraph-reorder': (GObject.SIGNAL_RUN_FIRST, None, (str, str, str)),
    }

    def __init__(self, editor_widget, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, **kwargs)
        self.editor = editor_widget
        
        self.paragraph = editor_widget.paragraph 
        
        # 1. Pad Superior
        self.top_drop_area = Gtk.Box(height_request=50) 
        self.top_drop_area.add_css_class("drop-landing-pad") 
        
        self.top_revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.top_revealer.set_child(self.top_drop_area)
        self.top_revealer.set_transition_duration(200) 
        self.append(self.top_revealer)

        # 2. O Conteúdo (Editor)
        self.append(self.editor)

        # 3. Pad Inferior
        self.bottom_drop_area = Gtk.Box(height_request=50)
        self.bottom_drop_area.add_css_class("drop-landing-pad")
        
        self.bottom_revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.bottom_revealer.set_child(self.bottom_drop_area)
        self.bottom_revealer.set_transition_duration(200)
        self.append(self.bottom_revealer)

        # --- Controllers ---
        self._setup_drop_targets()
        self._setup_motion_controller()
        self._setup_css()

    def _setup_css(self):
        # Style
        css_provider = Gtk.CssProvider()
        css = """
        .drop-landing-pad {
            background-color: alpha(@accent_color, 0.1);
            border: 2px dashed @accent_color;
            border-radius: 6px;
            margin: 4px 12px;
        }
        """
        try:
            css_provider.load_from_data(css, -1)
            display = Gdk.Display.get_default()
            Gtk.StyleContext.add_provider_for_display(display, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        except:
            pass

    def _setup_drop_targets(self):
        """Configura os DropTargets nos Pads (e não no widget principal)"""
        
        # Target Superior
        target_top = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target_top.connect('drop', self._on_drop_top)
        self.top_drop_area.add_controller(target_top)

        # Target Inferior
        target_bottom = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target_bottom.connect('drop', self._on_drop_bottom)
        self.bottom_drop_area.add_controller(target_bottom)

    def _setup_motion_controller(self):
        """Detecta onde o mouse está para abrir o revealer correto"""
        motion_ctrl = Gtk.DropControllerMotion()
        motion_ctrl.connect('motion', self._on_hover_motion)
        motion_ctrl.connect('leave', self._on_hover_leave)
        self.add_controller(motion_ctrl)

    def _on_hover_motion(self, controller, x, y):
        global _CURRENT_DRAG_ID
        
        if _CURRENT_DRAG_ID == self.paragraph.id:
            return

        height = self.get_height()
        is_top_half = y < (height / 2)

        # Planify logic:
        if self.top_revealer.get_reveal_child() != is_top_half:
            self.top_revealer.set_reveal_child(is_top_half)
            
        if self.bottom_revealer.get_reveal_child() != (not is_top_half):
            self.bottom_revealer.set_reveal_child(not is_top_half)

    def _on_hover_leave(self, controller):
        """Fecha tudo ao sair"""
        self.top_revealer.set_reveal_child(False)
        self.bottom_revealer.set_reveal_child(False)

    def _on_drop_top(self, target, value, x, y):
        return self._handle_drop("before")

    def _on_drop_bottom(self, target, value, x, y):
        return self._handle_drop("after")

    def _handle_drop(self, position):
        global _CURRENT_DRAG_ID
        
        # Clean visual
        self._on_hover_leave(None)

        dragged_id = _CURRENT_DRAG_ID
        target_id = self.paragraph.id

        if not dragged_id or dragged_id == target_id:
            return False
            
        # Sends the signal to the MainWindow to handle data and UI logic
        self.emit('paragraph-reorder', dragged_id, target_id, position)
        return True
