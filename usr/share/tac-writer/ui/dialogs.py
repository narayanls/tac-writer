"""
TAC UI Dialogs
Dialog windows for the TAC application using GTK4 and libadwaita
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GObject, Gio, Gdk, Pango, GLib

import os
import json
import sqlite3
import threading
import time
import subprocess
import random
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any
import uuid
import unicodedata
from importlib.util import find_spec

# matplotlib (~250 ms para importar) só é carregado quando um gráfico, mapa
# ou mapa mental é gerado — ver _get_pyplot(). find_spec só verifica se o
# pacote existe, sem executá-lo.
MATPLOTLIB_AVAILABLE = find_spec('matplotlib') is not None
_pyplot = None


def _get_pyplot():
    """
    Importa e devolve matplotlib.pyplot já no backend 'Agg'.

    O backend precisa ser escolhido antes do primeiro import do pyplot;
    por isso todo código que desenha deve obter o pyplot por aqui.
    """
    global _pyplot
    if _pyplot is None:
        import matplotlib
        matplotlib.use('Agg')  # Modo 'Agg' gera a imagem em background sem abrir janela
        import matplotlib.pyplot as plt
        _pyplot = plt
    return _pyplot

from core.models import Project, DEFAULT_TEMPLATES
from core.services import ProjectManager, ExportService
from core import ai_models
from core.config import Config
from utils.helpers import ValidationHelper, FileHelper
from utils.i18n import _

import webbrowser


# Dropbox SDK (~130 ms para importar): só verificamos se existe; o import
# real acontece em CloudSyncDialog, quando o usuário vincula a conta.
DROPBOX_AVAILABLE = find_spec('dropbox') is not None

DROPBOX_APP_KEY = Config.DROPBOX_APP_KEY


def _apply_destructive_action_contrast_fix():
    """
    Corrige o baixo contraste da classe padrão '.destructive-action' do
    GTK/libadwaita sobre o fundo escuro customizado do Tac Writer.

    Por padrão, essa classe usa a cor de destaque "destructive" do tema do
    sistema, que em muitos temas escuros é renderizada como um vermelho
    dessaturado/translúcido — texto vermelho sobre fundo vermelho escuro,
    difícil de ler. Isso afeta tanto botões de ação (cancelar, parar,
    excluir, logout) quanto os chips de antônimos do dicionário.

    Aqui fixamos cores sólidas e com contraste garantido, independente do
    tema/esquema de cores do sistema operacional.
    """
    css = """
    button.destructive-action,
    button.destructive-action:hover,
    button.destructive-action:active,
    button.pill.destructive-action,
    button.pill.destructive-action:hover,
    button.pill.destructive-action:active {
        background-color: #c01c28;
        color: #ffffff;
    }

    button.destructive-action:disabled,
    button.pill.destructive-action:disabled {
        background-color: alpha(#c01c28, 0.35);
        color: alpha(#ffffff, 0.55);
    }

    button.destructive-action:checked,
    button.pill.destructive-action:checked {
        background-color: #a51d2d;
        color: #ffffff;
    }

    /* Botão de excluir compacto e redondo dentro de linhas de lista
       (ex.: remover referência). Sem isso o botão ocupa a altura toda
       da linha e vira um bloco vermelho. */
    button.tac-row-delete {
        min-width: 30px;
        min-height: 30px;
        padding: 0;
        border-radius: 9999px;
    }
    button.tac-row-delete image {
        -gtk-icon-size: 14px;
    }
    button.destructive-action.tac-row-delete:hover {
        background-color: #a51d2d;
    }

    /* Ação destrutiva secundária: pílula pequena e centralizada
       (ex.: desconectar conta do Dropbox) */
    button.tac-compact-destructive {
        min-height: 0;
        padding: 6px 20px;
        border-radius: 9999px;
        font-weight: bold;
    }
    button.destructive-action.tac-compact-destructive:hover {
        background-color: #a51d2d;
    }
    """
    try:
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
    except Exception as e:
        print(_("Erro ao aplicar correção de contraste dos botões destrutivos: {}").format(e))


# Aplica a correção assim que o módulo é carregado, antes de qualquer
# diálogo (incluindo o Dicionário de Sinônimos e Antônimos) ser criado.
_apply_destructive_action_contrast_fix()

def get_system_fonts():
    """Get list of system fonts using multiple fallback methods"""
    font_names = []
    
    try:
        # Method 1: Try Pangocairo
        gi.require_version('PangoCairo', '1.0')
        from gi.repository import PangoCairo
        font_map = PangoCairo.font_map_get_default()
        families = font_map.list_families()
        for family in families:
            font_names.append(family.get_name())
    except (ImportError, ValueError) as e:
        try:
            # Method 2: Try Pango context
            context = Pango.Context()
            font_map = context.get_font_map()
            families = font_map.list_families()
            for family in families:
                font_names.append(family.get_name())
        except Exception as e2:
            try:
                # Method 3: Use fontconfig command
                result = subprocess.run(['fc-list', ':', 'family'], 
                                      capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    font_names = set()
                    for line in result.stdout.strip().split('\n'):
                        if line:
                            family = line.split(',')[0].strip()
                            font_names.add(family)
                    font_names = sorted(list(font_names))
            except (subprocess.SubprocessError, subprocess.TimeoutExpired, FileNotFoundError) as e3:
                # Fallback fonts
                font_names = ["Liberation Serif", "DejaVu Sans", "Ubuntu", "Cantarell"]
    
    if not font_names:
        font_names = ["Liberation Serif"]
    
    return sorted(font_names)


class NewProjectDialog(Adw.Window):
    """Dialog for creating new projects"""

    __gtype_name__ = 'TacNewProjectDialog'

    __gsignals__ = {
        'project-created': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
    }

    def __init__(self, parent, project_type="standard", **kwargs):
        super().__init__(**kwargs)
        self.project_type = project_type
        
        # Adjust title based on type
        if self.project_type == 'latex':
            self.set_title(_("Novo Projeto LaTeX"))
        elif self.project_type == 'it_essay':
            # Handle IT Essay title
            self.set_title(_("Novo Projeto T.I."))
        else:
            self.set_title(_("Novo Projeto"))
            
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(600, 700)
        self.set_resizable(True)

        # Get project manager from parent
        self.project_manager = parent.project_manager

        # Create UI
        self._create_ui()

    def _create_ui(self):
        """Create the dialog UI"""
        # Main content
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        header_bar.set_show_end_title_buttons(False)

        # Cancel button
        cancel_button = Gtk.Button()
        cancel_button.set_label(_("Cancelar"))
        cancel_button.connect('clicked', lambda x: self.destroy())
        header_bar.pack_start(cancel_button)

        # Create button
        self.create_button = Gtk.Button()
        self.create_button.set_label(_("Criar"))
        self.create_button.add_css_class("suggested-action")
        self.create_button.set_sensitive(False)
        self.create_button.connect('clicked', self._on_create_clicked)
        header_bar.pack_end(self.create_button)

        content_box.append(header_bar)

        # Scrolled window for content
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(600)
        content_box.append(scrolled)

        # Main content
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_box.set_margin_start(24)
        main_box.set_margin_end(24)
        main_box.set_margin_top(24)
        main_box.set_margin_bottom(24)
        main_box.set_spacing(32)
        scrolled.set_child(main_box)

        # Project details section
        self._create_details_section(main_box)

        # Template selection section
        self._create_template_section(main_box)

    def _create_details_section(self, parent):
        """Create project details section"""
        details_group = Adw.PreferencesGroup()
        details_group.set_title(_("Detalhes do Projeto"))

        # Project name row
        name_row = Adw.ActionRow()
        name_row.set_title(_("Nome do Projeto"))
        self.name_entry = Gtk.Entry()
        self.name_entry.set_placeholder_text(_("Digite o nome do projeto..."))
        self.name_entry.set_text(_("Meu Novo Projeto"))
        self.name_entry.set_size_request(200, -1)
        self.name_entry.connect('changed', self._on_name_changed)
        self.name_entry.connect('activate', self._on_name_activate)

        # Initial validation check
        self._on_name_changed(self.name_entry)

        # Focus and select all text for easy replacement
        self.name_entry.grab_focus()
        self.name_entry.select_region(0, -1)

        name_row.add_suffix(self.name_entry)
        details_group.add(name_row)

        # Author row
        author_row = Adw.ActionRow()
        author_row.set_title(_("Autor"))
        self.author_entry = Gtk.Entry()
        self.author_entry.set_placeholder_text(_("Seu nome..."))
        self.author_entry.set_size_request(200, -1)
        author_row.add_suffix(self.author_entry)
        details_group.add(author_row)

        parent.append(details_group)

        # Description section
        desc_group = Adw.PreferencesGroup()
        desc_group.set_title(_("Descrição"))

        # Description text view in a frame
        desc_frame = Gtk.Frame()
        desc_frame.set_margin_start(12)
        desc_frame.set_margin_end(12)
        desc_frame.set_margin_top(8)
        desc_frame.set_margin_bottom(12)

        desc_scrolled = Gtk.ScrolledWindow()
        desc_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        desc_scrolled.set_size_request(-1, 120)

        self.description_view = Gtk.TextView()
        self.description_view.set_wrap_mode(Gtk.WrapMode.WORD)
        self.description_view.set_margin_start(8)
        self.description_view.set_margin_end(8)
        self.description_view.set_margin_top(8)
        self.description_view.set_margin_bottom(8)

        desc_scrolled.set_child(self.description_view)
        desc_frame.set_child(desc_scrolled)

        desc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        desc_box.append(desc_group)
        desc_box.append(desc_frame)

        parent.append(desc_box)

    def _create_template_section(self, parent):
        """Create template selection section"""
        template_group = Adw.PreferencesGroup()
        template_group.set_title(_("Modelo"))
        template_group.set_description(_("Escolha um modelo para começar"))

        # Template selection
        self.template_combo = Gtk.ComboBoxText()
        for template in DEFAULT_TEMPLATES:
            self.template_combo.append(template.name, template.name)
        self.template_combo.set_active(0)

        template_row = Adw.ActionRow()
        template_row.set_title(_("Modelo de Documento"))
        template_row.add_suffix(self.template_combo)
        template_group.add(template_row)

        # Template description
        self.template_desc_label = Gtk.Label()
        self.template_desc_label.set_wrap(True)
        self.template_desc_label.set_halign(Gtk.Align.START)
        self.template_desc_label.add_css_class("caption")
        self.template_desc_label.set_margin_start(12)
        self.template_desc_label.set_margin_end(12)
        self.template_desc_label.set_margin_bottom(12)

        # Update description
        self.template_combo.connect('changed', self._on_template_changed)
        self._on_template_changed(self.template_combo)

        template_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        template_box.append(template_group)
        template_box.append(self.template_desc_label)

        parent.append(template_box)

    def _on_name_activate(self, entry):
        """Handle Enter key in name field"""
        if self.create_button.get_sensitive():
            self._on_create_clicked(self.create_button)

    def _on_name_changed(self, entry):
        """Handle project name changes"""
        name = entry.get_text().strip()
        is_valid, error_msg = ValidationHelper.is_valid_project_name(name)
        
        self.create_button.set_sensitive(is_valid)
        
        if not is_valid and name:
            entry.add_css_class("error")
            entry.set_tooltip_text(error_msg)
        else:
            entry.remove_css_class("error")
            entry.set_tooltip_text("")

    def _on_template_changed(self, combo):
        """Handle template selection changes"""
        template_name = combo.get_active_id()
        for template in DEFAULT_TEMPLATES:
            if template.name == template_name:
                self.template_desc_label.set_text(template.description)
                break

    def _on_create_clicked(self, button):
        """Handle create button click"""
        # Get form data
        name = self.name_entry.get_text().strip()
        author = self.author_entry.get_text().strip()
        template_name = self.template_combo.get_active_id()

        # Get description
        desc_buffer = self.description_view.get_buffer()
        start_iter = desc_buffer.get_start_iter()
        end_iter = desc_buffer.get_end_iter()
        description = desc_buffer.get_text(start_iter, end_iter, False).strip()

        try:
            # Validate inputs
            if not name:
                raise ValueError(_("Nome do projeto não pode ser vazio"))
            
            if len(name) > 100:
                raise ValueError(_("Nome do projeto muito longo (máx 100 caracteres)"))
            
            # Create project
            project = self.project_manager.create_project(name, template_name)
            
            # Update metadata
            project.update_metadata({
                'author': author,
                'description': description,
                'type': self.project_type
            })
            
            # Save project
            if not self.project_manager.save_project(project):
                raise RuntimeError(_("Failed to save project to database"))
            
            # Emit signal and close
            self.emit('project-created', project)
            self.destroy()
            
        except ValueError as validation_error:
            # Validation error - user input problem
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Entrada Inválida"),
                str(validation_error)
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()
        
        except RuntimeError as runtime_error:
            # Runtime error - operation failed
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Erro ao Criar Projeto"),
                str(runtime_error)
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()
        
        except Exception as e:
            # Unexpected error - show technical details
            import traceback
            error_msg = f"{type(e).__name__}: {str(e)}\n\n{traceback.format_exc()}"
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Erro Inesperado"),
                _("Ocorreu um erro inesperado. Por favor reporte este problema:") + "\n\n" + error_msg
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()


class ExportDialog(Adw.Window):
    """Dialog for exporting projects"""

    __gtype_name__ = 'TacExportDialog'

    def __init__(self, parent, project: Project, export_service: ExportService, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Exportar Projeto"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(550, 550)
        self.set_resizable(True)

        self.project = project
        self.export_service = export_service

        self._create_ui()

    def _create_ui(self):
        """Create the dialog UI"""
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()

        cancel_button = Gtk.Button()
        cancel_button.set_label(_("Cancelar"))
        cancel_button.connect('clicked', lambda x: self.destroy())
        header_bar.pack_start(cancel_button)

        export_button = Gtk.Button()
        export_button.set_label(_("Exportar"))
        export_button.add_css_class("suggested-action")
        export_button.connect('clicked', self._on_export_clicked)
        header_bar.pack_end(export_button)

        content_box.append(header_bar)

        # Preferences page
        prefs_page = Adw.PreferencesPage()
        content_box.append(prefs_page)

        # Project info
        info_group = Adw.PreferencesGroup()
        info_group.set_title(_("Informações do Projeto"))
        prefs_page.add(info_group)

        name_row = Adw.ActionRow()
        name_row.set_title(_("Nome do Projeto"))
        name_row.set_subtitle(self.project.name)
        info_group.add(name_row)

        stats = self.project.get_statistics()
        stats_row = Adw.ActionRow()
        stats_row.set_title(_("Estatísticas"))
        stats_row.set_subtitle(_("{} palavras, {} parágrafos").format(stats['total_words'], stats['total_paragraphs']))
        info_group.add(stats_row)

        # Export options
        export_group = Adw.PreferencesGroup()
        export_group.set_title(_("Opções de Exportação"))
        prefs_page.add(export_group)

        # Format selection
        self.format_row = Adw.ComboRow()
        self.format_row.set_title(_("Formato"))
        format_model = Gtk.StringList()

        formats = []

        # Verify project type
        project_type = self.project.metadata.get('type')

        if project_type == 'latex':
            # if LaTex only tex format
            if self.export_service.pylatex_available:
                formats.append(("LaTeX Source (.tex)", "tex"))
            formats.append(("Texto Puro (.txt)", "txt"))

        elif project_type == 'it_essay':
            # IT Essay specific formats
            formats.append(("Markdown (.md)", "md")) # New option
            
            if self.export_service.odt_available:
                formats.append(("OpenDocument (.odt)", "odt"))
                
            if self.export_service.pylatex_available:
                formats.append(("LaTeX Source (.tex)", "tex"))
                

        else:
            # Default type (Standard)
            if self.export_service.odt_available:
                formats.append(("OpenDocument (.odt)", "odt"))
                
            if self.export_service.pdf_available:
                formats.append(("PDF (.pdf)", "pdf"))

            formats.append(("Texto Puro (.txt)", "txt"))

        self.format_data = []
        for display_name, format_code in formats:
            format_model.append(display_name)
            self.format_data.append(format_code)

        self.format_row.set_model(format_model)
        self.format_row.set_selected(0)
        export_group.add(self.format_row)

        # Include metadata
        self.metadata_row = Adw.SwitchRow()
        self.metadata_row.set_title(_("Incluir Metadados"))
        self.metadata_row.set_subtitle(_("Incluir autor, data de criação e outras informações"))
        self.metadata_row.set_active(True)
        export_group.add(self.metadata_row)

        # File location
        location_group = Adw.PreferencesGroup()
        location_group.set_title(_("Local de Saída"))
        prefs_page.add(location_group)

        self.location_row = Adw.ActionRow()
        self.location_row.set_title(_("Local de Salvamento"))
        self.location_row.set_subtitle(_("Clique para escolher o local"))

        choose_button = Gtk.Button()
        choose_button.set_label(_("Escolher..."))
        choose_button.set_valign(Gtk.Align.CENTER)
        choose_button.connect('clicked', self._on_choose_location)
        self.location_row.add_suffix(choose_button)

        location_group.add(self.location_row)

        # Initialize with default location - TAC Projects subfolder
        documents_dir = self._get_documents_directory()
        default_location = documents_dir / "TAC Projects"
        try:
            default_location.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(_("Aviso: Não foi possível criar diretório padrão de exportação: {}").format(e))
            default_location = documents_dir
        
        self.selected_location = default_location
        self.location_row.set_subtitle(str(default_location))

    def _get_documents_directory(self) -> Path:
        """Get user's Documents directory in a language-aware way"""
        home = Path.home()
        
        # Try XDG user dirs first (Linux)
        try:
            result = subprocess.run(['xdg-user-dir', 'DOCUMENTS'], 
                                capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                documents_path = Path(result.stdout.strip())
                if documents_path.exists():
                    return documents_path
        except (subprocess.SubprocessError, subprocess.TimeoutExpired, FileNotFoundError):
            pass
        
        # Try common localized directory names
        possible_names = [
            'Documents',    # English, French
            'Documentos',   # Portuguese, Spanish
            'Dokumente',    # German
            'Documenti',    # Italian
            'Документы',    # Russian
            'Документи',    # Bulgarian, Ukrainian
            'Dokumenty',    # Czech, Polish, Slovak
            'Dokumenter',   # Danish, Norwegian
            'Έγγραφα',      # Greek
            'Dokumendid',   # Estonian
            'Asiakirjat',   # Finnish
            'מסמכים',       # Hebrew
            'Dokumenti',    # Croatian
            'Dokumentumok', # Hungarian
            'Skjöl',        # Icelandic
            'ドキュメント',     # Japanese
            '문서',          # Korean
            'Documenten',   # Dutch
            'Documente',    # Romanian
            'Dokument',     # Swedish
            'Belgeler',     # Turkish
            '文档',          # Chinese
        ]
        
        for name in possible_names:
            candidate = home / name
            if candidate.exists() and candidate.is_dir():
                return candidate
        
        # Fallback: create Documents if none exist
        documents_dir = home / 'Documentos'  # Default to Portuguese
        try:
            documents_dir.mkdir(exist_ok=True)
        except OSError:
            pass
        return documents_dir

    def _on_choose_location(self, button):
        """Handle location selection"""
        file_chooser = Gtk.FileChooserNative.new(
            _("Escolher Local de Exportação"),
            self,
            Gtk.FileChooserAction.SELECT_FOLDER,
            _("Selecionar"),
            _("Cancelar")
        )

        file_chooser.set_current_folder(Gio.File.new_for_path(str(self.selected_location)))
        file_chooser.connect('response', self._on_location_selected)
        file_chooser.show()

    def _on_location_selected(self, dialog, response):
        """Handle location selection response"""
        if response == Gtk.ResponseType.ACCEPT:
            folder = dialog.get_file()
            if folder:
                self.selected_location = folder.get_path()
                self.location_row.set_subtitle(str(self.selected_location))

    def _on_export_clicked(self, button):
        """Handle export button click"""
        button.set_sensitive(False)
        button.set_label(_("Exportando..."))
        
        # Get selected format
        selected_index = self.format_row.get_selected()
        format_code = self.format_data[selected_index]

        # Generate filename
        safe_name = FileHelper.get_safe_filename(self.project.name)
        filename = FileHelper.ensure_extension(safe_name, format_code)

        output_path = Path(self.selected_location) / filename

        # Ensure unique filename
        output_path = FileHelper.find_available_filename(output_path)

        # Store reference to button for cleanup
        self.export_button = button

        # Execute export in separate thread
        def export_thread():
            try:
                success = self.export_service.export_project(
                    self.project,
                    str(output_path),
                    format_code
                )
                
                # Use idle_add_once to prevent multiple callbacks
                GLib.idle_add(self._export_finished, success, str(output_path), None)
                
            except Exception as e:
                GLib.idle_add(self._export_finished, False, str(output_path), str(e))
        
        thread = threading.Thread(target=export_thread, daemon=True)
        thread.start()
    
    def _export_finished(self, success, output_path, error_message):
        """Callback executed in main thread when export finishes"""
        header = self.get_titlebar()
        if header:
            child = header.get_last_child()
            while child:
                if isinstance(child, Gtk.Button):
                    child.set_sensitive(True)
                    child.set_label(_("Exportar"))
                    break
                child = child.get_prev_sibling()
        
        if success:
            success_dialog = Adw.MessageDialog.new(
                self,
                _("Exportação Concluída"),
                _("Project exported to:\n{}").format(output_path)
            )
            success_dialog.add_response("ok", _("OK"))
            
            def on_success_response(dialog, response):
                dialog.destroy()
                self.destroy()
            
            success_dialog.connect('response', on_success_response)
            success_dialog.present()
            
        else:
            error_msg = error_message if error_message else _("Ocorreu um erro ao exportar o projeto.")
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Falha na Exportação"),
                error_msg
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()
        
        return False

class TacColorChooserWindow(Adw.Window):
    """Janela customizada para seleção de cores que permite redimensionamento livre"""
    __gtype_name__ = 'TacColorChooserWindow'

    def __init__(self, parent_window, initial_rgba, on_color_selected, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Selecionar Cor"))
        self.set_transient_for(parent_window)
        self.set_modal(True)
        
        # Garante que a janela nasça grande e redimensionável
        self.set_default_size(650, 500)
        self.set_resizable(True)
        
        self.on_color_selected = on_color_selected
        self._create_ui(initial_rgba)
        
    def _create_ui(self, initial_rgba):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(box)
        
        # Header Bar no estilo Adwaita
        header = Adw.HeaderBar()
        
        cancel_btn = Gtk.Button(label=_("Cancelar"))
        cancel_btn.connect("clicked", lambda b: self.destroy())
        header.pack_start(cancel_btn)
        
        select_btn = Gtk.Button(label=_("Selecionar"))
        select_btn.add_css_class("suggested-action")
        select_btn.connect("clicked", self._on_select_clicked)
        header.pack_end(select_btn)
        
        box.append(header)
        
        # O segredo: usar apenas o Widget (o miolo) do seletor de cor
        self.color_chooser = Gtk.ColorChooserWidget()
        self.color_chooser.set_use_alpha(False)
        self.color_chooser.set_rgba(initial_rgba)
        
        # Força o widget a expandir conforme a janela é redimensionada
        self.color_chooser.set_vexpand(True)
        self.color_chooser.set_hexpand(True)
        self.color_chooser.set_margin_top(16)
        self.color_chooser.set_margin_bottom(16)
        self.color_chooser.set_margin_start(16)
        self.color_chooser.set_margin_end(16)
        
        box.append(self.color_chooser)
        
    def _on_select_clicked(self, btn):
        # Envia a cor escolhida de volta para o botão antes de fechar
        self.on_color_selected(self.color_chooser.get_rgba())
        self.destroy()

class TacColorPickerButton(Gtk.Button):
    """Botão customizado que abre um seletor de cores redimensionável"""
    __gtype_name__ = 'TacColorPickerButton'
    
    # Propriedade GObject para manter compatibilidade com o sinal 'notify::rgba'
    rgba = GObject.Property(type=Gdk.RGBA)

    def __init__(self, parent_window=None, **kwargs):
        super().__init__(**kwargs)
        self.parent_window = parent_window
        self.add_css_class("flat")

        self.color_area = Gtk.Box()
        self.color_area.set_size_request(32, 16)
        self._css_provider = Gtk.CssProvider()
        self.color_area.get_style_context().add_provider(
            self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        frame = Gtk.Frame()
        frame.set_child(self.color_area)
        self.set_child(frame)

        default_rgba = Gdk.RGBA()
        default_rgba.parse("#ffffff")
        self.set_property("rgba", default_rgba)

        self.connect("clicked", self._on_clicked)
        self.connect("notify::rgba", self._on_rgba_changed)

    def set_rgba(self, rgba):
        self.set_property("rgba", rgba)

    def get_rgba(self):
        return self.get_property("rgba")

    def _on_rgba_changed(self, obj, pspec):
        rgba = self.get_rgba()
        if rgba:
            r, g, b = int(rgba.red*255), int(rgba.green*255), int(rgba.blue*255)
            self._css_provider.load_from_string(f"box {{ background-color: rgb({r},{g},{b}); }}")

    
    def _on_clicked(self, btn):
        # Função de callback para quando o usuário clicar em "Selecionar"
        def on_selected(rgba):
            self.set_rgba(rgba)
            
        dialog = TacColorChooserWindow(
            parent_window=self.parent_window, 
            initial_rgba=self.get_rgba(),
            on_color_selected=on_selected
        )
        dialog.present()

class PreferencesDialog(Adw.PreferencesWindow):
    """Preferences dialog"""

    __gtype_name__ = 'TacPreferencesDialog'
    __gsignals__ = {
        'font-size-changed': (GObject.SIGNAL_RUN_FIRST, None, (int,)),
    }

    def __init__(self, parent, config: Config, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Preferências"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(700, 600)
        self.set_resizable(True)

        self.config = config

        # AI model/key typed per provider in this window, kept until saved
        self._ai_drafts = {}
        self._ai_shown_provider = None
        self._ai_model = ""  # model chosen on screen; empty = automatic
        self._ai_fetching = set()  # providers whose list is being downloaded

        self._create_ui()
        self._load_preferences()

    def _create_ui(self):
        """Create the preferences UI"""
        # General page
        general_page = Adw.PreferencesPage()
        general_page.set_title(_("Geral"))
        general_page.set_icon_name('tac-preferences-system-symbolic')
        self.add(general_page)

        # Appearance group
        appearance_group = Adw.PreferencesGroup()
        appearance_group.set_title(_("Aparência"))
        general_page.add(appearance_group)

        # Dark theme
        self.dark_theme_row = Adw.SwitchRow()
        self.dark_theme_row.set_title(_("Tema Escuro"))
        self.dark_theme_row.set_subtitle(_("Usar tema escuro na aplicação"))
        self.dark_theme_row.connect('notify::active', self._on_dark_theme_changed)
        appearance_group.add(self.dark_theme_row)

        # Color schemes
        self.color_scheme_row = Adw.SwitchRow()
        self.color_scheme_row.set_title(_("Esquema de Cores"))
        self.color_scheme_row.set_subtitle(_("Sobrescreve o tema com cores personalizadas"))
        self.color_scheme_row.connect('notify::active', self._on_color_scheme_toggled)
        appearance_group.add(self.color_scheme_row)

        # Color selector group
        self.colors_group = Adw.PreferencesGroup()
        self.colors_group.set_title(_("Cores Personalizadas"))
        general_page.add(self.colors_group)

        # Background color
        bg_row = Adw.ActionRow()
        bg_row.set_title(_("Cor de Fundo"))
        bg_row.set_subtitle(_("Cor principal da janela e editor"))
        self.bg_color_btn = self._create_color_picker_button()
        bg_row.add_suffix(self.bg_color_btn)
        self.colors_group.add(bg_row)

        # Font color
        font_row = Adw.ActionRow()
        font_row.set_title(_("Cor da Fonte"))
        font_row.set_subtitle(_("Cor do texto em todo o aplicativo"))
        self.font_color_btn = self._create_color_picker_button()
        font_row.add_suffix(self.font_color_btn)
        self.colors_group.add(font_row)

        # Accent Color
        accent_row = Adw.ActionRow()
        accent_row.set_title(_("Cor de Destaque"))
        accent_row.set_subtitle(_("Botões, links e elementos interativos"))
        self.accent_color_btn = self._create_color_picker_button()
        accent_row.add_suffix(self.accent_color_btn)
        self.colors_group.add(accent_row)

        # Restore default
        reset_color_row = Adw.ActionRow()
        reset_color_row.set_title(_("Restaurar Cores Padrão"))
        reset_btn = Gtk.Button(label=_("Restaurar"))
        reset_btn.add_css_class("flat")
        reset_btn.set_valign(Gtk.Align.CENTER)
        reset_btn.connect('clicked', self._on_reset_colors_clicked)
        reset_color_row.add_suffix(reset_btn)
        self.colors_group.add(reset_color_row)

        # Updates group
        updates_group = Adw.PreferencesGroup()
        updates_group.set_title(_("Atualizações"))
        general_page.add(updates_group)

        self.check_updates_row = Adw.SwitchRow()
        self.check_updates_row.set_title(_("Verificar Atualizações Automaticamente"))
        self.check_updates_row.set_subtitle(
            _("Consultar o GitHub ao iniciar para verificar se há novas versões")
        )
        self.check_updates_row.connect('notify::active', self._on_check_updates_changed)
        updates_group.add(self.check_updates_row)

        # Editor page
        editor_page = Adw.PreferencesPage()
        editor_page.set_title(_("Editor"))
        editor_page.set_icon_name('tac-accessories-text-editor-symbolic')
        self.add(editor_page)

        # Behavior group
        behavior_group = Adw.PreferencesGroup()
        behavior_group.set_title(_("Comportamento"))
        editor_page.add(behavior_group)

        # Auto save
        self.auto_save_row = Adw.SwitchRow()
        self.auto_save_row.set_title(_("Salvamento Automático"))
        self.auto_save_row.set_subtitle(_("Salvar projetos automaticamente ao editar"))
        self.auto_save_row.connect('notify::active', self._on_auto_save_changed)
        behavior_group.add(self.auto_save_row)

        # Word wrap
        self.word_wrap_row = Adw.SwitchRow()
        self.word_wrap_row.set_title(_("Quebra de Linha Automática"))
        self.word_wrap_row.set_subtitle(_("Ajustar texto à largura do editor"))
        self.word_wrap_row.connect('notify::active', self._on_word_wrap_changed)
        behavior_group.add(self.word_wrap_row)

        # Typography group
        typography_group = Adw.PreferencesGroup()
        typography_group.set_title(_("Tipografia"))
        typography_group.set_description(_("Afeta a exibição no editor e o tamanho base do documento"))
        editor_page.add(typography_group)

        # Font size row
        font_size_row = Adw.ActionRow()
        font_size_row.set_title(_("Tamanho da Fonte Base"))
        font_size_row.set_subtitle(_("Tamanho padrão para novos parágrafos (títulos e citações escalam proporcionalmente)"))

        self.font_size_spin = Gtk.SpinButton()
        self.font_size_spin.set_adjustment(
            Gtk.Adjustment(value=12, lower=8, upper=32, step_increment=1, page_increment=2)
        )
        self.font_size_spin.set_numeric(True)
        self.font_size_spin.set_valign(Gtk.Align.CENTER)
        self.font_size_spin.connect('value-changed', self._on_font_size_changed)
        font_size_row.add_suffix(self.font_size_spin)
        typography_group.add(font_size_row)

        # AI page assistant
        ai_page = Adw.PreferencesPage()
        ai_page.set_title(_("Assistente de IA"))
        ai_page.set_icon_name('tac-document-properties-symbolic')
        self.add(ai_page)

        ai_group = Adw.PreferencesGroup()
        ai_group.set_title(_("Configurações do Assistente"))
        ai_group.set_description(
            _("Configure o provedor e credenciais para gerar revisões.")
        )
        ai_page.add(ai_group)

         # Link to Wiki
        wiki_row = Adw.ActionRow()
        wiki_row.set_title(_("Guia de Configuração"))
        wiki_row.set_subtitle(_("Leia a documentação para saber como obter as chaves de API"))
        
        wiki_button = Gtk.Button()
        wiki_button.set_icon_name('tac-help-browser-symbolic')
        wiki_button.set_valign(Gtk.Align.CENTER)
        wiki_button.add_css_class("flat")
        wiki_button.set_tooltip_text(_("Abrir Documentação"))
        wiki_button.connect('clicked', self._on_ai_wiki_clicked)
        
        wiki_row.add_suffix(wiki_button)
        ai_group.add(wiki_row)

        self.ai_enabled_row = Adw.SwitchRow(
            title=_("Habilitar Assistente de IA"),
            subtitle=_("Permitir prompts usando provedor externo (Ctrl+Shift+I)."),
        )
        self.ai_enabled_row.connect("notify::active", self._on_ai_enabled_changed)
        ai_group.add(self.ai_enabled_row)

        self.ai_provider_row = Adw.ComboRow()
        self.ai_provider_row.set_title(_("Provedor"))
        self._ai_provider_options = [
            ("gemini", "Gemini"),
            ("openrouter", "OpenRouter.ai"),
            ("maritaca", "Maritaca AI (Sabiá)"),
        ]
        provider_model = Gtk.StringList.new([label for _pid, label in self._ai_provider_options])
        self.ai_provider_row.set_model(provider_model)
        self.ai_provider_row.connect("notify::selected", self._on_ai_provider_changed)
        ai_group.add(self.ai_provider_row)

        self.ai_model_row = Adw.ActionRow(title=_("Modelo"))
        self.ai_refresh_btn = Gtk.Button(
            icon_name='tac-view-refresh-symbolic',
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Atualizar a lista de modelos"),
        )
        self.ai_refresh_btn.add_css_class("flat")
        self.ai_refresh_btn.connect("clicked", lambda _btn: self._refresh_ai_models())
        self.ai_model_row.add_suffix(self.ai_refresh_btn)
        self.ai_model_row.add_suffix(self._create_ai_model_menu())
        self.ai_model_row.set_activatable_widget(self.ai_model_btn)
        ai_group.add(self.ai_model_row)

        self.ai_api_key_row = Adw.ActionRow(
            title=_("Chave da API"),
            subtitle=_("Armazenada localmente e usada para autenticação."),
        )
        self.ai_api_key_entry = Gtk.PasswordEntry(
            placeholder_text=_("Cole sua chave de API"),
            show_peek_icon=True,
            hexpand=True,
        )
        # auto save removed for use save button
        self.ai_api_key_row.add_suffix(self.ai_api_key_entry)
        self.ai_api_key_row.set_activatable_widget(self.ai_api_key_entry)
        ai_group.add(self.ai_api_key_row)

        # Save button
        save_btn = Gtk.Button(label=_("Salvar Configurações de IA"))
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        save_btn.set_margin_top(10)
        save_btn.set_margin_bottom(10)
        save_btn.set_halign(Gtk.Align.CENTER)
        save_btn.set_size_request(200, -1)
        save_btn.connect("clicked", self._on_save_ai_clicked)
        
        # Add button to group
        ai_group.add(save_btn)

        # List of widgets to enable/disable
        self._ai_config_widgets = [
            self.ai_provider_row,
            self.ai_model_row,
            self.ai_model_btn,
            self.ai_refresh_btn,
            self.ai_api_key_row,
            self.ai_api_key_entry,
            save_btn 
        ]

    def _create_ai_model_menu(self) -> Gtk.MenuButton:
        """Drop-down with search listing the provider's models."""
        self.ai_model_label = Gtk.Label(
            ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=30, xalign=0
        )
        self.ai_model_btn = Gtk.MenuButton(valign=Gtk.Align.CENTER)
        content = Gtk.Box(spacing=6)
        content.append(self.ai_model_label)
        content.append(Gtk.Image.new_from_icon_name("tac-go-down-symbolic"))
        self.ai_model_btn.set_child(content)

        self.ai_model_search = Gtk.SearchEntry(placeholder_text=_("Pesquisar modelo"))
        self.ai_model_search.connect("search-changed", lambda _e: self._fill_ai_model_list())
        self.ai_model_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.ai_model_list.connect("row-activated", self._on_ai_model_chosen)
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            max_content_height=320,
            propagate_natural_height=True,
        )
        scrolled.set_child(self.ai_model_list)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=340
        )
        box.append(self.ai_model_search)
        box.append(scrolled)
        self.ai_model_popover = Gtk.Popover(child=box)
        self.ai_model_popover.connect("map", self._on_ai_model_menu_open)
        self.ai_model_btn.set_popover(self.ai_model_popover)
        return self.ai_model_btn

    def _on_ai_model_menu_open(self, _popover) -> None:
        self.ai_model_search.set_text("")
        self._fill_ai_model_list()
        self.ai_model_search.grab_focus()

    def _fill_ai_model_list(self) -> None:
        """Automatic option, then the provider's models matching the search."""
        self.ai_model_list.remove_all()
        models = self.config.get_ai_model_list(self._ai_shown_provider)
        typed = self.ai_model_search.get_text().strip()
        query = typed.lower()

        def add(model, text, subtitle=""):
            row = Gtk.ListBoxRow()
            row.model = model
            box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                margin_top=6, margin_bottom=6, margin_start=8, margin_end=8,
            )
            box.append(Gtk.Label(label=text, xalign=0, wrap=True,
                                 wrap_mode=Pango.WrapMode.WORD_CHAR))
            if subtitle:
                label = Gtk.Label(label=subtitle, xalign=0, wrap=True)
                label.add_css_class("dim-label")
                label.add_css_class("caption")
                box.append(label)
            row.set_child(box)
            self.ai_model_list.append(row)

        if not query:
            add("", _("Automático (recomendado)"), _("Agora: {model}").format(
                model=ai_models.recommended_model(self._ai_shown_provider, models)))
        for model in models:
            if query in model.lower():
                add(model, model)
        # Model missing from the list: can still be used by typing its name
        if typed and typed not in models:
            add(typed, _("Usar “{model}”").format(model=typed))

    def _on_ai_model_chosen(self, _listbox, row) -> None:
        self._set_ai_model(row.model)
        self.ai_model_popover.popdown()

    def _set_ai_model(self, model: str) -> None:
        self._ai_model = model
        self._update_ai_model_label()

    def _update_ai_model_label(self) -> None:
        provider = self._ai_shown_provider
        text = self._ai_model or _("Automático ({model})").format(
            model=ai_models.recommended_model(
                provider, self.config.get_ai_model_list(provider)))
        self.ai_model_label.set_text(text)
        self.ai_model_btn.set_tooltip_text(text)

    def _refresh_ai_models(self, only_if_old: bool = False) -> None:
        """Download the list of models of the provider on screen, using the
        key typed in the window (even if not saved yet)."""
        provider = self._ai_shown_provider
        api_key = self.ai_api_key_entry.get_text().strip()
        if provider is None or provider in self._ai_fetching:
            return
        if only_if_old and not self.config.ai_model_list_is_old(provider):
            return
        if not api_key and provider != "openrouter":
            if not only_if_old:
                self.add_toast(Adw.Toast.new(_("Informe a chave da API para listar os modelos.")))
            return

        def worker():
            models, error = None, None
            try:
                models = ai_models.fetch_models(provider, api_key)
            except Exception as exc:
                error = exc
            GLib.idle_add(self._on_ai_models_fetched, provider, models, error, only_if_old)

        self._ai_fetching.add(provider)
        self._update_ai_provider_ui(provider)
        threading.Thread(target=worker, daemon=True).start()

    def _on_ai_models_fetched(self, provider, models, error, quiet) -> bool:
        self._ai_fetching.discard(provider)
        if models:
            self.config.set_ai_model_list(provider, models)
            self.config.save()
        else:
            print(f"[IA] lista de modelos ({provider}): {error}")
        if provider == self._ai_shown_provider:
            self._update_ai_provider_ui(provider)
            self._update_ai_model_label()
            if self.ai_model_popover.get_mapped():
                self._fill_ai_model_list()
        if not quiet:
            self.add_toast(Adw.Toast.new(
                _("{n} modelos disponíveis").format(n=len(models)) if models else
                _("Não foi possível atualizar a lista. Verifique a chave e a internet.")
            ))
        return False

    def _on_ai_wiki_clicked(self, button):
        """Open the AI Assistant wiki page"""
        url = "https://github.com/narayanls/tac-writer/wiki/Fun%C3%A7%C3%B5es-Adicionais#-assistente-de-ia-para-revis%C3%A3o-textual"
        try:
            # Usar Gtk.UriLauncher is better for GTK4
            launcher = Gtk.UriLauncher.new(uri=url)
            launcher.launch(self, None, None)
        except AttributeError:
            # Fallback for older versions
            Gio.AppInfo.launch_default_for_uri(url, None)
        except Exception as e:
            print(_("Erro ao abrir wiki: {}").format(e))

    def _load_preferences(self):
        """Load preferences from config"""
        try:
            # Appearance
            self.dark_theme_row.set_active(self.config.get('use_dark_theme', False))

            # Behavior
            self.auto_save_row.set_active(self.config.get('auto_save', True))
            self.word_wrap_row.set_active(self.config.get('word_wrap', True))

            # Editor - Typography
            font_size = self.config.get('font_size', 12)
            self.font_size_spin.set_value(float(font_size))
            
            # AI Assistant
            self.ai_enabled_row.set_active(self.config.get_ai_assistant_enabled())
            provider = self.config.get_ai_assistant_provider()
            provider_ids = [pid for pid, _label in self._ai_provider_options]
            try:
                self.ai_provider_row.set_selected(provider_ids.index(provider))
            except ValueError:
                self.ai_provider_row.set_selected(0)
                provider = provider_ids[0]
            
            self._show_ai_entries(provider)
            
            self._update_ai_controls_sensitive(self.config.get_ai_assistant_enabled())
            self._update_ai_provider_ui(provider)

            # Color scheme - load buttons before switch
            self._set_color_btn(self.bg_color_btn, self.config.get_color_bg())
            self._set_color_btn(self.font_color_btn, self.config.get_color_font())
            self._set_color_btn(self.accent_color_btn, self.config.get_color_accent())
            self.color_scheme_row.set_active(self.config.get_color_scheme_enabled())
            self._update_color_controls_sensitive(self.config.get_color_scheme_enabled())
            
            # Updates
            self.check_updates_row.set_active(self.config.get('check_for_updates', True))

        except Exception as e:
            print(_("Erro ao carregar preferências: {}").format(e))

    def _on_save_ai_clicked(self, button):
        """Handle manual save of AI settings"""
        try:
            # 1. Get Provider
            provider_id = self.config.get_ai_assistant_provider()
            index = self.ai_provider_row.get_selected()
            if 0 <= index < len(self._ai_provider_options):
                provider_id = self._ai_provider_options[index][0]
                self.config.set_ai_assistant_provider(provider_id)

            # 2. Model and API key of every provider edited in this window
            # (each provider has its own, so none overwrites the others)
            self._stash_ai_entries()
            for pid, (model, api_key) in self._ai_drafts.items():
                self.config.set_ai_model_for_provider(pid, model)
                self.config.set_ai_api_key_for_provider(pid, api_key)

            # 3. Save to disk
            self.config.save()

            self._refresh_ai_models(only_if_old=True)

            # 4. Show Feedback (Toast)
            toast = Adw.Toast.new(_("Configurações de IA Salvas"))
            toast.set_timeout(2)
            self.add_toast(toast)
            
        except Exception as e:
            print(_("Erro ao salvar configurações de IA: {}").format(e))
            error_toast = Adw.Toast.new(_("Erro ao salvar configurações"))
            self.add_toast(error_toast)

    def _on_dark_theme_changed(self, switch, pspec):
        """Handle dark theme toggle"""
        try:
            self.config.set('use_dark_theme', switch.get_active())
            self.config.save()

            # Apply theme immediately
            style_manager = Adw.StyleManager.get_default()
            if switch.get_active():
                style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            else:
                style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
        except Exception as e:
            print(_("Erro ao alterar tema: {}").format(e))

    def _on_font_family_changed(self, combo, pspec):
        """Handle font family change"""
        try:
            model = combo.get_model()
            selected_font = model.get_string(combo.get_selected())
            self.config.set('font_family', selected_font)
            self.config.save()
        except Exception as e:
            print(_("Erro ao alterar família da fonte: {}").format(e))

    def _on_font_size_changed(self, spin):
        """Handle font size change"""
        try:
            size = int(spin.get_value())
            self.config.set('font_size', size)
            self.config.save()
            self.emit('font-size-changed', size)
        except Exception as e:
            print(_("Erro ao alterar tamanho da fonte: {}").format(e))

    def _on_auto_save_changed(self, switch, pspec):
        """Handle auto save toggle"""
        try:
            self.config.set('auto_save', switch.get_active())
            self.config.save()
        except Exception as e:
            print(_("Erro ao alterar salvamento automático: {}").format(e))

    def _on_word_wrap_changed(self, switch, pspec):
        """Handle word wrap toggle"""
        try:
            self.config.set('word_wrap', switch.get_active())
            self.config.save()
        except Exception as e:
            print(_("Erro ao alterar quebra de linha: {}").format(e))


    def _on_ai_enabled_changed(self, switch, pspec):
        enabled = switch.get_active()
        self.config.set_ai_assistant_enabled(enabled)
        self.config.save()
        self._update_ai_controls_sensitive(enabled)

    def _on_ai_provider_changed(self, combo_row, pspec):
        # Just updates the UI, the actual saving happens on the Save button
        index = combo_row.get_selected()
        if 0 <= index < len(self._ai_provider_options):
            provider_id = self._ai_provider_options[index][0]
            self._stash_ai_entries()
            self._show_ai_entries(provider_id)
            self._update_ai_provider_ui(provider_id)

    def _stash_ai_entries(self) -> None:
        """Remember what is typed for the provider currently on screen, so
        switching providers before saving does not discard it."""
        provider_id = self._ai_shown_provider
        if provider_id is not None:
            self._ai_drafts[provider_id] = (
                self._ai_model,
                self.ai_api_key_entry.get_text().strip(),
            )

    def _show_ai_entries(self, provider_id: str) -> None:
        """Show the provider's own model and key: what was typed in this
        window or, failing that, what is saved (empty if none)."""
        model, api_key = self._ai_drafts.get(provider_id) or (
            self.config.get_ai_model_for_provider(provider_id) or "",
            self.config.get_ai_api_key_for_provider(provider_id) or "",
        )
        self._ai_shown_provider = provider_id
        self.ai_api_key_entry.set_text(api_key)
        self._set_ai_model(model)
        if self.config.get_ai_assistant_enabled():
            self._refresh_ai_models(only_if_old=True)

    def _update_ai_controls_sensitive(self, enabled: bool) -> None:
        for widget in getattr(self, "_ai_config_widgets", []):
            widget.set_sensitive(enabled)

    def _update_ai_provider_ui(self, provider: str) -> None:
        if not provider or provider == "groq":
            provider = "gemini"

        key_help = {
            "gemini": _("Chave de API do Google AI Studio."),
            "openrouter": _("Chave de API do OpenRouter."),
            "maritaca": _("Chave de API da plataforma Maritaca (plataforma.maritaca.ai)."),
        }
        self.ai_api_key_row.set_subtitle(
            key_help.get(provider, _("Chave de API usada para autenticação."))
        )

        fetching = provider in self._ai_fetching
        self.ai_refresh_btn.set_sensitive(
            not fetching and self.config.get_ai_assistant_enabled()
        )
        self.ai_model_row.set_subtitle(
            _("Atualizando a lista…") if fetching
            else _("“Automático” acompanha os modelos novos.")
        )

    # Color scheme methods

    def _create_color_picker_button(self):
        """Cria um botão seletor de cor customizado e redimensionável"""
        # Utiliza nossa classe recém-criada
        btn = TacColorPickerButton(parent_window=self)
        btn.set_valign(Gtk.Align.CENTER)
        
        # Conecta o sinal mantendo a mesma lógica que você já tinha construído
        btn.connect('notify::rgba', self._on_color_picker_changed)
        return btn

    def _set_color_btn(self, btn, hex_color):
        """Define a cor de um botão a partir de string hex"""
        rgba = Gdk.RGBA()
        if not rgba.parse(hex_color):
            rgba.parse('#888888')
        btn.set_rgba(rgba)

    def _on_color_scheme_toggled(self, switch, pspec):
        """Ativa/desativa o esquema de cores personalizado"""
        enabled = switch.get_active()
        self.config.set_color_scheme_enabled(enabled)
        self.config.save()
        self._update_color_controls_sensitive(enabled)
        self._push_color_scheme_to_window()

    def _on_color_picker_changed(self, btn, pspec):
        """Chamado quando qualquer cor é alterada pelo usuário"""
        if not self.color_scheme_row.get_active():
            return
        self._save_current_colors()
        self._push_color_scheme_to_window()

    def _on_reset_colors_clicked(self, btn):
        """Restaura as cores padrão"""
        self._set_color_btn(self.bg_color_btn, '#ffffff')
        self._set_color_btn(self.font_color_btn, '#2e2e2e')
        self._set_color_btn(self.accent_color_btn, '#3584e4')
        self._save_current_colors()
        self._push_color_scheme_to_window()

    def _update_color_controls_sensitive(self, enabled):
        """Ativa/desativa os controles de cores"""
        self.colors_group.set_sensitive(enabled)

    def _save_current_colors(self):
        """Salva as cores atuais dos botões no config"""
        self.config.set_color_bg(self._rgba_to_hex(self.bg_color_btn.get_rgba()))
        self.config.set_color_font(self._rgba_to_hex(self.font_color_btn.get_rgba()))
        self.config.set_color_accent(self._rgba_to_hex(self.accent_color_btn.get_rgba()))
        self.config.save()

    def _push_color_scheme_to_window(self):
        """Aplica ou remove o esquema de cores na janela principal em tempo real"""
        parent = self.get_transient_for()
        if not parent:
            return
        if self.color_scheme_row.get_active():
            if hasattr(parent, 'apply_color_scheme'):
                parent.apply_color_scheme(
                    self.config.get_color_bg(),
                    self.config.get_color_font(),
                    self.config.get_color_accent(),
                )
        else:
            if hasattr(parent, 'remove_color_scheme'):
                parent.remove_color_scheme()

    @staticmethod
    def _rgba_to_hex(rgba):
        """Converte Gdk.RGBA para string hex #rrggbb"""
        r = max(0, min(255, int(rgba.red * 255)))
        g = max(0, min(255, int(rgba.green * 255)))
        b = max(0, min(255, int(rgba.blue * 255)))
        return f'#{r:02x}{g:02x}{b:02x}'

    def _on_check_updates_changed(self, switch, pspec):
        """Handle update checking toggle"""
        try:
            self.config.set('check_for_updates', switch.get_active())
            self.config.save()
        except Exception as e:
            print(_("Erro ao alterar verificação de atualizações: {}").format(e))

class WelcomeDialog(Adw.Window):
    """Welcome dialog explaining TAC Writer and CAT technique"""

    __gtype_name__ = 'TacWelcomeDialog'

    __gsignals__ = {
        'dialog-closed': (GObject.SIGNAL_RUN_FIRST, None, ()),
    }

    def __init__(self, parent, config: Config, **kwargs):
        super().__init__(**kwargs)
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_resizable(True)
        self.config = config

        # Smaller window size since we removed content
        self.set_default_size(600, 500)

        # Create UI
        self._create_ui()

    def _create_ui(self):
        """Create the welcome dialog UI"""
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        # HeaderBar with custom style
        headerbar = Adw.HeaderBar()
        headerbar.set_show_title(False)
        headerbar.add_css_class("flat")

        # Apply custom CSS to reduce header padding
        try:
            css_provider = Gtk.CssProvider()
            css_provider.load_from_data("""
            headerbar {
                min-height: 24px;
                padding: 2px 6px;
            }
            """)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
        except Exception as e:
            print(_("Erro ao aplicar CSS do diálogo de boas-vindas: {}").format(e))

        main_box.append(headerbar)

        # ScrolledWindow for content
        scrolled_window = Gtk.ScrolledWindow()
        scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled_window.set_vexpand(True)

        # Content container
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content_box.set_margin_top(8)
        content_box.set_margin_bottom(16)
        content_box.set_margin_start(20)
        content_box.set_margin_end(20)

        # Icon and title
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        title_box.set_halign(Gtk.Align.CENTER)

        # App icon
        icon = Gtk.Image.new_from_icon_name('tac-writer')
        icon.set_pixel_size(56)
        icon.add_css_class("accent")
        title_box.append(icon)

        # Title
        title_label = Gtk.Label()
        title_label.set_markup("<span size='large' weight='bold'>" + _("O que é o Tac Writer?") + "</span>")
        title_label.set_halign(Gtk.Align.CENTER)
        title_box.append(title_label)

        content_box.append(title_box)

        # Content text
        content_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        # CAT explanation
        cat_label = Gtk.Label()
        cat_label.set_markup("<b>" + _("Técnica da Argumentação Contínua (TAC):") + "</b>")
        cat_label.set_halign(Gtk.Align.START)
        content_text_box.append(cat_label)

        cat_desc = Gtk.Label()
        cat_desc.set_text(_("Tac Writer é uma ferramenta baseada em TAC (Técnica da Argumentação Contínua) e no método Pomodoro. TAC ajuda a escrever o desenvolvimento de uma idea de maneira organizada, separando o parágrafo em diferentes etapas. Leia a wiki para aproveitar todos os recursos. Para abrir a wiki clique no ícone '?'"))
        cat_desc.set_wrap(True)
        cat_desc.set_halign(Gtk.Align.CENTER)
        cat_desc.set_justify(Gtk.Justification.LEFT)
        cat_desc.set_max_width_chars(60)
        content_text_box.append(cat_desc)

        # Wiki link section
        wiki_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        wiki_box.set_halign(Gtk.Align.CENTER)
        wiki_box.set_margin_top(16)

        wiki_button = Gtk.Button()
        wiki_button.set_label(_("Saiba Mais - Documentação Online"))
        wiki_button.set_icon_name('tac-help-browser-symbolic')
        wiki_button.add_css_class("flat")
        wiki_button.add_css_class("wiki-help-button")
        wiki_button.set_tooltip_text(_("Acesse o guia completo e tutoriais"))
        wiki_button.connect('clicked', self._on_wiki_clicked)
        wiki_box.append(wiki_button)

        content_text_box.append(wiki_box)
        content_box.append(content_text_box)

        # Separator before switch
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        separator.set_margin_top(8)
        content_box.append(separator)

        # Show on startup toggle
        toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        toggle_box.set_margin_top(8)

        toggle_label = Gtk.Label()
        toggle_label.set_text(_("Mostrar este diálogo ao iniciar"))
        toggle_label.set_hexpand(True)
        toggle_label.set_halign(Gtk.Align.START)
        toggle_box.append(toggle_label)

        self.show_switch = Gtk.Switch()
        self.show_switch.set_active(self.config.get('show_welcome_dialog', True))
        self.show_switch.connect('notify::active', self._on_switch_toggled)
        self.show_switch.set_valign(Gtk.Align.CENTER)
        toggle_box.append(self.show_switch)
        content_box.append(toggle_box)

        # Start button
        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        button_box.set_halign(Gtk.Align.CENTER)
        button_box.set_margin_top(16)

        start_button = Gtk.Button()
        start_button.set_label(_("Vamos Começar"))
        start_button.add_css_class("suggested-action")
        start_button.connect('clicked', self._on_start_clicked)
        button_box.append(start_button)

        content_box.append(button_box)

        # Add content_box to ScrolledWindow
        scrolled_window.set_child(content_box)
        main_box.append(scrolled_window)

        # Set the content
        self.set_content(main_box)

    def _on_switch_toggled(self, switch, gparam):
        """Handle switch toggle"""
        try:
            self.config.set('show_welcome_dialog', switch.get_active())
            self.config.save()
        except Exception as e:
            print(_("Erro ao salvar preferência do diálogo de boas-vindas: {}").format(e))

    def _on_start_clicked(self, button):
        """Handle start button click"""
        # Emit signal before destroying
        self.emit('dialog-closed')
        self.destroy()
        
    def _on_wiki_clicked(self, button):
        """Handle wiki button click - open external browser"""
        wiki_url = "https://github.com/narayanls/tac-writer/wiki"
        
        try:
            # Try GTK4 native launcher
            launcher = Gtk.UriLauncher.new(uri=wiki_url)
            launcher.launch(self, None, None)
        except AttributeError:
            # Fallback: Gio.AppInfo
            try:
                Gio.AppInfo.launch_default_for_uri(wiki_url, None)
            except Exception as e:
                print(_("Não foi possível abrir URL via Gio: {}").format(e))
        except Exception as e:
            print(_("Erro ao abrir lançador: {}").format(e))


def AboutDialog(parent):
    """Create and show about dialog"""
    dialog = Adw.AboutWindow()
    dialog.set_transient_for(parent)
    dialog.set_modal(True)

    # Get config instance to access version info
    config = Config()

    # Application information
    dialog.set_application_name(config.APP_NAME)
    dialog.set_application_icon("tac-writer")
    dialog.set_version("1.6.0")
    dialog.set_developer_name(_(config.APP_DESCRIPTION))
    dialog.set_website(config.APP_WEBSITE)

    # Description
    dialog.set_comments(_(config.APP_DESCRIPTION))

    # License
    dialog.set_license_type(Gtk.License.GPL_3_0)

    # Credits
    dialog.set_developers([
        f"{', '.join(config.APP_DEVELOPERS)} {config.APP_WEBSITE}"
    ])
    dialog.set_designers(config.APP_DESIGNERS)

    dialog.set_copyright(config.APP_COPYRIGHT)

    return dialog


class BackupManagerDialog(Adw.Window):
    """Dialog for managing database backups"""

    __gtype_name__ = 'TacBackupManagerDialog'

    __gsignals__ = {
        'database-imported': (GObject.SIGNAL_RUN_FIRST, None, ()),
    }

    def __init__(self, parent, project_manager: ProjectManager, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Gerenciador de Backups"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(700, 500)
        self.set_resizable(True)

        self.project_manager = project_manager
        self.backups_list = []

        self._create_ui()
        self._refresh_backups()

    def _create_ui(self):
        """Create the backup manager UI"""
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        
        # Close button
        close_button = Gtk.Button()
        close_button.set_label(_("Fechar"))
        close_button.connect('clicked', lambda x: self.destroy())
        header_bar.pack_start(close_button)

        # Create backup button
        create_backup_button = Gtk.Button()
        create_backup_button.set_label(_("Criar Backup"))
        create_backup_button.add_css_class("suggested-action")
        create_backup_button.connect('clicked', self._on_create_backup)
        header_bar.pack_end(create_backup_button)

        # Import button
        import_button = Gtk.Button()
        import_button.set_label(_("Importar Banco de Dados"))
        import_button.connect('clicked', self._on_import_database)
        header_bar.pack_end(import_button)

        content_box.append(header_bar)

        # Main content
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_box.set_margin_start(24)
        main_box.set_margin_end(24)
        main_box.set_margin_top(24)
        main_box.set_margin_bottom(24)
        main_box.set_spacing(16)

        # Status group
        status_group = Adw.PreferencesGroup()
        status_group.set_title(_("Banco de Dados Atual"))
        
        try:
            db_info = self.project_manager.get_database_info()
        except Exception as e:
            print(_("Erro ao obter info do banco de dados: {}").format(e))
            db_info = {
                'database_path': 'Unknown',
                'database_size_bytes': 0,
                'project_count': 0
            }
        
        # Database path
        path_row = Adw.ActionRow()
        path_row.set_title(_("Local do Banco de Dados"))
        path_row.set_subtitle(db_info['database_path'])
        status_group.add(path_row)

        # Database stats
        stats_row = Adw.ActionRow()
        stats_row.set_title(_("Estatísticas"))
        stats_text = _("{} projects, {} MB").format(
            db_info['project_count'],
            round(db_info['database_size_bytes'] / (1024*1024), 2)
        )
        stats_row.set_subtitle(stats_text)
        status_group.add(stats_row)

        main_box.append(status_group)

        # Backups list
        backups_group = Adw.PreferencesGroup()
        backups_group.set_title(_("Backups Disponíveis"))
        backups_group.set_description(_("Backups são salvos em Documentos/TAC Projects/database_backups"))

        # Scrolled window for backups
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(200)

        self.backups_listbox = Gtk.ListBox()
        self.backups_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.backups_listbox.add_css_class("boxed-list")

        scrolled.set_child(self.backups_listbox)
        
        backups_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        backups_box.append(backups_group)
        backups_box.append(scrolled)
        
        main_box.append(backups_box)
        
        scrolled_main = Gtk.ScrolledWindow()
        scrolled_main.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled_main.set_child(main_box)
        content_box.append(scrolled_main)

    def _refresh_backups(self):
        """Refresh the backups list"""
        # Clear existing items
        child = self.backups_listbox.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.backups_listbox.remove(child)
            child = next_child

        # Load backups
        try:
            self.backups_list = self.project_manager.list_available_backups()
        except Exception as e:
            print(_("Erro ao listar backups: {}").format(e))
            self.backups_list = []

        if not self.backups_list:
            # Show empty state
            empty_row = Adw.ActionRow()
            empty_row.set_title(_("No backups found"))
            empty_row.set_subtitle(_("Create a backup or import an existing database file"))
            self.backups_listbox.append(empty_row)
            return

        # Add backup rows
        for backup in self.backups_list:
            row = self._create_backup_row(backup)
            self.backups_listbox.append(row)

    def _create_backup_row(self, backup: Dict[str, Any]):
        """Create a row for a backup"""
        row = Adw.ActionRow()
        
        # Title and subtitle
        row.set_title(backup['name'])
        
        size_mb = backup['size'] / (1024 * 1024)
        created_str = backup['created_at'].strftime('%Y-%m-%d %H:%M')
        subtitle = _("{:.1f} MB • {} projects • {}").format(
            size_mb, backup['project_count'], created_str
        )
        row.set_subtitle(subtitle)

        # Status indicator
        if backup['is_valid']:
            status_icon = Gtk.Image.new_from_icon_name('tac-emblem-ok-symbolic')
            status_icon.set_tooltip_text(_("Valid backup"))
        else:
            status_icon = Gtk.Image.new_from_icon_name('tac-dialog-warning-symbolic')
            status_icon.set_tooltip_text(_("Invalid or corrupted backup"))
            status_icon.add_css_class("warning")

        row.add_prefix(status_icon)

        # Action buttons
        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        # Restore button
        if backup['is_valid']:
            restore_button = Gtk.Button()
            restore_button.set_icon_name('tac-document-revert-symbolic')
            restore_button.set_tooltip_text(_("Import this backup"))
            restore_button.add_css_class("flat")
            restore_button.connect('clicked', lambda btn, b=backup: self._on_restore_backup(b))
            button_box.append(restore_button)

        # Delete button
        delete_button = Gtk.Button()
        delete_button.set_icon_name('tac-user-trash-symbolic')
        delete_button.set_tooltip_text(_("Excluir backup"))
        delete_button.add_css_class("flat")
        delete_button.add_css_class("destructive-action")
        delete_button.connect('clicked', lambda btn, b=backup: self._on_delete_backup(b))
        button_box.append(delete_button)

        row.add_suffix(button_box)
        return row

    def _on_create_backup(self, button):
        """Handle create backup button"""
        button.set_sensitive(False)
        button.set_label(_("Criando..."))

        def backup_thread():
            try:
                backup_path = self.project_manager.create_manual_backup()
                GLib.idle_add(self._backup_created, backup_path, button)
            except Exception as e:
                print(_("Erro na thread de backup: {}").format(e))
                GLib.idle_add(self._backup_created, None, button)

        thread = threading.Thread(target=backup_thread, daemon=True)
        thread.start()

    def _backup_created(self, backup_path, button):
        """Callback when backup is created"""
        button.set_sensitive(True)
        button.set_label(_("Criar Backup"))

        if backup_path:
            # Show success toast in parent window
            parent_window = self.get_transient_for()
            if parent_window and hasattr(parent_window, '_show_toast'):
                parent_window._show_toast(_("Backup criado com sucesso"))
            self._refresh_backups()
        else:
            # Show error dialog
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Backup Failed"),
                _("Could not create backup. Check the console for details.")
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()

        return False

    def _on_import_database(self, button):
        """Handle import database button using Gtk.FileDialog"""
        # Criar filtros usando Gio.ListStore (padrão novo)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        
        filter_db = Gtk.FileFilter()
        filter_db.set_name(_("Arquivos de Banco de Dados (*.db)"))
        filter_db.add_pattern("*.db")
        filters.append(filter_db)

        filter_all = Gtk.FileFilter()
        filter_all.set_name(_("Todos os arquivos"))
        filter_all.add_pattern("*")
        filters.append(filter_all)

        dialog = Gtk.FileDialog()
        dialog.set_title(_("Importar Banco de Dados"))
        dialog.set_filters(filters)
        dialog.set_default_filter(filter_db)
        
        # Open the dialog and define the callback
        dialog.open(self, None, self._on_import_file_finish)

    def _on_import_file_finish(self, dialog, result):
        """Callback for file selection"""
        try:
            file = dialog.open_finish(result)
            if file:
                backup_path = Path(file.get_path())
                self._confirm_import(backup_path)
        except GLib.Error as e:
            # Occurs if the user cancels
            print(f"File selection cancelled or error: {e}")

    def _on_restore_backup(self, backup):
        """Handle restore backup button"""
        self._confirm_import(backup['path'])

    def _confirm_import(self, backup_path: Path):
        """Show confirmation dialog for import/merge"""
        # ... (código de validação existente permanece igual) ...

        # Show confirmation with options
        dialog = Adw.MessageDialog.new(
            self,
            _("Como deseja importar?"),
            _("Você selecionou um banco de dados externo. Escolha como deseja prosseguir:\n\n"
              "• Mesclar: Adiciona projetos novos e atualiza os existentes (Ideal para sincronizar PCs).\n"
              "• Substituir: Apaga tudo atual e coloca o backup no lugar.")
        )

        dialog.add_response("cancel", _("Cancelar"))
        dialog.add_response("replace", _("Substituir Tudo"))
        dialog.add_response("merge", _("Mesclar (Sincronizar)"))
        
        # Button styles
        dialog.set_response_appearance("replace", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("merge", Adw.ResponseAppearance.SUGGESTED)
        
        dialog.set_default_response("merge")

        dialog.connect('response', lambda d, r, path=backup_path: self._import_action_selected(d, r, path))
        dialog.present()

    def _import_action_selected(self, dialog, response, backup_path):
        dialog.destroy()
        # Compare for merge
        if response == "replace":
            self._perform_import(backup_path) 
        elif response == "merge":
            self._perform_merge(backup_path) 

    def _perform_merge(self, backup_path: Path):
        """Perform the database merge"""
        loading_dialog = Adw.MessageDialog.new(
            self,
            _("Mesclando Bancos de Dados"),
            _("Analisando e sincronizando projetos...")
        )
        loading_dialog.present()

        def merge_thread():
            try:
                # Call new method in ProjectManager
                stats = self.project_manager.merge_database(str(backup_path))
                GLib.idle_add(self._merge_finished, True, stats, loading_dialog)
            except Exception as e:
                print(_("Erro na thread de merge: {}").format(e))
                GLib.idle_add(self._merge_finished, False, str(e), loading_dialog)

        thread = threading.Thread(target=merge_thread, daemon=True)
        thread.start()

    def _merge_finished(self, success, result, loading_dialog):
        loading_dialog.destroy()

        if success:
            stats = result
            msg = _("Sincronização concluída com sucesso!\n\n"
                    "• Projetos novos: {}\n"
                    "• Projetos atualizados: {}\n"
                    "• Parágrafos processados: {}").format(
                        stats['projects_added'], 
                        stats['projects_updated'],
                        stats['paragraphs_processed']
                    )
            
            success_dialog = Adw.MessageDialog.new(self, _("Sucesso"), msg)
            success_dialog.add_response("ok", _("OK"))
            
            def on_success(dlg, resp):
                dlg.destroy()
                self.emit('database-imported')
                self.destroy()
                
            success_dialog.connect('response', on_success)
            success_dialog.present()
        else:
            error_msg = result
            error_dialog = Adw.MessageDialog.new(
                self, _("Erro na Mesclagem"), 
                _("Não foi possível mesclar: {}").format(error_msg)
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()
            
        return False

    def _import_confirmed(self, dialog, response, backup_path):
        """Handle import confirmation"""
        dialog.destroy()
        
        if response == "import":
            self._perform_import(backup_path)

    def _perform_import(self, backup_path: Path):
        """Perform the database import"""
        # Show loading state
        loading_dialog = Adw.MessageDialog.new(
            self,
            _("Importando Banco de Dados"),
            _("Por favor aguarde enquanto o banco de dados é importado...")
        )
        loading_dialog.present()

        def import_thread():
            try:
                success = self.project_manager.import_database(backup_path)
                GLib.idle_add(self._import_finished, success, loading_dialog)
            except Exception as e:
                print(_("Erro na thread de importação: {}").format(e))
                GLib.idle_add(self._import_finished, False, loading_dialog)

        thread = threading.Thread(target=import_thread, daemon=True)
        thread.start()

    def _import_finished(self, success, loading_dialog):
        """Callback when import is finished"""
        loading_dialog.destroy()

        if success:
            # Show success and emit signal
            success_dialog = Adw.MessageDialog.new(
                self,
                _("Import Successful"),
                _("Database imported successfully. The application will refresh to show the imported projects.")
            )
            success_dialog.add_response("ok", _("OK"))
            
            def on_success_response(dialog, response):
                dialog.destroy()
                self.emit('database-imported')
                self.destroy()
            
            success_dialog.connect('response', on_success_response)
            success_dialog.present()
        else:
            # Show error
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Import Failed"),
                _("Could not import the database. Your current database remains unchanged.")
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()

        return False

    def _on_delete_backup(self, backup):
        """Handle delete backup button"""
        dialog = Adw.MessageDialog.new(
            self,
            _("Excluir Backup?"),
            _("Are you sure you want to delete '{}'?\n\nThis action cannot be undone.").format(backup['name'])
        )

        dialog.add_response("cancel", _("Cancelar"))
        dialog.add_response("delete", _("Excluir"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        dialog.connect('response', lambda d, r, b=backup: self._delete_confirmed(d, r, b))
        dialog.present()

    def _delete_confirmed(self, dialog, response, backup):
        """Handle delete confirmation"""
        if response == "delete":
            try:
                success = self.project_manager.delete_backup(backup['path'])
                if success:
                    self._refresh_backups()
            except Exception as e:
                print(_("Erro ao excluir backup: {}").format(e))
        dialog.destroy()


class ImageDialog(Adw.Window):
    """Dialog for adding images to the document"""

    __gtype_name__ = 'TacImageDialog'

    __gsignals__ = {
        'image-added': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
        'image-updated': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
    }

    def __init__(self, parent, project, insert_after_index: int = -1, edit_paragraph=None, **kwargs):
        super().__init__(**kwargs)

        self.edit_mode = edit_paragraph is not None
        self.edit_paragraph = edit_paragraph

        if self.edit_mode:
            self.set_title(_("Editar Imagem"))
        else:
            self.set_title(_("Inserir Imagem"))

        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(700, 600)
        self.set_resizable(True)

        self.project = project
        self.insert_after_index = insert_after_index
        self.selected_file = None
        self.image_preview = None
        self.original_size = None

        self.config = Config()

        # Create UI
        self._create_ui()

        # If editing, load existing image data
        if self.edit_mode:
            self._load_existing_image()

    def _create_ui(self):
        """Create the dialog UI"""
        # Main content
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        header_bar.set_show_end_title_buttons(False)

        # Cancel button
        cancel_button = Gtk.Button(label=_("Cancelar"))
        cancel_button.connect('clicked', lambda b: self.destroy())
        header_bar.pack_start(cancel_button)

        # Insert/Update button
        button_label = _("Atualizar") if self.edit_mode else _("Inserir")
        self.insert_button = Gtk.Button(label=button_label)
        self.insert_button.add_css_class('tac-insert-image')
        self.insert_button.set_sensitive(self.edit_mode)  # Enabled in edit mode by default
        self.insert_button.connect('clicked', self._on_insert_clicked)
        header_bar.pack_end(self.insert_button)

        content_box.append(header_bar)

        # Scrolled window for content
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content_box.append(scrolled)

        # Main content box
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        main_box.set_margin_top(24)
        main_box.set_margin_bottom(24)
        main_box.set_margin_start(24)
        main_box.set_margin_end(24)
        scrolled.set_child(main_box)

        # File selection group
        file_group = Adw.PreferencesGroup()
        file_group.set_title(_("Arquivo de Imagem"))
        file_group.set_description(_("Selecione uma imagem para inserir no documento"))
        main_box.append(file_group)

        # File chooser button
        file_button_row = Adw.ActionRow()
        file_button_row.set_title(_("Selecionar Imagem"))
        self.file_label = Gtk.Label(label=_("No file selected"))
        self.file_label.add_css_class('dim-label')
        file_button_row.add_suffix(self.file_label)
        
        choose_button = Gtk.Button(label=_("Browse..."))
        choose_button.set_valign(Gtk.Align.CENTER)
        choose_button.connect('clicked', self._on_choose_file)
        file_button_row.add_suffix(choose_button)
        file_group.add(file_button_row)

        # Image preview
        self.preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.preview_box.set_visible(False)
        main_box.append(self.preview_box)

        preview_label = Gtk.Label()
        preview_label.set_markup(f"<b>{_('Pré-visualização')}</b>")
        preview_label.set_xalign(0)
        self.preview_box.append(preview_label)

        # Preview frame
        preview_frame = Gtk.Frame()
        preview_frame.set_halign(Gtk.Align.CENTER)
        self.preview_box.append(preview_frame)

        self.preview_image = Gtk.Picture()
        self.preview_image.set_can_shrink(True)
        self.preview_image.set_content_fit(Gtk.ContentFit.CONTAIN)
        preview_frame.set_child(self.preview_image)

        # Image info label
        self.info_label = Gtk.Label()
        self.info_label.add_css_class('dim-label')
        self.info_label.set_xalign(0)
        self.preview_box.append(self.info_label)

        # Formatting group
        self.format_group = Adw.PreferencesGroup()
        self.format_group.set_title(_("Formatação da Imagem"))
        self.format_group.set_visible(False)
        main_box.append(self.format_group)

        # Width adjustment
        width_row = Adw.ActionRow()
        width_row.set_title(_("Largura de Exibição (%)"))
        width_row.set_subtitle(_("Porcentagem da largura da página"))
        
        width_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        width_box.set_valign(Gtk.Align.CENTER)
        
        self.width_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 10, 100, 5)
        self.width_scale.set_value(80)
        self.width_scale.set_draw_value(True)
        self.width_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.width_scale.set_hexpand(True)
        self.width_scale.set_size_request(200, -1)
        width_box.append(self.width_scale)
        
        width_row.add_suffix(width_box)
        self.format_group.add(width_row)

        # Alignment selection
        alignment_row = Adw.ActionRow()
        alignment_row.set_title(_("Alinhamento"))
        alignment_row.set_subtitle(_("Posição da imagem na página"))
        
        alignment_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        alignment_box.set_valign(Gtk.Align.CENTER)
        
        self.alignment_group = None
        alignments = [
            ('left', _("Esquerda")),
            ('center', _("Centro")),
            ('right', _("Direita"))
        ]
        
        for value, label in alignments:
            radio = Gtk.CheckButton(label=label)
            if self.alignment_group is None:
                self.alignment_group = radio
                radio.set_active(True)  # Center is default
            else:
                radio.set_group(self.alignment_group)
                if value == 'center':
                    radio.set_active(True)
            
            radio.alignment_value = value
            alignment_box.append(radio)
        
        alignment_row.add_suffix(alignment_box)
        self.format_group.add(alignment_row)

        # Caption entry
        caption_row = Adw.EntryRow()
        caption_row.set_title(_("Legenda (opcional)"))
        self.caption_entry = caption_row
        self.format_group.add(caption_row)

        # Alt text entry
        alt_row = Adw.EntryRow()
        alt_row.set_title(_("Texto Alternativo (opcional)"))
        alt_row.set_show_apply_button(False)
        self.alt_entry = alt_row
        self.format_group.add(alt_row)

        # Position group
        self.position_group = Adw.PreferencesGroup()
        self.position_group.set_title(_("Posição no Documento"))
        self.position_group.set_visible(False)
        main_box.append(self.position_group)

        # Position selection
        position_row = Adw.ActionRow()
        position_row.set_title(_("Inserir Após"))
        position_row.set_subtitle(_("Escolha onde posicionar a imagem"))
        
        self.position_dropdown = Gtk.DropDown()
        self.position_dropdown.set_valign(Gtk.Align.CENTER)
        position_row.add_suffix(self.position_dropdown)
        self.position_group.add(position_row)
        
        self._update_position_list()

    def _update_position_list(self):
        """Update the position dropdown with current paragraphs"""
        options = [_("Início do documento")]
        
        for i, para in enumerate(self.project.paragraphs):
            from core.models import ParagraphType
            
            if para.type == ParagraphType.TITLE_1:
                text = f"📑 {para.content[:30]}"
            elif para.type == ParagraphType.TITLE_2:
                text = f"  📄 {para.content[:30]}"
            elif para.type == ParagraphType.IMAGE:
                text = f"🖼️ {_('Imagem')}"
            else:
                content_preview = para.content[:30] if para.content else _("(vazio)")
                text = f"  {content_preview}"
            
            if len(para.content) > 30:
                text += "..."
            
            options.append(text)
        
        string_list = Gtk.StringList()
        for option in options:
            string_list.append(option)
        
        self.position_dropdown.set_model(string_list)
        
        # Set default position
        if self.insert_after_index >= 0 and self.insert_after_index < len(options) - 1:
            self.position_dropdown.set_selected(self.insert_after_index + 1)
        else:
            self.position_dropdown.set_selected(0)

    def _on_choose_file(self, button):
        """Handle file chooser button click"""
        file_filter = Gtk.FileFilter()
        file_filter.set_name(_("Arquivos de Imagem"))
        file_filter.add_mime_type("image/png")
        file_filter.add_mime_type("image/jpeg")
        file_filter.add_mime_type("image/webp")
        file_filter.add_pattern("*.png")
        file_filter.add_pattern("*.jpg")
        file_filter.add_pattern("*.jpeg")
        file_filter.add_pattern("*.webp")
        
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Selecionar Imagem"))
        dialog.set_filters(filters)
        dialog.set_default_filter(file_filter)
        
        dialog.open(self, None, self._on_file_selected)

    def _on_file_selected(self, dialog, result):
        """Handle file selection"""
        try:
            file = dialog.open_finish(result)
            if file:
                file_path = file.get_path()
                self._load_image(file_path)
        except Exception as e:
            print(_("Erro ao selecionar arquivo: {}").format(e))

    def _load_image(self, file_path: str):
        """Load and display the selected image"""
        try:
            from PIL import Image
            import os
            
            # Store file info
            self.selected_file = Path(file_path)
            
            # Update file label
            self.file_label.set_text(self.selected_file.name)
            self.file_label.remove_css_class('dim-label')
            
            # Load image to get dimensions
            with Image.open(file_path) as img:
                self.original_size = img.size
                
                # Get file size
                file_size = os.path.getsize(file_path) / 1024  # KB
                
                # Update info label
                info_text = _("Tamanho: {} x {} pixels • {:.1f} KB").format(
                    self.original_size[0], 
                    self.original_size[1],
                    file_size
                )
                self.info_label.set_text(info_text)
            
            # Load preview
            texture = Gdk.Texture.new_from_filename(file_path)
            self.preview_image.set_paintable(texture)
            self.preview_image.set_size_request(400, 300)
            
            # Show preview and formatting options
            self.preview_box.set_visible(True)
            self.format_group.set_visible(True)
            self.position_group.set_visible(True)
            self.insert_button.set_sensitive(True)
            
        except Exception as e:
            print(_("Erro ao carregar imagem: {}").format(e))
            # Show error dialog
            error_dialog = Adw.MessageDialog.new(
                self,
                _("Erro ao Carregar Imagem"),
                _("Não foi possível carregar o arquivo de imagem selecionado.") + "\n\n" + str(e)
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()

    def _get_selected_alignment(self):
        """Get the selected alignment value"""
        for child in self.alignment_group.get_parent().observe_children():
            radio = child
            if hasattr(radio, 'alignment_value') and radio.get_active():
                return radio.alignment_value
        
        # Fallback: iterate differently
        alignment_box = self.alignment_group.get_parent()
        child = alignment_box.get_first_child()
        while child:
            if isinstance(child, Gtk.CheckButton) and child.get_active():
                if hasattr(child, 'alignment_value'):
                    return child.alignment_value
            child = child.get_next_sibling()
        
        return 'center'  # Default

    def _on_insert_clicked(self, button):
        """Handle insert/update button click"""
        try:
            # In edit mode, we can update without selecting a new file
            # In insert mode, we need a file selected
            if not self.edit_mode and (not self.selected_file or not self.original_size):
                return

            # Determine image file info
            if self.selected_file:
                # New image selected - copy to project directory
                images_dir = self.config.data_dir / 'images' / self.project.id
                images_dir.mkdir(parents=True, exist_ok=True)

                import shutil
                dest_filename = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{self.selected_file.name}"
                dest_path = images_dir / dest_filename
                shutil.copy2(self.selected_file, dest_path)

                img_filename = dest_filename
                img_path = str(dest_path)
                img_original_size = self.original_size
            elif self.edit_mode:
                # No new image - keep existing image
                existing_metadata = self.edit_paragraph.get_image_metadata()
                img_filename = existing_metadata.get('filename')
                img_path = existing_metadata.get('path')
                img_original_size = existing_metadata.get('original_size')
            else:
                return

            # Calculate display size based on width percentage
            width_percent = self.width_scale.get_value()
            display_width = int(img_original_size[0] * (width_percent / 100))
            aspect_ratio = img_original_size[1] / img_original_size[0]
            display_height = int(display_width * aspect_ratio)

            # Get selected alignment
            alignment = self._get_selected_alignment()

            # Get caption and alt text
            caption = self.caption_entry.get_text()
            alt_text = self.alt_entry.get_text()

            # Create image paragraph
            from core.models import Paragraph, ParagraphType
            image_para = Paragraph(ParagraphType.IMAGE)
            image_para.set_image_metadata(
                filename=img_filename,
                path=img_path,
                original_size=img_original_size,
                display_size=(display_width, display_height),
                alignment=alignment,
                caption=caption,
                alt_text=alt_text,
                width_percent=width_percent
            )

            if self.edit_mode:
                # Read new possition
                selected_index = self.position_dropdown.get_selected()

                self.emit('image-updated', {
                'paragraph': image_para,
                'original_paragraph': self.edit_paragraph,
                'position': selected_index         
                })
            else:
                # Get insert position
                selected_index = self.position_dropdown.get_selected()
                insert_position = selected_index  # 0 = beginning, 1 = after first para, etc.

                # Emit insert signal
                self.emit('image-added', {'paragraph': image_para, 'position': insert_position})

            self.destroy()

        except Exception as e:
            error_msg = _("Erro ao atualizar imagem") if self.edit_mode else _("Erro ao inserir imagem")
            print(f"{error_msg}: {e}")
            import traceback
            traceback.print_exc()

            error_dialog = Adw.MessageDialog.new(
                self,
                error_msg.title(),
                _("Não foi possível {} a imagem.").format(_("atualizar") if self.edit_mode else _("inserir")) + "\n\n" + str(e)
            )
            error_dialog.add_response("ok", _("OK"))
            error_dialog.present()

    def _load_existing_image(self):
        """Load existing image data when in edit mode"""
        if not self.edit_paragraph:
            return

        metadata = self.edit_paragraph.get_image_metadata()
        if not metadata:
            return

        try:
            from pathlib import Path
            
            # Set alignment
            alignment = metadata.get('alignment', 'center')
            alignment_box = self.alignment_group.get_parent()
            child = alignment_box.get_first_child()
            while child:
                if isinstance(child, Gtk.CheckButton) and hasattr(child, 'alignment_value'):
                    if child.alignment_value == alignment:
                        child.set_active(True)
                        break
                child = child.get_next_sibling()

            # Set caption
            caption = metadata.get('caption', '')
            if caption:
                self.caption_entry.set_text(caption)

            # Set alt text
            alt_text = metadata.get('alt_text', '')
            if alt_text:
                self.alt_entry.set_text(alt_text)
                
            # Set width percentage
            width_percent = metadata.get('width_percent', 80)
            self.width_scale.set_value(width_percent)

            # Try to load image
            img_path = Path(metadata.get('path', ''))
            if img_path.exists():
                self._load_image(str(img_path))
            else:
                # If image doesn't exist, shows label image name
                filename = metadata.get('filename', _('Desconhecido'))
                self.file_label.set_text(_("Arquivo faltando: {}").format(filename))
                self.file_label.add_css_class('error')
                self.info_label.set_text(_("Selecione o arquivo novamente para corrigir."))
                
                # Enable edit image
                self.format_group.set_visible(True)
                self.position_group.set_visible(True)

        except Exception as e:
            print(_("Erro ao carregar imagem existente: {}").format(e))
            import traceback
            traceback.print_exc()

class AiPdfDialog(Adw.Window):
    """Dialog for AI PDF Review"""
    __gtype_name__ = 'TacAiPdfDialog'

    def __init__(self, parent, ai_assistant, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Revisão de PDF por IA"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(600, 400)
        self.set_resizable(True)

        self.ai_assistant = ai_assistant
        self.selected_file_path = None

        self._create_ui()

    def _create_ui(self):
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.set_content(content_box)

        # Header
        header = Adw.HeaderBar()
        content_box.append(header)

        # Main Area
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        main_box.set_margin_top(20)
        main_box.set_margin_bottom(20)
        main_box.set_margin_start(20)
        main_box.set_margin_end(20)
        main_box.set_valign(Gtk.Align.CENTER)
        content_box.append(main_box)

        # Icon
        icon = Gtk.Image.new_from_icon_name("tac-x-office-document-symbolic")
        icon.set_pixel_size(64)
        main_box.append(icon)

        # Instructions
        label = Gtk.Label(
            label=_("Selecione um arquivo PDF para revisão.\n"
                    "A IA irá performar uma análise ortográfica, gramatical e semântica,\n" 
                    "respeitando a Portaria nº 2.664/2026 do CNPq.\n"
                    "(Modelos gratuitos podem ter limite de 10 mil caracteres)."),
            justify=Gtk.Justification.CENTER,
            wrap=True
        )
        main_box.append(label)

        # File Selection Group
        files_group = Adw.PreferencesGroup()
        main_box.append(files_group)

        self.file_row = Adw.ActionRow(title=_("Nenhum arquivo selecionado"))
        
        self.select_btn = Gtk.Button(label=_("Escolher PDF..."))
        self.select_btn.connect("clicked", self._on_choose_file)
        self.select_btn.set_valign(Gtk.Align.CENTER)
        
        self.file_row.add_suffix(self.select_btn)
        files_group.add(self.file_row)

        # Execute Button
        self.run_btn = Gtk.Button(label=_("Executar Análise"))
        self.run_btn.add_css_class("suggested-action")
        self.run_btn.add_css_class("pill")
        self.run_btn.set_halign(Gtk.Align.CENTER)
        self.run_btn.set_size_request(200, 50)
        self.run_btn.set_sensitive(False)
        self.run_btn.connect("clicked", self._on_run_clicked)
        main_box.append(self.run_btn)

        # Spinner (Loading)
        self.spinner = Gtk.Spinner()
        self.spinner.set_halign(Gtk.Align.CENTER)
        main_box.append(self.spinner)

        # Progress and cancel (visible only while running)
        self.status_label = Gtk.Label(justify=Gtk.Justification.CENTER, wrap=True)
        self.status_label.set_visible(False)
        main_box.append(self.status_label)

        self.cancel_btn = Gtk.Button(label=_("Cancelar"))
        self.cancel_btn.add_css_class("pill")
        self.cancel_btn.set_halign(Gtk.Align.CENTER)
        self.cancel_btn.set_visible(False)
        self.cancel_btn.connect("clicked", self._on_cancel_clicked)
        main_box.append(self.cancel_btn)

        self._job = None
        self.connect("close-request", self._on_close_request)

    def _set_running(self, running: bool) -> None:
        self.select_btn.set_sensitive(not running)
        self.run_btn.set_sensitive(not running)
        self.run_btn.set_label(
            _("Analisando (pode levar alguns minutos)") if running
            else _("Executar Análise")
        )
        self.status_label.set_visible(running)
        self.cancel_btn.set_visible(running)
        if running:
            self.spinner.start()
        else:
            self.spinner.stop()

    def _update_status(self) -> bool:
        """Refresh the progress text once per second while the job runs."""
        job = self._job
        if job is None or job.done or job.cancelled:
            return False

        def clock(seconds):
            return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"

        now = time.monotonic()
        text = {
            "reading": _("Lendo o PDF…"),
            "waiting": _("Texto enviado. Aguardando o modelo começar…"),
            "thinking": _("O modelo está analisando o texto…"),
            "receiving": _("Recebendo o relatório: {n} caracteres").format(n=job.chars),
            "overloaded": _("Modelo sobrecarregado. Tentando novamente em {s} s…").format(
                s=max(0, int(job.retry_at - now + 0.99))
            ),
        }[job.stage]
        if job.retrying:
            text = _("O modelo demorou demais; pedido refeito sem raciocínio.") + "\n" + text
        text += "\n" + _("Tempo decorrido: {t}").format(t=clock(now - job.started))
        if job.model:
            text += "\n" + _("Modelo: {m}").format(m=job.model)
        silence = now - job.last_signal
        if job.stage not in ("reading", "overloaded") and silence >= 30:
            text += "\n" + _("Sem sinal do servidor há {t}").format(t=clock(silence))
        self.status_label.set_text(text)
        return True

    def _on_cancel_clicked(self, btn):
        self.ai_assistant.cancel()
        self._job = None
        self._set_running(False)

    def _on_close_request(self, window):
        if self._job is not None:
            self.ai_assistant.cancel()
            self._job = None
        return False

    def _on_choose_file(self, btn):
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Selecionar PDF"))
        
        # Filter for PDF
        pdf_filter = Gtk.FileFilter()
        pdf_filter.set_name("PDF files")
        pdf_filter.add_pattern("*.pdf")
        
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(pdf_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(pdf_filter)

        dialog.open(self, None, self._on_file_open_finish)

    def _on_file_open_finish(self, dialog, result):
        try:
            file = dialog.open_finish(result)
            if file:
                self.selected_file_path = file.get_path()
                self.file_row.set_title(os.path.basename(self.selected_file_path))
                self.run_btn.set_sensitive(True)
        except Exception as e:
            print(f"Error selecting file: {e}")

    def _on_run_clicked(self, btn):
        if self.selected_file_path:
            # Call the method in core
            if self.ai_assistant.request_pdf_review(self.selected_file_path):
                self._job = self.ai_assistant.current_job
                self._set_running(True)
                self._update_status()
                GLib.timeout_add_seconds(1, self._update_status)


class AiResultDialog(Adw.Window):
    """Dialog to show AI Results text"""
    __gtype_name__ = 'TacAiResultDialog'

    def __init__(self, parent, result_text, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Resultados da Análise"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(900, 700)

        # Container Principal
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(box)
        
        # Header
        header = Adw.HeaderBar()
        box.append(header)

        # Scrolled Window (Importante: vexpand=True para ocupar a altura)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        box.append(scrolled)

        # Text View
        text_view = Gtk.TextView()
        text_view.set_editable(False)
        text_view.set_cursor_visible(False)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD)
        text_view.set_vexpand(True)
        text_view.set_hexpand(True)
        
        # Margins so the text doesn't stick to the edge
        text_view.set_margin_top(20)
        text_view.set_margin_bottom(20)
        text_view.set_margin_start(20)
        text_view.set_margin_end(20)
        
        # Sets the text
        buff = text_view.get_buffer()
        buff.set_text(result_text)
        
        scrolled.set_child(text_view)


class CloudSyncDialog(Adw.Window):
    """Dialog for Dropbox Cloud Synchronization"""

    __gtype_name__ = 'TacCloudSyncDialog'

    def __init__(self, parent, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Sincronização na Nuvem (Dropbox)"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(500, 500)
        self.set_resizable(False)
        
        self.parent_window = parent
        self.config = parent.config
        self.auth_flow = None
        
        # Estado inicial
        self.is_connected = False
        self._logout_dialog = None
        
        self._create_ui()
        self._check_existing_connection()

    def _create_ui(self):
        """Create the dialog UI"""
        # 1. Overlay for notifications
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay) 

        # 2. Box inside overlay
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        content_box.append(header_bar)

        # Main content area
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        main_box.set_margin_top(20)
        main_box.set_margin_bottom(20)
        main_box.set_margin_start(20)
        main_box.set_margin_end(20)
        content_box.append(main_box)

        # --- Section 1: Authentication / Login ---
        auth_group = Adw.PreferencesGroup()
        auth_group.set_title(_("Configuração de Acesso"))
        auth_group.set_description(_("Para conectar, siga os passos abaixo:"))
        main_box.append(auth_group)

        # Step 1: Open Browser
        self.step1_row = Adw.ActionRow()
        self.step1_row.set_title(_("1. Autorizar no Dropbox"))
        self.step1_row.set_subtitle(_("Clique para abrir o navegador e fazer login."))
        
        login_button = Gtk.Button()
        login_button.set_label(_("Abrir Navegador"))
        login_button.add_css_class("suggested-action")
        login_button.set_valign(Gtk.Align.CENTER)
        login_button.connect("clicked", self._on_open_browser_clicked)
        
        self.step1_row.add_suffix(login_button)
        auth_group.add(self.step1_row)

        # Step 2: Enter Code
        self.step2_row = Adw.ActionRow()
        self.step2_row.set_title(_("2. Inserir Código"))
        self.step2_row.set_subtitle(_("Cole o código gerado pelo Dropbox."))
        auth_group.add(self.step2_row)

        # Entry container
        entry_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        
        self.auth_code_entry = Gtk.Entry()
        self.auth_code_entry.set_placeholder_text(_("Ex: sl.Bz..."))
        self.auth_code_entry.set_hexpand(True)
        entry_box.append(self.auth_code_entry)

        self.connect_btn = Gtk.Button(label=_("Conectar"))
        self.connect_btn.add_css_class("suggested-action")
        self.connect_btn.connect("clicked", self._on_connect_clicked)
        entry_box.append(self.connect_btn)

        # Card wrapper for entry
        auth_card = Gtk.Frame()
        auth_card.add_css_class("card")
        auth_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        auth_inner.set_margin_start(12)
        auth_inner.set_margin_end(12)
        auth_inner.set_margin_top(12)
        auth_inner.set_margin_bottom(12)
        
        auth_inner.append(Gtk.Label(label=_("Cole o código de autorização aqui:"), xalign=0))
        auth_inner.append(entry_box)
        auth_card.set_child(auth_inner)
        
        main_box.append(auth_card)
        self.auth_card_widget = auth_card

        # Separator
        main_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        # --- Section 2: Sync Actions ---
        sync_group = Adw.PreferencesGroup()
        sync_group.set_title(_("Sincronização"))
        main_box.append(sync_group)

        self.sync_row = Adw.ActionRow()
        self.sync_row.set_title(_("Estado: Não conectado"))
        self.sync_row.set_subtitle(_("Última sincronização: Nunca"))
        
        # Status icon
        self.status_icon = Gtk.Image.new_from_icon_name("tac-dialog-warning-symbolic")
        self.sync_row.add_prefix(self.status_icon)
        
        sync_group.add(self.sync_row)

        # Interruptor da sincronização automática.
        # Fica desabilitado enquanto não houver conta vinculada, já que
        # sem token não há o que automatizar.
        self.auto_sync_row = Adw.SwitchRow()
        self.auto_sync_row.set_title(_("Sincronizar automaticamente"))
        self.auto_sync_row.set_subtitle(
            _("Ao abrir e ao fechar o aplicativo.")
        )
        self.auto_sync_row.set_active(self.config.get('dropbox_auto_sync', True))
        self.auto_sync_row.set_sensitive(False)
        self.auto_sync_row.connect("notify::active", self._on_auto_sync_toggled)
        sync_group.add(self.auto_sync_row)

        # Big Sync Button
        self.sync_button = Gtk.Button(label=_("Sincronizar Agora"))
        self.sync_button.set_icon_name("tac-emblem-synchronizing-symbolic")
        self.sync_button.add_css_class("pill")
        self.sync_button.set_size_request(-1, 50)
        self.sync_button.set_margin_top(10)
        self.sync_button.set_sensitive(False)
        self.sync_button.connect("clicked", self._on_sync_now_clicked)
        
        main_box.append(self.sync_button)
        
        # Logout button
        self.logout_button = Gtk.Button(label=_("Desconectar Conta"))
        self.logout_button.add_css_class("destructive-action")
        self.logout_button.add_css_class("tac-compact-destructive")
        self.logout_button.set_halign(Gtk.Align.CENTER)
        self.logout_button.set_margin_top(14)
        self.logout_button.set_visible(False)
        self.logout_button.connect("clicked", self._on_logout_clicked)
        main_box.append(self.logout_button)

    
    def _show_toast(self, message):
        """Helper to show toast in this dialog"""
        if hasattr(self, 'toast_overlay'):
            toast = Adw.Toast.new(message)
            self.toast_overlay.add_toast(toast)
        else:
            print(f"Toast (fallback): {message}")

    def _check_existing_connection(self):
        """Verifica se já existe um token salvo na config"""
        refresh_token = self.config.get('dropbox_refresh_token')
        
        if refresh_token:
            self.is_connected = True
            # O subtítulo é definido por _update_ui_state, que conhece o
            # estado da sincronização automática.
            self._update_ui_state(connected=True)

    def _update_ui_state(self, connected: bool):
        """Atualiza a UI baseada no estado de conexão"""
        if connected:
            self.sync_row.set_title(_("Estado: Conectado ao Dropbox"))
            self.status_icon.set_from_icon_name("tac-emblem-ok-symbolic")
            self.status_icon.add_css_class("success")
            
            self.sync_button.set_sensitive(True)
            self.sync_button.add_css_class("suggested-action")
            
            self.auth_code_entry.set_text(_("Conta vinculada."))
            self.auth_code_entry.set_sensitive(False)
            self.connect_btn.set_sensitive(False)
            
            self.logout_button.set_visible(True)

            self.auto_sync_row.set_sensitive(True)
            if self.config.get('dropbox_auto_sync', True):
                self.sync_row.set_subtitle(
                    _("Sincroniza sozinho ao abrir e ao fechar o app. "
                      "Use o botão abaixo para sincronizar agora.")
                )
            else:
                self.sync_row.set_subtitle(
                    _("Sincronização automática desligada. "
                      "Use o botão abaixo para sincronizar.")
                )
        else:
            self.sync_row.set_title(_("Estado: Não conectado"))
            self.status_icon.set_from_icon_name("tac-dialog-warning-symbolic")
            self.status_icon.remove_css_class("success")
            
            self.sync_button.set_sensitive(False)
            self.sync_button.remove_css_class("suggested-action")
            
            self.auth_code_entry.set_text("")
            self.auth_code_entry.set_sensitive(True)
            self.connect_btn.set_sensitive(True)
            
            self.logout_button.set_visible(False)

            self.auto_sync_row.set_sensitive(False)
            self.sync_row.set_subtitle(
                _("Vincule uma conta para sincronizar seus projetos "
                  "entre computadores.")
            )

    def _on_open_browser_clicked(self, btn):
        """Inicia o fluxo OAuth PKCE e abre o navegador"""
        if not DROPBOX_AVAILABLE:
            self._show_toast(_("Biblioteca 'dropbox' não instalada."))
            return

        # Verify if key was definied
        try:
            if not DROPBOX_APP_KEY or DROPBOX_APP_KEY == "YOUR_APP_KEY_HERE":
                self._show_toast(_("Erro: App Key não configurada."))
                return
        except NameError:
             self._show_toast(_("Erro: App Key não encontrada."))
             return

        try:
            # Import sob demanda: o SDK do Dropbox só é necessário aqui.
            from dropbox import DropboxOAuth2FlowNoRedirect

            self.auth_flow = DropboxOAuth2FlowNoRedirect(
                DROPBOX_APP_KEY,
                use_pkce=True,
                token_access_type='offline'
            )

            authorize_url = self.auth_flow.start()
            
            # Try open browser
            try:
                launcher = Gtk.UriLauncher.new(uri=authorize_url)
                launcher.launch(self, None, None)
            except AttributeError:
                webbrowser.open(authorize_url)
            
            self._show_toast(_("Navegador aberto. Autorize e copie o código."))
            self.auth_code_entry.grab_focus()

        except Exception as e:
            self._show_toast(_("Erro ao iniciar autenticação: {}").format(str(e)))
            print(f"Dropbox Auth Error: {e}")

    def _on_connect_clicked(self, btn):
        """Valida o código colado e obtém os tokens"""
        code = self.auth_code_entry.get_text().strip()
        
        if not code:
            self._show_toast(_("Por favor, cole o código de autorização."))
            return
            
        if not self.auth_flow:
            self._show_toast(_("Fluxo não iniciado. Clique em Abrir Navegador."))
            return

        btn.set_sensitive(False)
        btn.set_label(_("Verificando..."))

        # Execute in thread for prevent UI freeze
        threading.Thread(target=self._finish_auth_flow, args=(code, btn), daemon=True).start()

    def _finish_auth_flow(self, code, btn):
        """Finaliza a troca do código pelo token (Background Thread)"""
        try:
            oauth_result = self.auth_flow.finish(code)
            
            
            refresh_token = oauth_result.refresh_token
            
            GLib.idle_add(self._on_auth_success, btn, refresh_token)
            
        except Exception as e:
            print(f"Auth Finish Error: {e}")
            GLib.idle_add(self._on_auth_failure, btn, str(e))

    def _on_auth_success(self, btn, refresh_token):
        """Chamado na thread principal em caso de sucesso"""
        btn.set_label(_("Conectar"))
        
        # Save in user config
        self.config.set('dropbox_refresh_token', refresh_token)
        self.config.save()
        
        self.is_connected = True
        self._update_ui_state(connected=True)
        self._show_toast(_("Conectado com sucesso!"))
        
        self.auth_flow = None

    def _on_auth_failure(self, btn, error_message):
        """Chamado na thread principal em caso de erro"""
        btn.set_sensitive(True)
        btn.set_label(_("Conectar"))
        self._show_toast(_("Código inválido ou expirado."))

    def _on_auto_sync_toggled(self, row, _pspec):
        """Liga ou desliga a sincronização automática"""
        ativo = row.get_active()

        if ativo == self.config.get('dropbox_auto_sync', True):
            return  # nada mudou de fato

        self.config.set('dropbox_auto_sync', ativo)
        self.config.save()

        if self.is_connected:
            self._update_ui_state(connected=True)

        self._show_toast(
            _("Sincronização automática ativada.") if ativo
            else _("Sincronização automática desativada.")
        )

    def _on_logout_clicked(self, btn):
        """Pede confirmação antes de remover as credenciais"""
        self._logout_dialog = Adw.MessageDialog.new(
            self,
            _("Desvincular conta do Dropbox?"),
            _("A sincronização automática ao abrir e ao fechar o app será "
              "desativada. Seus projetos continuam salvos neste computador, "
              "e o que já foi enviado permanece na sua conta do Dropbox.")
        )
        self._logout_dialog.add_response("cancel", _("Cancelar"))
        self._logout_dialog.add_response("unlink", _("Desvincular"))
        self._logout_dialog.set_response_appearance(
            "unlink", Adw.ResponseAppearance.DESTRUCTIVE
        )
        self._logout_dialog.set_default_response("cancel")
        self._logout_dialog.set_close_response("cancel")
        self._logout_dialog.connect("response", self._on_logout_confirmed)
        self._logout_dialog.present()

    def _on_logout_confirmed(self, dialog, response):
        """Remove as credenciais salvas"""
        self._logout_dialog = None

        if response != "unlink":
            return

        self.config.set('dropbox_refresh_token', None)
        # Limpa o marcador da última sincronização. Sem isso, uma futura
        # revinculação compararia a data do banco com a de outra sessão.
        self.config.set('dropbox_last_sync_mtime', None)
        self.config.save()

        self.is_connected = False
        self._update_ui_state(connected=False)
        self._show_toast(_("Conta desconectada."))

    def _on_sync_now_clicked(self, btn):
        """Lógica de Sincronização"""
        if not self.is_connected:
            return

        refresh_token = self.config.get('dropbox_refresh_token')
        if not refresh_token:
            self._show_toast(_("Erro: Credenciais não encontradas."))
            return

        btn.set_sensitive(False)
        btn.set_label(_("Sincronizando..."))
        self.sync_row.set_subtitle(_("Sincronização em andamento..."))
        
        # Initiate sync thread
        threading.Thread(target=self._perform_sync, args=(refresh_token, btn), daemon=True).start()


    def _perform_sync(self, refresh_token, btn):
        """
        Executa a sincronização.

        A lógica vive em core/cloud_sync.py, para que a sincronização
        automática (ao abrir e ao fechar o app) use exatamente o mesmo
        caminho. sync_now não levanta exceção: devolve um dicionário com
        'ok' e 'message' já pronta para exibição.
        """
        from core.cloud_sync import sync_now

        resultado = sync_now(self.config, self.parent_window.project_manager)

        GLib.idle_add(
            self._on_sync_finished,
            btn,
            resultado['ok'],
            resultado['message']
        )

    def _on_sync_finished(self, btn, success, message):
        """Callback de finalização do sync"""
        btn.set_sensitive(True)
        btn.set_label(_("Sincronizar Agora"))
        
        if success:
            timestamp = datetime.now().strftime("%d/%m %H:%M")
            self.sync_row.set_subtitle(_("Última sincronização: {}").format(timestamp))
            self._show_toast(message)
            
            # Reload project list in main window
            if hasattr(self.parent_window, 'project_list'):
                self.parent_window.project_list.refresh_projects()

            if hasattr(self.parent_window, 'reload_current_project'):
                self.parent_window.reload_current_project()
                
            
        else:
            self.sync_row.set_subtitle(_("Erro na última sincronização"))
            self._show_toast(_("Erro: {}").format(message))

class ReferencesDialog(Adw.Window):
    """Dialog for managing bibliographic references"""

    __gtype_name__ = 'TacReferencesDialog'

    def __init__(self, parent, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Catálogo de Referências"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(600, 500)
        self.set_resizable(True)

        self.parent_window = parent
        self.project = parent.current_project
        self.project_manager = parent.project_manager

        # Ensure references list exists in metadata
        if 'references' not in self.project.metadata:
            self.project.metadata['references'] = []

        self._create_ui()
        self._refresh_list()

    def _create_ui(self):
        """Create the dialog UI"""
        # Toast Overlay for notifications
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        # Main content box
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        content_box.append(header_bar)

        # Content Scrolled Window
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content_box.append(scrolled)

        # Clamp (to center content and limit width)
        clamp = Adw.Clamp()
        clamp.set_maximum_size(800)
        clamp.set_margin_top(24)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)
        scrolled.set_child(clamp)

        # Main Box inside Clamp
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        clamp.set_child(main_box)

        # --- Section 1: Add New Reference ---
        add_group = Adw.PreferencesGroup()
        add_group.set_title(_("Adicionar Nova Referência"))
        add_group.set_description(_("Cadastre autores para citar rapidamente durante a escrita."))
        main_box.append(add_group)

        # Author Entry
        self.author_row = Adw.EntryRow()
        self.author_row.set_title(_("Autor(es)"))
        self.author_row.set_show_apply_button(False)
        self.author_row.add_prefix(Gtk.Image.new_from_icon_name("tac-avatar-default-symbolic"))
        # Using placeholder to teach format
        try:
             # GTK 4.10+
            self.author_row.set_placeholder_text(_("Ex: SOBRENOME"))
        except AttributeError:
            pass 
        add_group.add(self.author_row)

        # Year Entry
        self.year_row = Adw.EntryRow()
        self.year_row.set_title(_("Ano"))
        self.year_row.set_show_apply_button(False)
        self.year_row.add_prefix(Gtk.Image.new_from_icon_name("tac-x-office-calendar-symbolic"))
        try:
            self.year_row.set_placeholder_text("2024")
        except AttributeError:
            pass
        add_group.add(self.year_row)

        # Add Button
        add_btn = Gtk.Button(label=_("Adicionar ao Catálogo"))
        add_btn.add_css_class("suggested-action")
        add_btn.add_css_class("pill")
        add_btn.set_halign(Gtk.Align.END)
        add_btn.connect("clicked", self._on_add_clicked)
        
        # Helper box for button alignment
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        btn_box.set_halign(Gtk.Align.END)
        btn_box.append(add_btn)
        main_box.append(btn_box)

        # --- Section 2: List of References ---
        list_group = Adw.PreferencesGroup()
        list_group.set_title(_("Referências Cadastradas"))
        main_box.append(list_group)

        # ListBox to hold rows
        self.refs_listbox = Gtk.ListBox()
        self.refs_listbox.add_css_class("boxed-list")
        self.refs_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        
        # We put the listbox inside the group
        list_group.add(self.refs_listbox)
        
        # Placeholder for empty state
        self.empty_label = Gtk.Label(label=_("Nenhuma referência cadastrada."))
        self.empty_label.add_css_class("dim-label")
        self.empty_label.set_margin_top(12)
        self.empty_label.set_visible(False)
        main_box.append(self.empty_label)

    def _refresh_list(self):
        """Rebuild the list of references"""
        # Clear list
        child = self.refs_listbox.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.refs_listbox.remove(child)
            child = next_child

        refs = self.project.metadata.get('references', [])
        
        if not refs:
            self.refs_listbox.set_visible(False)
            self.empty_label.set_visible(True)
            return

        self.refs_listbox.set_visible(True)
        self.empty_label.set_visible(False)

        # Sort alphabetically by author
        sorted_refs = sorted(refs, key=lambda x: x.get('author', '').lower())

        for ref in sorted_refs:
            row = Adw.ActionRow()
            
            # Format: SOBRENOME, Nome (Year)
            title_text = f"{ref.get('author', 'Unknown')} ({ref.get('year', 'Nd')})"
            row.set_title(title_text)
            
            # Subtitle: Work title
            work_title = ref.get('title', '')
            if work_title:
                row.set_subtitle(work_title)

            # Delete Button
            del_btn = Gtk.Button()
            del_btn.set_icon_name("tac-user-trash-symbolic")
            del_btn.add_css_class("destructive-action")
            del_btn.add_css_class("tac-row-delete")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text(_("Remover referência"))
            del_btn.connect("clicked", lambda b, r=ref: self._on_delete_clicked(r))
            
            row.add_suffix(del_btn)
            self.refs_listbox.append(row)

    def _on_add_clicked(self, btn):
        """Handle adding a new reference"""
        author = self.author_row.get_text().strip().upper()
        year = self.year_row.get_text().strip()

        if not author:
            self._show_toast(_("O campo Autor é obrigatório."))
            return

        if not year:
            self._show_toast(_("O campo Ano é obrigatório."))
            return

        # Create reference object
        new_ref = {
            'id': str(uuid.uuid4()),
            'author': author,
            'year': year,
            'created_at': datetime.now().isoformat()
        }

        # Add to project metadata
        if 'references' not in self.project.metadata:
            self.project.metadata['references'] = []
            
        self.project.metadata['references'].append(new_ref)
        
        # Save project
        if self.project_manager.save_project(self.project):
            # Clear inputs
            self.author_row.set_text("")
            self.year_row.set_text("")
            
            # Refresh list
            self._refresh_list()
            self._show_toast(_("Referência adicionada com sucesso!"))
            
            # Focus back on author for rapid entry
            self.author_row.grab_focus()
        else:
            self._show_toast(_("Erro ao salvar projeto."))

    def _on_delete_clicked(self, ref_data):
        """Handle removing a reference"""
        refs = self.project.metadata.get('references', [])
        
        # Filter out the deleted item
        self.project.metadata['references'] = [r for r in refs if r['id'] != ref_data['id']]
        
        # Save and refresh
        if self.project_manager.save_project(self.project):
            self._refresh_list()
            self._show_toast(_("Referência removida."))
        else:
            self._show_toast(_("Erro ao salvar alterações."))

    def _show_toast(self, message):
        toast = Adw.Toast.new(message)
        self.toast_overlay.add_toast(toast)

class SupporterDialog(Adw.Window):
    """Dialog para ativação da Versão do Apoiador (Infinitepay)"""

    __gtype_name__ = 'TacSupporterDialog'

    def __init__(self, parent, config: Config, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Versão do Apoiador"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(500, 600)
        self.set_resizable(False)

        self.config = config
        self.parent_window = parent

        self._create_ui()

    def _create_ui(self):
        # Toast Overlay para notificações
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        # Caixa principal
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(box)

        # Header Bar
        header_bar = Adw.HeaderBar()
        box.append(header_bar)

        # Status Page 
        status_page = Adw.StatusPage()
        status_page.set_icon_name("tac-emblem-favorite-symbolic")
        status_page.set_title(_("Apoie o Tac Writer"))
        status_page.set_description(
            _("Apoie o Tac Writer e desbloqueie RECURSOS EXCLUSIVOS. "
              "Além de aproveitar funções adicionais você ajuda a manter o projeto vivo. "
              "Apoie no Infinitepay com uma colaboração única. \n"
              "ATENÇÃO: Chave de ativação será enviada por e-mail em até 1 dia útil.")
        )
        status_page.add_css_class("compact")
        
        # Container rolável para telas menores
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_child(status_page)
        box.append(scrolled)

        # Box para o conteúdo abaixo do StatusPage
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content_box.set_margin_start(32)
        content_box.set_margin_end(32)
        content_box.set_margin_bottom(32)
        status_page.set_child(content_box)

        # Botão do Infitnitepay
        catarse_btn = Gtk.Button(label=_("Apoiar no Infinitepay 💖"))
        catarse_btn.add_css_class("suggested-action")
        catarse_btn.add_css_class("pill")
        catarse_btn.set_size_request(-1, 45)
        catarse_btn.connect("clicked", self._on_catarse_clicked)
        content_box.append(catarse_btn)

        # Lista de Benefícios (Mockup visual)
        benefits_group = Adw.PreferencesGroup()
        benefits_group.set_title(_("Recursos Desbloqueados:"))
        
        benefits =[
            _("Metas e Estatísticas Avançadas"),
            _("Criação de Tabelas nativas"),
            _("Geração de Gráficos integrados"),
            _("Mapa Mental e Planner Guiado"),
            _("Criação de Mapa"),
            
        ]
        
        for benefit in benefits:
            row = Adw.ActionRow()
            row.set_title(benefit)
            row.add_prefix(Gtk.Image.new_from_icon_name("tac-object-select-symbolic"))
            benefits_group.add(row)
            
        content_box.append(benefits_group)

        # Área para inserir o código de ativação
        activation_group = Adw.PreferencesGroup()
        activation_group.set_title(_("Já é um apoiador?"))
        activation_group.set_description(_("Use o e-mail cadastrado no Infinitepay e o código recebido após o pagamento."))

        self.email_row = Adw.EntryRow()
        self.email_row.set_title(_("E-mail no Infinitepay"))
        self.email_row.set_input_purpose(Gtk.InputPurpose.EMAIL)
        activation_group.add(self.email_row)

        self.code_row = Adw.EntryRow()
        self.code_row.set_title(_("Código de Ativação"))
        self.code_row.set_show_apply_button(True)
        self.code_row.connect("apply", self._on_activate_clicked)
        activation_group.add(self.code_row)

        content_box.append(activation_group)

        self._update_ui_state()

    def _update_ui_state(self):
        """Muda a tela se o usuário já estiver ativado"""
        if self.config.get_is_supporter():
            self.email_row.set_text(_("ATIVADO"))
            self.email_row.set_sensitive(False)
            self.code_row.set_text(_("ATIVADO"))
            self.code_row.set_sensitive(False)

            # Mostra um toast agradecendo
            toast = Adw.Toast.new(_("Obrigado pelo seu apoio! 💖"))
            self.toast_overlay.add_toast(toast)

    def _on_catarse_clicked(self, btn):
        """Abre o navegador no link do seu Infinitepay"""
        url = "https://loja.infinitepay.io/narayan-lima/rts5410-tac-writer---versao-de-apoiador"
        try:
            launcher = Gtk.UriLauncher.new(uri=url)
            launcher.launch(self, None, None)
        except AttributeError:
            Gio.AppInfo.launch_default_for_uri(url, None)


    def _on_activate_clicked(self, entry_row):
        email = unicodedata.normalize('NFC', self.email_row.get_text()).strip()
        code  = entry_row.get_text().strip()

        if not email:
            self.email_row.add_css_class("error")
            toast = Adw.Toast.new(_("Informe o e-mail cadastrado no Infinitepay."))
            self.toast_overlay.add_toast(toast)
            return

        self.email_row.remove_css_class("error")
        entry_row.remove_css_class("error")

        if self.config.verify_supporter_code(email, code):   
            self.config.set_supporter_credentials(email, code) 
            self._update_ui_state()

            success_dialog = Adw.MessageDialog.new(
                self,
                _("Ativação Concluída!"),
                _("Muito obrigado por apoiar o Tac Writer! Todos os recursos extras foram desbloqueados para você.")
            )
            success_dialog.add_response("ok", _("Vamos escrever!"))
            success_dialog.present()

            if hasattr(self.parent_window, 'refresh_supporter_ui'):
                self.parent_window.refresh_supporter_ui()
        else:
            entry_row.add_css_class("error")
            toast = Adw.Toast.new(_("Código inválido. Verifique o e-mail e o código enviado."))
            self.toast_overlay.add_toast(toast)

class GoalsDialog(Adw.Window):
    """
    Dialog de Metas e Estatísticas Avançadas — exclusivo para Apoiadores.

    Aba 1 · Estatísticas: palavras, caracteres, parágrafos, dias consecutivos
            de uso e sessões Pomodoro concluídas.
    Aba 2 · Metas: cria metas por projeto (parágrafos ou palavras novas
            até uma data escolhida), acompanha progresso e exibe frases
            de incentivo.

    Persistência:
      - config.get('usage_dates', [])          → lista de datas ISO usadas
      - config.get('pomodoro_completed', 0)    → total de sessões work concluídas
      - config.get(f'goals_{project.id}', [])  → metas do projeto
      - config.get(f'deleted_goals_{project.id}', []) → ids de metas removidas
            (evita que uma importação "ressuscite" metas apagadas)
      - config.get(f'stats_history_{project.id}', {}) → snapshots diários

    Sincronização (Exportar/Importar):
      O arquivo exportado contém os dados de todos os projetos. A importação
      é uma MESCLA, nunca uma substituição cega — vale sempre o mais atual:
        · usage_dates          → união das datas
        · pomodoro_completed   → maior valor
        · metas                → por id; meta encerrada vence meta ativa,
                                 senão vence o 'updated_at' mais recente;
                                 ids removidos em qualquer máquina somem
        · stats_history        → por data; vence o 'updated_at' mais recente
    """

    SYNC_FORMAT  = 'tac-writer-goals'
    SYNC_VERSION = 1

    __gtype_name__ = 'TacGoalsDialog'

    def __init__(self, parent, project, config: Config, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Metas e Estatísticas"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(580, 720)
        self.set_resizable(True)

        self.project = project
        self.config = config
        self._selected_deadline = None   # objeto datetime.date escolhido no calendário

        self._create_ui()

    # =========================================================================
    # Estrutura principal
    # =========================================================================

    def _create_ui(self):
        # Toast overlay envolve tudo para notificações internas
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(content_box)

        # Header bar: o "X" da própria janela já fecha o dialog, então o
        # espaço do antigo botão "Fechar" vira Exportar/Importar, para
        # sincronizar metas e estatísticas entre computadores.
        header_bar = Adw.HeaderBar()

        sync_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sync_box.add_css_class('linked')

        export_btn = Gtk.Button(label=_("Exportar"))
        export_btn.set_tooltip_text(
            _("Salvar metas e estatísticas em um arquivo para levar a outro computador")
        )
        export_btn.connect('clicked', self._on_export_clicked)
        sync_box.append(export_btn)

        import_btn = Gtk.Button(label=_("Importar"))
        import_btn.set_tooltip_text(
            _("Mesclar metas e estatísticas de um arquivo exportado, mantendo sempre o mais atual")
        )
        import_btn.connect('clicked', self._on_import_clicked)
        sync_box.append(import_btn)

        header_bar.pack_start(sync_box)
        content_box.append(header_bar)

        # ViewStack com duas abas
        self.view_stack = Adw.ViewStack()
        self.view_stack.set_vexpand(True)

        # A aba de estatísticas fica dentro de um container fixo para poder
        # ser reconstruída após uma importação sem mudar a ordem das abas.
        self.stats_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stats_page = self._build_stats_page()
        self.stats_page.set_vexpand(True)
        self.stats_container.append(self.stats_page)
        self.view_stack.add_titled_with_icon(
            self.stats_container, 'stats', _("Estatísticas"), 'tac-office-chart-bar-symbolic'
        )

        goals_page = self._build_goals_page()
        self.view_stack.add_titled_with_icon(
            goals_page, 'goals', _("Metas"), 'tac-task-due-date-symbolic'
        )

        content_box.append(self.view_stack)

        # Barra de navegação inferior (substitui abas no topo)
        switcher_bar = Adw.ViewSwitcherBar()
        switcher_bar.set_stack(self.view_stack)
        switcher_bar.set_reveal(True)
        content_box.append(switcher_bar)

    # =========================================================================
    # Aba 1 — Estatísticas Avançadas
    # =========================================================================

    def _build_stats_page(self):
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)
        scrolled.set_child(box)

        # Coleta os dados
        stats            = self.project.get_statistics()
        total_words      = stats.get('total_words', 0)
        total_paragraphs = stats.get('total_paragraphs', 0)
        total_chars      = self._count_total_chars()
        consecutive_days = self._calc_consecutive_days()
        pomodoro_sessions= self.config.get('pomodoro_completed', 0)

        # ── Grupo: Progresso da Escrita ───────────────────────────
        writing_group = Adw.PreferencesGroup()
        writing_group.set_title(_("Progresso da Escrita"))
        writing_group.set_description(self.project.name)
        box.append(writing_group)

        self._add_stat_row(writing_group,
                           _("Total de Palavras"),
                           str(total_words),
                           'tac-format-text-plaintext-symbolic')
        self._add_stat_row(writing_group,
                           _("Total de Caracteres"),
                           str(total_chars),
                           'tac-list-remove-symbolic')
        self._add_stat_row(writing_group,
                           _("Total de Parágrafos"),
                           str(total_paragraphs),
                           'tac-format-justify-left-symbolic')

        # ── Grupo: Hábito de Escrita ──────────────────────────────
        habit_group = Adw.PreferencesGroup()
        habit_group.set_title(_("Hábito de Escrita"))
        box.append(habit_group)

        # Linha de dias consecutivos — com frase surpresa proporcional ao streak
        streak_row = Adw.ActionRow()
        streak_row.set_title(_("Dias Consecutivos no App"))
        try:
            streak_row.add_prefix(Gtk.Image.new_from_icon_name('tac-appointment-soon-symbolic'))
        except Exception:
            pass

        streak_val = Gtk.Label(label=str(consecutive_days))
        streak_val.add_css_class('title-2')
        streak_val.set_valign(Gtk.Align.CENTER)
        streak_row.add_suffix(streak_val)

        if consecutive_days >= 30:
            streak_sub = _("🏆 {} dias consecutivos! Disciplina de campeão — você é um exemplo!").format(consecutive_days)
        elif consecutive_days >= 14:
            streak_sub = _("🔥 Duas semanas seguidas! {} dias de dedicação real. Fantástico!").format(consecutive_days)
        elif consecutive_days >= 7:
            streak_sub = _("⭐ Uma semana inteira de escrita consistente. Continue assim!")
        elif consecutive_days >= 3:
            streak_sub = _("📈 {} dias seguidos — você está construindo um hábito forte!").format(consecutive_days)
        elif consecutive_days == 1:
            streak_sub = _("Hoje você abriu o app. Tente abri-lo amanhã também para começar sua sequência!")
        else:
            streak_sub = _("Abra o app e um projeto todos os dias para acompanhar sua sequência aqui.")

        streak_row.set_subtitle(streak_sub)
        habit_group.add(streak_row)

        # Linha de sessões Pomodoro
        pom_row = self._add_stat_row(habit_group,
                                     _("Sessões Pomodoro Concluídas"),
                                     str(pomodoro_sessions),
                                     'tac-alarm-symbolic')
        if pomodoro_sessions > 0:
            hours = round(pomodoro_sessions * 25 / 60, 1)
            pom_row.set_subtitle(
                _("Aproximadamente {} hora(s) de foco dedicadas à sua escrita.").format(hours)
            )
        else:
            pom_row.set_subtitle(_("Use o Temporizador Pomodoro durante a escrita para registrar aqui."))

        return scrolled

    def _add_stat_row(self, group, title, value, icon_name=None):
        """Cria e adiciona uma linha de estatística ao grupo."""
        row = Adw.ActionRow()
        row.set_title(title)
        if icon_name:
            try:
                row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
            except Exception:
                pass
        val_label = Gtk.Label(label=value)
        val_label.add_css_class('title-2')
        val_label.set_valign(Gtk.Align.CENTER)
        row.add_suffix(val_label)
        group.add(row)
        return row

    # =========================================================================
    # Aba 2 — Metas
    # =========================================================================

    def _build_goals_page(self):
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.goals_page_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.goals_page_box.set_margin_top(24)
        self.goals_page_box.set_margin_bottom(24)
        self.goals_page_box.set_margin_start(24)
        self.goals_page_box.set_margin_end(24)
        scrolled.set_child(self.goals_page_box)

        self._build_new_goal_section()
        self._build_goals_list_section()

        return scrolled

    # ── Formulário de nova meta ───────────────────────────────────

    def _build_new_goal_section(self):
        new_group = Adw.PreferencesGroup()
        new_group.set_title(_("Nova Meta"))
        new_group.set_description(
            _("A baseline é tirada agora — só novos itens escritos a partir de hoje contam.")
        )
        self.goals_page_box.append(new_group)

        # Métrica: parágrafos ou palavras
        self.metric_combo = Adw.ComboRow()
        self.metric_combo.set_title(_("Métrica"))
        self.metric_combo.set_model(Gtk.StringList.new([_("Parágrafos"), _("Palavras")]))
        new_group.add(self.metric_combo)

        # Quantidade alvo
        target_row = Adw.ActionRow()
        target_row.set_title(_("Quantidade Alvo"))
        target_row.set_subtitle(_("Quantos novos itens você quer escrever"))
        self.target_spin = Gtk.SpinButton.new_with_range(1, 99999, 1)
        self.target_spin.set_value(10)
        self.target_spin.set_valign(Gtk.Align.CENTER)
        self._apply_spin_button_icons(self.target_spin)
        target_row.add_suffix(self.target_spin)
        new_group.add(target_row)

        # Data limite (abre popover com Gtk.Calendar)
        self.deadline_row = Adw.ActionRow()
        self.deadline_row.set_title(_("Data Limite"))
        self.deadline_row.set_subtitle(_("Nenhuma data escolhida"))
        deadline_btn = Gtk.Button(label=_("Escolher Data"))
        deadline_btn.add_css_class('flat')
        deadline_btn.set_valign(Gtk.Align.CENTER)
        deadline_btn.connect('clicked', self._on_choose_deadline)
        self.deadline_row.add_suffix(deadline_btn)
        new_group.add(self.deadline_row)

        # Botão criar
        create_btn = Gtk.Button(label=_("✍️  Criar Meta"))
        create_btn.add_css_class('suggested-action')
        create_btn.add_css_class('pill')
        create_btn.set_halign(Gtk.Align.CENTER)
        create_btn.set_size_request(180, 42)
        create_btn.set_margin_top(4)
        create_btn.connect('clicked', self._on_create_goal)
        self.goals_page_box.append(create_btn)

    def _apply_spin_button_icons(self, spin_button):
        """
        Substitui os ícones internos do Gtk.SpinButton pelos ícones empacotados
        do Tac Writer.

        Por padrão o GTK cria os dois botões com 'value-decrease-symbolic' e
        'value-increase-symbolic', que vêm do tema de ícones do sistema. Em
        temas incompletos o botão fica em branco — foi o que aconteceu com o
        de diminuir. Os botões internos são filhos diretos do SpinButton e
        carregam as classes CSS 'down' e 'up'.
        """
        child = spin_button.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Button):
                if child.has_css_class('down'):
                    child.set_icon_name('tac-list-remove-symbolic')
                elif child.has_css_class('up'):
                    child.set_icon_name('tac-list-add-symbolic')
            child = child.get_next_sibling()

    # ── Lista de metas ────────────────────────────────────────────

    def _build_goals_list_section(self):
        """Cria o grupo e popula pela primeira vez."""
        self.goals_list_group = Adw.PreferencesGroup()
        self.goals_list_group.set_title(_("Metas do Projeto"))
        self.goals_page_box.append(self.goals_list_group)
        self._populate_goals_list()

    def _populate_goals_list(self):
        """Adiciona linhas de meta ao grupo existente."""
        goals = self.config.get(f'goals_{self.project.id}', [])

        if not goals:
            empty_row = Adw.ActionRow()
            empty_row.set_title(_("Nenhuma meta criada ainda"))
            empty_row.set_subtitle(_("Use o formulário acima para criar sua primeira meta."))
            self.goals_list_group.add(empty_row)
            return

        stats         = self.project.get_statistics()
        cur_paragraphs= stats.get('total_paragraphs', 0)
        cur_words     = stats.get('total_words', 0)

        from datetime import date
        today = date.today()

        for goal in reversed(goals):          # mais recente no topo
            self._add_goal_row(goal, cur_paragraphs, cur_words, today)

    def _refresh_goals_ui(self):
        """Remove e recria a seção de metas (após criar ou deletar)."""
        self.goals_page_box.remove(self.goals_list_group)
        self.goals_list_group = Adw.PreferencesGroup()
        self.goals_list_group.set_title(_("Metas do Projeto"))
        self.goals_page_box.append(self.goals_list_group)
        self._populate_goals_list()

    def _add_goal_row(self, goal, cur_paragraphs, cur_words, today):
        """Renderiza uma meta como ExpanderRow com barra de progresso."""
        from datetime import date

        metric   = goal['metric']
        target   = goal['target']
        deadline = date.fromisoformat(goal['deadline'])
        m_label  = _("parágrafos") if metric == 'paragraphs' else _("palavras")

        status = goal.get('status')

        if status in ('achieved', 'failed'):
            # Meta já encerrada: o resultado é definitivo e nunca é recalculado.
            progress = goal.get('final_progress', 0)
        else:
            # Só conta o que existia até a data limite — nunca a contagem de hoje.
            ref_date = min(today, deadline)
            progress = self._progress_at(goal, ref_date, cur_paragraphs, cur_words)
            if progress is None:
                progress = 0

            if today > deadline:
                # Prazo vencido: congela o veredito agora.
                status = 'achieved' if progress >= target else 'failed'
                self._freeze_goal(goal['id'], status, progress)
            elif progress >= target:
                # Alcançada dentro do prazo: congela a conquista para que
                # apagar parágrafos depois não a desfaça.
                status = 'achieved'
                self._freeze_goal(goal['id'], status, progress)

        pct         = min(1.0, progress / target) if target > 0 else 0.0
        is_achieved = (status == 'achieved')
        is_expired  = (status == 'failed') or ((today > deadline) and not is_achieved)

        # ── Header do ExpanderRow ─────────────────────────────────
        exp_row = Adw.ExpanderRow()
        exp_row.set_title(_("{} novos {}").format(target, m_label))

        deadline_str = deadline.strftime('%d/%m/%Y')
        remaining    = (deadline - today).days

        if is_achieved:
            exp_row.set_subtitle(_("✅ Meta alcançada! Prazo era {}").format(deadline_str))
        elif is_expired:
            exp_row.set_subtitle(_("⏰ Prazo encerrado em {}").format(deadline_str))
        elif remaining == 0:
            exp_row.set_subtitle(_("🔔 Prazo é hoje! ({})").format(deadline_str))
        elif remaining == 1:
            exp_row.set_subtitle(_("📅 Amanhã é o último dia — Prazo: {}").format(deadline_str))
        else:
            exp_row.set_subtitle(_("📅 {} dias restantes — Prazo: {}").format(remaining, deadline_str))

        # ── Conteúdo interno ──────────────────────────────────────
        inner_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        inner_box.set_margin_top(10)
        inner_box.set_margin_bottom(14)
        inner_box.set_margin_start(16)
        inner_box.set_margin_end(16)

        # Barra de progresso
        prog_bar = Gtk.ProgressBar()
        prog_bar.set_fraction(pct)
        prog_bar.set_show_text(True)
        prog_bar.set_text(
            "{} / {} {}  ({}%)".format(progress, target, m_label, int(pct * 100))
        )
        inner_box.append(prog_bar)

        # Frase de incentivo
        phrase = self._get_encouragement(is_achieved, is_expired, pct,
                                          progress, target, m_label)
        phrase_lbl = Gtk.Label(label=phrase)
        phrase_lbl.set_wrap(True)
        phrase_lbl.set_xalign(0)
        phrase_lbl.add_css_class('dim-label')
        inner_box.append(phrase_lbl)

        # Botão remover
        del_btn = Gtk.Button(label=_("Remover Meta"))
        del_btn.add_css_class('destructive-action')
        del_btn.add_css_class('flat')
        del_btn.set_halign(Gtk.Align.END)
        del_btn.set_margin_top(4)
        del_btn.connect('clicked', self._on_delete_goal, goal['id'])
        inner_box.append(del_btn)

        inner_row = Adw.ActionRow()
        inner_row.set_child(inner_box)
        exp_row.add_row(inner_row)

        self.goals_list_group.add(exp_row)

    def _progress_at(self, goal, ref_date, cur_paragraphs, cur_words):
        """
        Retorna o progresso da meta considerando apenas o que existia em ref_date.

        Se ref_date for hoje (ou depois), usa a contagem atual do projeto, que é
        a informação mais precisa disponível. Para datas passadas, consulta o
        histórico de snapshots gravado pelo main_window e usa a última medição
        feita até aquela data. Retorna None se não houver nenhum snapshot
        utilizável — nesse caso o chamador assume progresso zero.
        """
        from datetime import date

        metric   = goal['metric']
        baseline = (goal['baseline_paragraphs'] if metric == 'paragraphs'
                    else goal['baseline_words'])

        if ref_date >= date.today():
            current = cur_paragraphs if metric == 'paragraphs' else cur_words
            return max(0, current - baseline)

        history = self.config.get(f'stats_history_{self.project.id}', {}) or {}
        usable  = [d for d in history.keys() if d <= ref_date.isoformat()]
        if not usable:
            return None

        snap  = history[max(usable)] or {}
        value = snap.get('paragraphs' if metric == 'paragraphs' else 'words', 0)
        return max(0, value - baseline)

    def _freeze_goal(self, goal_id, status, final_progress):
        """
        Persiste o resultado definitivo de uma meta no config.

        A partir daí a meta vira somente-leitura: nenhuma escrita posterior,
        de nenhuma outra meta, altera o que ela mostra.
        """
        goals   = self.config.get(f'goals_{self.project.id}', [])
        changed = False

        for g in goals:
            if g.get('id') == goal_id and g.get('status') != status:
                g['status']         = status
                g['final_progress'] = final_progress
                g['updated_at']     = self._now_stamp()
                changed = True
                break

        if changed:
            self.config.set(f'goals_{self.project.id}', goals)
            self.config.save()

    def _get_encouragement(self, is_achieved, is_expired, pct,
                            progress, target, m_label):
        """Retorna uma frase de incentivo adequada ao estado da meta."""
        if is_achieved:
            options = [
                _("Parabéns pela conquista! O foco é um fator determinante "
                  "para a conclusão de um trabalho."),
                _("Incrível! Você provou para si mesmo que é capaz. "
                  "A constância é a chave do sucesso acadêmico."),
                _("Meta cumprida! Cada parágrafo escrito é um passo a mais "
                  "em direção à sua obra finalizada."),
            ]

        elif is_expired:
            if pct >= 0.5:
                options = [
                    _("Apesar de não ter concluído a meta, você escreveu {} de {} {}. "
                      "Não desanime — o progresso real não tem prazo!").format(
                        progress, target, m_label),
                    _("Você chegou a {} de {} {}. Crie uma nova meta e supere este marco!").format(
                        progress, target, m_label),
                ]
            else:
                options = [
                    _("Apesar do prazo, {} {} escritos já conta! "
                      "Tente uma meta menor e vá aumentando gradualmente.").format(
                        progress, m_label),
                    _("Recomeçar faz parte do processo. "
                      "Defina uma nova meta e encontre o ritmo que funciona para você."),
                ]

        elif pct >= 0.75:
            options = [
                _("Você está quase lá! Faltam apenas {} {} para alcançar a meta. "
                  "Não pare agora!").format(target - progress, m_label),
                _("Impressionante ritmo! {} de {} {} concluídos. "
                  "A reta final é a mais especial.").format(progress, target, m_label),
            ]

        elif pct >= 0.4:
            options = [
                _("Bom andamento! Você já está a {}% da meta. "
                  "Siga escrevendo!").format(int(pct * 100)),
                _("Cada sessão conta. Você já tem {} {} — continue!").format(
                    progress, m_label),
            ]

        else:
            options = [
                _("Todo começo é um ato de coragem. "
                  "Você já escreveu {} {}. Continue!").format(progress, m_label),
                _("A escrita acadêmica é uma maratona, não uma corrida. "
                  "Vá no seu ritmo e não desista."),
            ]

        return random.choice(options)

    # =========================================================================
    # Popover do Calendário
    # =========================================================================

    def _on_choose_deadline(self, btn):
        """Abre um popover com Gtk.Calendar para o usuário escolher a data."""
        popover = Gtk.Popover()
        popover.set_parent(btn)
        popover.set_autohide(True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        calendar = Gtk.Calendar()

        # Pré-seleciona a data já escolhida (se houver)
        if self._selected_deadline:
            gdt = GLib.DateTime.new_local(
                self._selected_deadline.year,
                self._selected_deadline.month,
                self._selected_deadline.day,
                0, 0, 0.0
            )
            calendar.select_day(gdt)

        box.append(calendar)

        confirm_btn = Gtk.Button(label=_("Confirmar Data"))
        confirm_btn.add_css_class('suggested-action')
        confirm_btn.connect('clicked', self._on_deadline_confirmed, calendar, popover)
        box.append(confirm_btn)

        popover.set_child(box)
        popover.popup()

    def _on_deadline_confirmed(self, btn, calendar, popover):
        """Lê a data do calendário e atualiza a linha de prazo."""
        gdt = calendar.get_date()
        from datetime import date
        self._selected_deadline = date(
            gdt.get_year(), gdt.get_month(), gdt.get_day_of_month()
        )
        self.deadline_row.set_subtitle(self._selected_deadline.strftime('%d/%m/%Y'))
        popover.popdown()

    # =========================================================================
    # CRUD das Metas
    # =========================================================================

    def _on_create_goal(self, btn):
        """Valida e persiste uma nova meta no config."""
        from datetime import date

        if not self._selected_deadline:
            self._show_toast(_("Escolha uma data limite para a meta."))
            return

        today = date.today()
        if self._selected_deadline <= today:
            self._show_toast(_("A data limite deve ser uma data futura."))
            return

        stats      = self.project.get_statistics()
        metric_idx = self.metric_combo.get_selected()
        metric     = 'paragraphs' if metric_idx == 0 else 'words'
        target     = int(self.target_spin.get_value())

        goal = {
            'id':                   str(uuid.uuid4())[:8],
            'metric':               metric,
            'target':               target,
            'deadline':             self._selected_deadline.isoformat(),
            'created_at':           today.isoformat(),
            'baseline_paragraphs':  stats.get('total_paragraphs', 0),
            'baseline_words':       stats.get('total_words', 0),
            'status':               'active',   # 'active' | 'achieved' | 'failed'
            'final_progress':       0,
            'updated_at':           self._now_stamp(),
        }

        goals = self.config.get(f'goals_{self.project.id}', [])
        goals.append(goal)
        self.config.set(f'goals_{self.project.id}', goals)
        self.config.save()

        # Resetar formulário
        self._selected_deadline = None
        self.deadline_row.set_subtitle(_("Nenhuma data escolhida"))
        self.target_spin.set_value(10)
        self.metric_combo.set_selected(0)

        self._show_toast(_("Meta criada com sucesso! Boa escrita! ✍️"))
        self._refresh_goals_ui()

    def _on_delete_goal(self, btn, goal_id):
        """Remove a meta pelo id e atualiza a lista."""
        goals = self.config.get(f'goals_{self.project.id}', [])
        goals = [g for g in goals if g['id'] != goal_id]
        self.config.set(f'goals_{self.project.id}', goals)

        # Marca o id como removido para que uma importação vinda de outro
        # computador (onde a meta ainda existe) não a traga de volta.
        deleted_key = f'deleted_goals_{self.project.id}'
        deleted = list(self.config.get(deleted_key, []) or [])
        if goal_id not in deleted:
            deleted.append(goal_id)
        self.config.set(deleted_key, deleted[-500:])

        self.config.save()
        self._refresh_goals_ui()
        self._show_toast(_("Meta removida."))

    # =========================================================================
    # Sincronização — Exportar / Importar
    # =========================================================================

    def _json_file_filters(self):
        json_filter = Gtk.FileFilter()
        json_filter.set_name(_("Metas do Tac Writer (*.json)"))
        json_filter.add_pattern("*.json")
        json_filter.add_mime_type("application/json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        return filters, json_filter

    # ── Exportar ──────────────────────────────────────────────────

    def _on_export_clicked(self, btn):
        filters, default_filter = self._json_file_filters()
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Exportar Metas e Estatísticas"))
        dialog.set_filters(filters)
        dialog.set_default_filter(default_filter)
        dialog.set_initial_name(
            "tac-writer-metas-{}.json".format(datetime.now().strftime('%Y%m%d-%H%M'))
        )
        dialog.save(self, None, self._on_export_finish)

    def _on_export_finish(self, dialog, result):
        try:
            file = dialog.save_finish(result)
        except GLib.Error:
            return  # usuário cancelou
        if not file or not file.get_path():
            return

        path = file.get_path()
        if not path.lower().endswith('.json'):
            path += '.json'

        try:
            payload = self._collect_sync_payload()
            tmp_path = path + '.tmp'
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, path)
        except Exception as e:
            print(f"Erro ao exportar metas: {e}")
            self._show_toast(_("Não foi possível exportar: {}").format(e))
            return

        n_goals = sum(len(p.get('goals', [])) for p in payload['projects'].values())
        self._show_toast(
            _("Exportado: {} meta(s) de {} projeto(s).").format(n_goals, len(payload['projects']))
        )

    def _collect_sync_payload(self):
        """Monta o dicionário exportado com os dados de TODOS os projetos."""
        raw = getattr(self.config, '_config', {}) or {}

        project_ids = set()
        for key in raw.keys():
            for prefix in ('deleted_goals_', 'stats_history_', 'goals_'):
                if key.startswith(prefix):
                    project_ids.add(key[len(prefix):])
                    break
        project_ids.add(self.project.id)

        projects = {}
        for pid in sorted(project_ids):
            goals   = self.config.get(f'goals_{pid}', []) or []
            deleted = self.config.get(f'deleted_goals_{pid}', []) or []
            history = self.config.get(f'stats_history_{pid}', {}) or {}
            if not (goals or deleted or history):
                continue
            entry = {
                'goals':         goals,
                'deleted_goals': deleted,
                'stats_history': history,
            }
            if pid == self.project.id:
                entry['name'] = self.project.name
            projects[pid] = entry

        return {
            'format':             self.SYNC_FORMAT,
            'version':            self.SYNC_VERSION,
            'exported_at':        self._now_stamp(),
            'usage_dates':        self.config.get('usage_dates', []) or [],
            'pomodoro_completed': int(self.config.get('pomodoro_completed', 0) or 0),
            'projects':           projects,
        }

    # ── Importar ──────────────────────────────────────────────────

    def _on_import_clicked(self, btn):
        filters, default_filter = self._json_file_filters()
        dialog = Gtk.FileDialog()
        dialog.set_title(_("Importar Metas e Estatísticas"))
        dialog.set_filters(filters)
        dialog.set_default_filter(default_filter)
        dialog.open(self, None, self._on_import_finish)

    def _on_import_finish(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return  # usuário cancelou
        if not file or not file.get_path():
            return

        try:
            with open(file.get_path(), 'r', encoding='utf-8') as f:
                payload = json.load(f)
        except Exception as e:
            print(f"Erro ao ler arquivo de metas: {e}")
            self._show_toast(_("Arquivo inválido ou corrompido."))
            return

        if (not isinstance(payload, dict)
                or payload.get('format') != self.SYNC_FORMAT
                or not isinstance(payload.get('projects', {}), dict)):
            self._show_toast(_("Este arquivo não é uma exportação de metas do Tac Writer."))
            return

        if int(payload.get('version', 0) or 0) > self.SYNC_VERSION:
            self._show_toast(_("Arquivo gerado por uma versão mais nova do Tac Writer. Atualize o app."))
            return

        try:
            summary = self._merge_sync_payload(payload)
        except Exception as e:
            print(f"Erro ao mesclar metas: {e}")
            self._show_toast(_("Não foi possível importar: {}").format(e))
            return

        self._refresh_goals_ui()
        self._refresh_stats_ui()

        added, updated, removed = summary
        if added or updated or removed:
            self._show_toast(
                _("Importado: {} nova(s), {} atualizada(s), {} removida(s).").format(
                    added, updated, removed)
            )
        else:
            self._show_toast(_("Tudo já estava atualizado."))

    def _merge_sync_payload(self, payload):
        """
        Mescla o conteúdo importado com o config local, ficando sempre com o
        dado mais atual. Retorna (metas_novas, metas_atualizadas, metas_removidas).
        """
        # Dias de uso: união (os dois computadores contam para a sequência)
        local_dates    = self.config.get('usage_dates', []) or []
        incoming_dates = payload.get('usage_dates', []) or []
        merged_dates = set()
        for d in list(local_dates) + list(incoming_dates):
            if isinstance(d, str) and self._is_iso_date(d):
                merged_dates.add(d)
        self.config.set('usage_dates', sorted(merged_dates)[-365:])

        # Pomodoro: o maior contador é o mais atual
        try:
            incoming_pom = int(payload.get('pomodoro_completed', 0) or 0)
        except (TypeError, ValueError):
            incoming_pom = 0
        local_pom = int(self.config.get('pomodoro_completed', 0) or 0)
        self.config.set('pomodoro_completed', max(local_pom, incoming_pom))

        projects = payload.get('projects', {}) or {}

        # Se o projeto atual não aparece pelo id, mas há um único projeto
        # exportado com o mesmo nome, trata-o como o mesmo projeto.
        if self.project.id not in projects:
            same_name = [pid for pid, p in projects.items()
                         if isinstance(p, dict) and p.get('name') == self.project.name]
            if len(same_name) == 1:
                projects = dict(projects)
                projects[self.project.id] = projects.pop(same_name[0])

        added = updated = removed = 0
        for pid, pdata in projects.items():
            if not isinstance(pid, str) or not isinstance(pdata, dict):
                continue
            a, u, r = self._merge_project(pid, pdata)
            added += a
            updated += u
            removed += r

        self.config.save()
        return added, updated, removed

    def _merge_project(self, pid, pdata):
        """Mescla metas, remoções e histórico de um projeto."""
        # ── Remoções (união) ──
        local_deleted    = self.config.get(f'deleted_goals_{pid}', []) or []
        incoming_deleted = pdata.get('deleted_goals', []) or []
        deleted = list(dict.fromkeys(
            [d for d in list(local_deleted) + list(incoming_deleted) if isinstance(d, str)]
        ))[-500:]
        deleted_set = set(deleted)

        # ── Metas ──
        local_goals    = [g for g in (self.config.get(f'goals_{pid}', []) or [])
                          if self._is_valid_goal(g)]
        incoming_goals = [g for g in (pdata.get('goals', []) or [])
                          if self._is_valid_goal(g)]

        removed = sum(1 for g in local_goals if g['id'] in deleted_set)

        merged = {}
        order  = []
        for g in local_goals:
            if g['id'] in deleted_set or g['id'] in merged:
                continue
            merged[g['id']] = g
            order.append(g['id'])

        added = updated = 0
        for g in incoming_goals:
            gid = g['id']
            if gid in deleted_set:
                continue
            current = merged.get(gid)
            if current is None:
                merged[gid] = dict(g)
                order.append(gid)
                added += 1
            elif self._goal_is_newer(g, current):
                merged[gid] = dict(g)
                updated += 1

        # Ordem cronológica de criação (a lista exibe a mais recente no topo)
        goals = [merged[gid] for gid in order]
        goals.sort(key=lambda g: g.get('created_at', ''))

        if goals or self.config.get(f'goals_{pid}') is not None:
            self.config.set(f'goals_{pid}', goals)
        if deleted:
            self.config.set(f'deleted_goals_{pid}', deleted)

        # ── Histórico de estatísticas (por data) ──
        local_hist    = dict(self.config.get(f'stats_history_{pid}', {}) or {})
        incoming_hist = pdata.get('stats_history', {}) or {}
        if isinstance(incoming_hist, dict) and incoming_hist:
            for day, snap in incoming_hist.items():
                if not (isinstance(day, str) and self._is_iso_date(day)
                        and isinstance(snap, dict)):
                    continue
                cur = local_hist.get(day)
                if (not isinstance(cur, dict)
                        or str(snap.get('updated_at', '')) > str(cur.get('updated_at', ''))):
                    local_hist[day] = snap
            if len(local_hist) > 365:
                for old in sorted(local_hist.keys())[:-365]:
                    del local_hist[old]
            self.config.set(f'stats_history_{pid}', local_hist)

        return added, updated, removed

    @staticmethod
    def _goal_is_newer(candidate, current):
        """
        Decide se 'candidate' deve substituir 'current' (mesmo id).
        Uma meta encerrada (alcançada/vencida) sempre vence a versão ainda
        ativa; entre versões do mesmo tipo, vence o 'updated_at' mais recente.
        """
        def closed(g):
            return 1 if g.get('status') in ('achieved', 'failed') else 0

        if closed(candidate) != closed(current):
            return closed(candidate) > closed(current)
        return str(candidate.get('updated_at', '')) > str(current.get('updated_at', ''))

    @classmethod
    def _is_valid_goal(cls, g):
        if not isinstance(g, dict):
            return False
        try:
            return (isinstance(g.get('id'), str) and g['id']
                    and g.get('metric') in ('paragraphs', 'words')
                    and int(g.get('target', 0)) > 0
                    and cls._is_iso_date(g.get('deadline', ''))
                    and isinstance(g.get('baseline_paragraphs', 0), int)
                    and isinstance(g.get('baseline_words', 0), int))
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _is_iso_date(value):
        from datetime import date
        try:
            date.fromisoformat(value)
            return True
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _now_stamp():
        """Carimbo UTC comparável como texto entre computadores."""
        from datetime import timezone
        return datetime.now(timezone.utc).isoformat(timespec='seconds')

    def _refresh_stats_ui(self):
        """Reconstrói a aba de estatísticas (após importar)."""
        self.stats_container.remove(self.stats_page)
        self.stats_page = self._build_stats_page()
        self.stats_page.set_vexpand(True)
        self.stats_container.append(self.stats_page)

    # =========================================================================
    # Helpers
    # =========================================================================

    def _count_total_chars(self):
        """Conta todos os caracteres do conteúdo do projeto."""
        total = 0
        for para in self.project.paragraphs:
            if hasattr(para, 'content') and para.content:
                total += len(para.content)
        return total

    def _calc_consecutive_days(self):
        """
        Calcula quantos dias consecutivos (até hoje) o usuário abriu o app.
        Lê a lista 'usage_dates' do config — será populada pela Alteração 2
        em main_window.py.
        """
        from datetime import date, timedelta
        raw = self.config.get('usage_dates', [])
        if not raw:
            return 0
        try:
            dates = set(date.fromisoformat(d) for d in raw)
        except (ValueError, TypeError):
            return 0

        today  = date.today()
        streak = 0
        check  = today
        while check in dates:
            streak += 1
            check  -= timedelta(days=1)
        return streak

    def _show_toast(self, message):
        """Exibe uma notificação toast dentro do dialog."""
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self.toast_overlay.add_toast(toast)

class TableDialog(Adw.Window):
    """Dialog for creating and editing tables (Premium)"""

    __gtype_name__ = 'TacTableDialog'

    __gsignals__ = {
        'table-added': (GObject.SIGNAL_RUN_FIRST, None, (object, int)),
        'table-updated': (GObject.SIGNAL_RUN_FIRST, None, (object, object)),
    }

    def __init__(self, parent, project, insert_after_index: int = -1, edit_paragraph=None, **kwargs):
        super().__init__(**kwargs)

        self.edit_mode = edit_paragraph is not None
        self.edit_paragraph = edit_paragraph
        self.project = project
        self.insert_after_index = insert_after_index

        self.set_title(_("Editar Tabela") if self.edit_mode else _("Inserir Tabela"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(700, 500)
        self.set_resizable(True)

        # Dados iniciais
        self.rows = 3
        self.cols = 3
        self.table_data =[]
        self.caption = ""
        self.has_header = True

        self.entries =[]  # Para guardar as referências dos Gtk.Entry

        if self.edit_mode and hasattr(self.edit_paragraph, 'metadata'):
            meta = self.edit_paragraph.metadata.get('table_data', {})
            self.rows = meta.get('rows', 3)
            self.cols = meta.get('cols', 3)
            self.table_data = meta.get('data',[])
            self.caption = meta.get('caption', '')
            self.has_header = meta.get('has_header', True)

        self._create_ui()
        self._build_grid()

    def _create_ui(self):
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        cancel_button = Gtk.Button(label=_("Cancelar"))
        cancel_button.connect('clicked', lambda b: self.destroy())
        header_bar.pack_start(cancel_button)

        save_button = Gtk.Button(label=_("Atualizar") if self.edit_mode else _("Inserir"))
        save_button.add_css_class('suggested-action')
        save_button.connect('clicked', self._on_save_clicked)
        header_bar.pack_end(save_button)
        content_box.append(header_bar)

        # Controls (Linhas, Colunas, Legenda)
        controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        controls_box.set_margin_top(12)
        controls_box.set_margin_bottom(12)
        controls_box.set_margin_start(16)
        controls_box.set_margin_end(16)
        content_box.append(controls_box)

        # Spinners
        controls_box.append(Gtk.Label(label=_("Linhas:")))
        self.spin_rows = Gtk.SpinButton.new_with_range(1, 20, 1)
        self.spin_rows.set_value(self.rows)
        self.spin_rows.connect("value-changed", self._on_dimensions_changed)
        controls_box.append(self.spin_rows)

        controls_box.append(Gtk.Label(label=_("Colunas:"), margin_start=12))
        self.spin_cols = Gtk.SpinButton.new_with_range(1, 10, 1)
        self.spin_cols.set_value(self.cols)
        self.spin_cols.connect("value-changed", self._on_dimensions_changed)
        controls_box.append(self.spin_cols)

        # Header Checkbox
        self.check_header = Gtk.CheckButton(label=_("Primeira linha é cabeçalho"))
        self.check_header.set_active(self.has_header)
        self.check_header.set_margin_start(12)
        controls_box.append(self.check_header)

        # Legenda
        cap_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        cap_box.set_margin_start(16)
        cap_box.set_margin_end(16)
        cap_box.set_margin_bottom(12)
        cap_box.append(Gtk.Label(label=_("Legenda:")))
        self.entry_caption = Gtk.Entry(hexpand=True)
        self.entry_caption.set_text(self.caption)
        self.entry_caption.set_placeholder_text(_("Ex: Tabela 1 - Resultados da pesquisa..."))
        cap_box.append(self.entry_caption)
        content_box.append(cap_box)

        # Scrollable Grid Area
        scrolled = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_margin_start(16)
        scrolled.set_margin_end(16)
        scrolled.set_margin_bottom(16)

        # Usamos um Viewport para permitir rolagem de um grid grande
        viewport = Gtk.Viewport()
        self.grid = Gtk.Grid()
        self.grid.set_row_spacing(4)
        self.grid.set_column_spacing(4)
        self.grid.set_halign(Gtk.Align.CENTER)
        
        viewport.set_child(self.grid)
        scrolled.set_child(viewport)
        content_box.append(scrolled)

    def _on_dimensions_changed(self, spin):
        """Reconstrói a grade se as dimensões mudarem preservando os dados possíveis"""
        # Salva o estado atual antes de mudar a grade
        self._extract_current_data()
        self.rows = int(self.spin_rows.get_value())
        self.cols = int(self.spin_cols.get_value())
        self._build_grid()

    def _extract_current_data(self):
        """Puxa os dados atuais dos campos Gtk.Entry para a memória"""
        new_data =[]
        for r, row_entries in enumerate(self.entries):
            row_data =[]
            for c, entry in enumerate(row_entries):
                row_data.append(entry.get_text())
            new_data.append(row_data)
        self.table_data = new_data

    def _build_grid(self):
        """Constrói a grade de campos de texto"""
        # Limpar grid
        child = self.grid.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.grid.remove(child)
            child = next_child

        self.entries =[]
        for r in range(self.rows):
            row_entries =[]
            for c in range(self.cols):
                entry = Gtk.Entry()
                entry.set_width_chars(15)
                
                # Destaca a primeira linha se for cabeçalho
                if r == 0 and self.check_header.get_active():
                    entry.add_css_class("heading")

                # Preencher com dados existentes (se houver)
                if r < len(self.table_data) and c < len(self.table_data[r]):
                    entry.set_text(self.table_data[r][c])

                self.grid.attach(entry, c, r, 1, 1)
                row_entries.append(entry)
            self.entries.append(row_entries)

    def _on_save_clicked(self, btn):
        """Salva a tabela no documento"""
        self._extract_current_data()
        
        from core.models import Paragraph, ParagraphType
        
        meta = {
            'rows': self.rows,
            'cols': self.cols,
            'data': self.table_data,
            'caption': self.entry_caption.get_text().strip(),
            'has_header': self.check_header.get_active()
        }

        if self.edit_mode:
            new_para = Paragraph(ParagraphType.TABLE)
            new_para.formatting = {'table_data': meta}
            new_para.content = f"[Tabela: {meta['caption']}]"
            
            self.emit('table-updated', new_para, self.edit_paragraph)
        else:
            new_para = Paragraph(ParagraphType.TABLE)
            new_para.formatting = {'table_data': meta}
            new_para.content = f"[Tabela: {meta['caption']}]"
            
            self.emit('table-added', new_para, self.insert_after_index)

        self.destroy()

class ChartDialog(Adw.Window):
    """Dialog for creating and editing charts (Premium)"""

    __gtype_name__ = 'TacChartDialog'

    __gsignals__ = {
        'chart-added': (GObject.SIGNAL_RUN_FIRST, None, (object, int)),
        'chart-updated': (GObject.SIGNAL_RUN_FIRST, None, (object, object)),
    }

    def __init__(self, parent, project, insert_after_index: int = -1, edit_paragraph=None, **kwargs):
        super().__init__(**kwargs)

        self.edit_mode = edit_paragraph is not None
        self.edit_paragraph = edit_paragraph
        self.project = project
        self.insert_after_index = insert_after_index
        self.config = parent.config

        self.set_title(_("Editar Gráfico") if self.edit_mode else _("Inserir Gráfico"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(600, 500)
        self.set_resizable(True)

        # Paletas de cores disponíveis: (nome, cor_primária, lista_pizza)
        self.PALETTES = [
            (_("TAC (Padrão)"),     '#3584e4', ['#3584e4','#e5a50a','#e01b24','#2ec27e','#9141ac','#986a44']),
            (_("Quente"),           '#e01b24', ['#e01b24','#e5a50a','#ff7800','#c061cb','#986a44','#f9f06b']),
            (_("Frio"),             '#1c71d8', ['#1c71d8','#2ec27e','#26a269','#613583','#1a5fb4','#4a708b']),
            (_("Pastel"),           '#99c1f1', ['#99c1f1','#f9f06b','#8ff0a4','#f8d8b0','#dc8add','#cdab8f']),
            (_("Monocromático"),    '#3584e4', ['#3584e4','#4a90d9','#5c9bd4','#6ea6cf','#80b2ca','#92bdc5']),
        ]

        # Dados iniciais
        self.chart_title = ""
        self.chart_type = "bar"
        self.chart_data = [["Categoria 1", "10"], ["Categoria 2", "20"]]
        self.image_path = ""
        self.palette_index = 0  # TAC Padrão

        if self.edit_mode:
            # Dados salvos ficam em 'formatting', não em 'metadata'
            formatting = getattr(self.edit_paragraph, 'formatting', {})
            if not isinstance(formatting, dict):
                formatting = {}
            meta = formatting.get('chart_data', {})
            self.chart_title  = meta.get('title', '')
            self.chart_type   = meta.get('type', 'bar')
            self.chart_data   = meta.get('data', self.chart_data)
            self.image_path   = meta.get('image_path', '')
            self.palette_index = meta.get('palette_index', 0)

        self.row_boxes =[] 

        self._create_ui()

        if not MATPLOTLIB_AVAILABLE:
            self._show_error_overlay()

    def _create_ui(self):
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # Header bar
        header_bar = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label=_("Cancelar"))
        cancel_btn.connect('clicked', lambda b: self.destroy())
        header_bar.pack_start(cancel_btn)

        save_btn = Gtk.Button(label=_("Gerar e Salvar"))
        save_btn.add_css_class('suggested-action')
        save_btn.connect('clicked', self._on_save_clicked)
        header_bar.pack_end(save_btn)
        content_box.append(header_bar)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        main_box.set_margin_top(16); main_box.set_margin_bottom(16)
        main_box.set_margin_start(24); main_box.set_margin_end(24)
        content_box.append(main_box)

        # Controles Iniciais (Título e Tipo)
        group_settings = Adw.PreferencesGroup(title=_("Configurações do Gráfico"))
        main_box.append(group_settings)

        self.entry_title = Adw.EntryRow(title=_("Título do Gráfico"))
        self.entry_title.set_text(self.chart_title)
        group_settings.add(self.entry_title)

        self.combo_type = Adw.ComboRow(title=_("Tipo de Gráfico"))
        model = Gtk.StringList.new([_("Barras"), _("Pizza"), _("Linha")])
        self.combo_type.set_model(model)
        
        type_map = {"bar": 0, "pie": 1, "line": 2}
        self.combo_type.set_selected(type_map.get(self.chart_type, 0))
        group_settings.add(self.combo_type)

        self.combo_palette = Adw.ComboRow(title=_("Paleta de Cores"))
        palette_model = Gtk.StringList.new([p[0] for p in self.PALETTES])
        self.combo_palette.set_model(palette_model)
        self.combo_palette.set_selected(self.palette_index)
        group_settings.add(self.combo_palette)

        # Dados do Gráfico
        group_data = Adw.PreferencesGroup(title=_("Dados"))
        main_box.append(group_data)

        # Cabeçalho dos dados
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        lbl_cat = Gtk.Label(label=_("Categoria / Rótulo"), hexpand=True, xalign=0)
        lbl_cat.add_css_class("dim-label")
        lbl_val = Gtk.Label(label=_("Valor Numérico"), hexpand=True, xalign=0)
        lbl_val.add_css_class("dim-label")
        header_box.append(lbl_cat)
        header_box.append(lbl_val)
        
        # Spacer para alinhar com o botão de deletar
        spacer = Gtk.Box(width_request=40)
        header_box.append(spacer)
        
        # Box que vai conter as linhas, usando ScrolledWindow se ficar grande
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(150)
        
        self.data_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.data_list_box.append(header_box)
        scroll.set_child(self.data_list_box)
        main_box.append(scroll)

        # Popular com dados existentes
        for row in self.chart_data:
            self._add_data_row(row[0], str(row[1]))

        # Botão de Adicionar Linha
        add_btn = Gtk.Button(label=_("Adicionar Novo Dado"), icon_name="tac-list-add-symbolic")
        add_btn.set_halign(Gtk.Align.CENTER)
        add_btn.add_css_class("flat")
        add_btn.connect("clicked", lambda b: self._add_data_row("", ""))
        main_box.append(add_btn)

    def _add_data_row(self, label_text, value_text):
        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        
        entry_label = Gtk.Entry(hexpand=True)
        entry_label.set_text(label_text)
        entry_label.set_placeholder_text(_("Ex: Ano 2024"))
        
        entry_value = Gtk.Entry(hexpand=True)
        entry_value.set_text(value_text)
        entry_value.set_placeholder_text(_("Ex: 150.5"))
        
        del_btn = Gtk.Button(icon_name="tac-user-trash-symbolic")
        del_btn.add_css_class("destructive-action")
        del_btn.add_css_class("flat")
        del_btn.connect("clicked", lambda b: self._remove_data_row(row_box))

        row_box.append(entry_label)
        row_box.append(entry_value)
        row_box.append(del_btn)

        # Armazena as referências para podermos extrair os dados depois
        row_box.entry_label = entry_label
        row_box.entry_value = entry_value

        self.row_boxes.append(row_box)
        self.data_list_box.append(row_box)

    def _remove_data_row(self, row_box):
        self.data_list_box.remove(row_box)
        if row_box in self.row_boxes:
            self.row_boxes.remove(row_box)

    def _show_error_overlay(self):
        """Se o matplotlib não estiver instalado, mostra um aviso"""
        dialog = Adw.MessageDialog.new(
            self, _("Biblioteca Ausente"), 
            _("A biblioteca 'matplotlib' é necessária para gerar gráficos.\nInstale via terminal: pip install matplotlib")
        )
        dialog.add_response("ok", _("Entendi"))
        dialog.connect("response", lambda d, r: self.destroy())
        dialog.present()

    def _on_save_clicked(self, btn):
        if not MATPLOTLIB_AVAILABLE:
            return

        # 1. Coletar e limpar os dados
        labels = []
        values = []
        raw_data =[]

        for row in self.row_boxes:
            lbl = row.entry_label.get_text().strip()
            val_str = row.entry_value.get_text().strip().replace(',', '.')
            
            if not lbl or not val_str:
                continue
                
            try:
                val = float(val_str)
                labels.append(lbl)
                values.append(val)
                raw_data.append([lbl, val])
            except ValueError:
                continue # Ignora linhas com valores não numéricos

        if not labels:
            return # Não faz nada se não tiver dados válidos

        # 2. Gerar o gráfico com matplotlib
        title = self.entry_title.get_text().strip()
        type_idx = self.combo_type.get_selected()
        type_map = {0: "bar", 1: "pie", 2: "line"}
        chart_type = type_map.get(type_idx, "bar")

        palette_idx = self.combo_palette.get_selected()
        _, primary_color, pie_colors = self.PALETTES[palette_idx]

        # Gerar nome de arquivo e criar pasta se não existir
        images_dir = self.config.data_dir / 'images' / self.project.id
        images_dir.mkdir(parents=True, exist_ok=True)
        
        filename = f"chart_{uuid.uuid4().hex[:8]}.png"
        filepath = images_dir / filename

        self._generate_matplotlib_image(filepath, title, chart_type, labels, values,
                                        primary_color, pie_colors)

        # 3. Empacotar os metadados
        meta = {
            'title': title,
            'type': chart_type,
            'data': raw_data,
            'image_path': str(filepath),
            'palette_index': palette_idx,
        }

        from core.models import Paragraph, ParagraphType
        new_para = Paragraph(ParagraphType.CHART)
        new_para.formatting = {'chart_data': meta} # CORRIGIDO
        new_para.content = f"[Gráfico: {title}]"

        if self.edit_mode:
            if self.image_path and os.path.exists(self.image_path) and self.image_path != str(filepath):
                try: os.remove(self.image_path)
                except: pass

            self.emit('chart-updated', new_para, self.edit_paragraph)
        else:
            self.emit('chart-added', new_para, self.insert_after_index)

        self.destroy()

    def _generate_matplotlib_image(self, filepath, title, chart_type, labels, values,
                                    primary_color='#3584e4',
                                    pie_colors=None):
        """Gera a imagem do gráfico e salva no disco"""
        if pie_colors is None:
            pie_colors = ['#3584e4', '#e5a50a', '#e01b24', '#2ec27e', '#9141ac', '#986a44']

        plt = _get_pyplot()  # matplotlib sob demanda, já no backend 'Agg'
        plt.figure(figsize=(7, 4.5))

        if chart_type == 'bar':
            plt.bar(labels, values, color=primary_color)
            plt.grid(axis='y', linestyle='--', alpha=0.7)
        elif chart_type == 'pie':
            plt.pie(values, labels=labels, autopct='%1.1f%%', colors=pie_colors, startangle=140)
        elif chart_type == 'line':
            plt.plot(labels, values, marker='o', color=primary_color, linewidth=2, markersize=8)
            plt.grid(True, linestyle='--', alpha=0.7)

        if title:
            plt.title(title, pad=15, fontweight='bold')

        # Ajusta as margens para não cortar os nomes
        plt.tight_layout()
        
        # Salva a imagem
        plt.savefig(str(filepath), dpi=150, bbox_inches='tight')
        plt.close() # Limpa a memória do matplotlib



class MapDataRow(Gtk.Box):
    """Single data row for MapDialog: region name + numeric value."""

    def __init__(self, region="", value="", **kwargs):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, **kwargs)

        self.entry_region = Gtk.Entry()
        self.entry_region.set_placeholder_text(_("Região / Código"))
        self.entry_region.set_hexpand(True)
        self.entry_region.set_text(region)
        self.append(self.entry_region)

        self.entry_value = Gtk.Entry()
        self.entry_value.set_placeholder_text(_("Valor"))
        self.entry_value.set_width_chars(12)
        self.entry_value.set_text(value)
        self.append(self.entry_value)

        del_btn = Gtk.Button.new_from_icon_name("tac-user-trash-symbolic")
        del_btn.add_css_class("destructive-action")
        del_btn.add_css_class("flat")
        del_btn.connect("clicked", self._on_delete)
        self.append(del_btn)

    def _on_delete(self, _btn):
        parent = self.get_parent()
        if parent:
            parent.remove(self)


class MapDialog(Adw.Window):
    """Dialog for creating choropleth maps (Premium).

    Uses matplotlib + GeoJSON polygon rendering — no geopandas required.
    GeoJSON files are downloaded once and cached in ~/.tac-writer/geodata/.

    Cartographic elements rendered automatically:
      - Título estruturado  (Local · Tema · Ano)
      - Rosa dos ventos     (seta Norte)
      - Barra de escala     (calculada via Haversine dos limites do mapa)
      - Meridianos/paralelos (grade de coordenadas)
      - Legenda / colorbar  (com campo de fonte)
    """

    __gtype_name__ = "TacMapDialog"

    __gsignals__ = {
        "map-added":   (GObject.SIGNAL_RUN_FIRST, None, (object, int)),
        "map-updated": (GObject.SIGNAL_RUN_FIRST, None, (object, object)),
    }

    # ── GeoJSON sources ───────────────────────────────────────────────────
    GEODATA_URLS = {
        "world":  "https://raw.githubusercontent.com/datasets/geo-countries/master/data/countries.geojson",
        "brazil": "https://raw.githubusercontent.com/codeforamerica/click_that_hood/master/public/data/brazil-states.geojson",
    }
    GEODATA_FILES = {
        "world":  "countries_110m.geojson",
        "brazil": "brazil_states.geojson",
    }
    GEODATA_NAME_PROP = {
        "world":  "ADMIN",
        "brazil": "name",
    }

    COLORMAPS = [
        ("Blues",    _("Azul (sequencial)")),
        ("Reds",     _("Vermelho (sequencial)")),
        ("Greens",   _("Verde (sequencial)")),
        ("YlOrRd",   _("Amarelo → Vermelho")),
        ("RdYlGn",   _("Vermelho → Verde (divergente)")),
        ("Purples",  _("Roxo (sequencial)")),
        ("viridis",  _("Viridis")),
        ("plasma",   _("Plasma")),
        ("coolwarm", _("Frio → Quente (divergente)")),
    ]

    BR_ALIASES: dict = {
        "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas",
        "BA": "Bahia", "CE": "Ceará", "DF": "Distrito Federal",
        "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão",
        "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais",
        "PA": "Pará", "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco",
        "PI": "Piauí", "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte",
        "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima",
        "SC": "Santa Catarina", "SP": "São Paulo", "SE": "Sergipe",
        "TO": "Tocantins",
        "AMAPA": "Amapá", "CEARA": "Ceará", "ESPIRITO SANTO": "Espírito Santo",
        "GOIAS": "Goiás", "MARANHAO": "Maranhão", "PARA": "Pará",
        "PARAIBA": "Paraíba", "PARANA": "Paraná", "PIAUI": "Piauí",
        "RONDONIA": "Rondônia", "SAO PAULO": "São Paulo",
        "SERGIPE": "Sergipe", "TOCANTINS": "Tocantins",
    }

    COUNTRY_ALIASES: dict = {
        "BRASIL": "Brazil", "ALEMANHA": "Germany", "FRANCA": "France",
        "ESPANHA": "Spain", "ITALIA": "Italy", "PORTUGAL": "Portugal",
        "ESTADOS UNIDOS": "United States of America", "EUA": "United States of America",
        "USA": "United States of America", "UK": "United Kingdom",
        "REINO UNIDO": "United Kingdom", "RUSSIA": "Russia",
        "CHINA": "China", "JAPAO": "Japan", "INDIA": "India",
        "ARGENTINA": "Argentina", "CHILE": "Chile", "COLOMBIA": "Colombia",
        "MEXICO": "Mexico", "PERU": "Peru", "VENEZUELA": "Venezuela",
        "CANADA": "Canada", "AUSTRALIA": "Australia",
        "AFRICA DO SUL": "South Africa", "NIGERIA": "Nigeria",
        "EGITO": "Egypt", "MARROCOS": "Morocco", "ANGOLA": "Angola",
        "TURQUIA": "Turkey", "COREIA DO SUL": "South Korea",
        "INDONESIA": "Indonesia", "ARABIA SAUDITA": "Saudi Arabia",
        "HOLANDA": "Netherlands", "BELGICA": "Belgium", "SUECIA": "Sweden",
        "NORUEGA": "Norway", "DINAMARCA": "Denmark", "FINLANDIA": "Finland",
        "SUICA": "Switzerland", "AUSTRIA": "Austria", "POLONIA": "Poland",
        "UCRANIA": "Ukraine", "ROMENIA": "Romania", "GRECIA": "Greece",
        "HUNGRIA": "Hungary", "REPUBLICA TCHECA": "Czech Republic",
        "NOVA ZELANDIA": "New Zealand", "IRLANDA": "Ireland",
        "ISRAEL": "Israel", "IRAQUE": "Iraq", "IRA": "Iran",
        "PAQUISTAO": "Pakistan", "BANGLADESH": "Bangladesh",
        "TAILANDIA": "Thailand", "VIETNA": "Vietnam", "FILIPINAS": "Philippines",
        "MALAISIA": "Malaysia", "MYANMAR": "Myanmar", "CAMBODJA": "Cambodia",
    }

    def __init__(self, parent, project, insert_after_index: int = -1,
                 edit_paragraph=None, **kwargs):
        super().__init__(**kwargs)

        self.edit_mode          = edit_paragraph is not None
        self.edit_paragraph     = edit_paragraph
        self.project            = project
        self.insert_after_index = insert_after_index
        self.config             = parent.config
        self.image_path         = ""

        self.set_title(_("Editar Mapa") if self.edit_mode else _("Inserir Mapa"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(820, 640)
        self.set_resizable(True)

        # ── State ─────────────────────────────────────────────────────────
        self._map_level      = "brazil"
        self._cmap_index     = 0
        # Título estruturado
        self._title_local    = ""   # ex: "Brasil"
        self._title_tema     = ""   # ex: "IDH por Estado"
        self._title_ano      = ""   # ex: "2023"
        # Legenda e fonte
        self._legend_label   = ""   # label acima da colorbar
        self._source_text    = ""   # "Fonte: IBGE, 2023"
        # Elementos cartográficos automáticos
        self._show_labels    = True
        self._show_graticule = True   # meridianos/paralelos
        self._show_north     = True   # rosa dos ventos
        self._show_scalebar  = True   # barra de escala
        self._show_legend    = True   # colorbar

        if self.edit_mode:
            fmt  = getattr(self.edit_paragraph, "formatting", {}) or {}
            meta = fmt.get("map_data", {})
            self._map_level      = meta.get("level",       "brazil")
            self._cmap_index     = meta.get("cmap_index",  0)
            self._title_local    = meta.get("title_local", "")
            self._title_tema     = meta.get("title_tema",  "")
            self._title_ano      = meta.get("title_ano",   "")
            self._legend_label   = meta.get("legend_label","")
            self._source_text    = meta.get("source_text", "")
            self._show_labels    = meta.get("show_labels",    True)
            self._show_graticule = meta.get("show_graticule", True)
            self._show_north     = meta.get("show_north",     True)
            self._show_scalebar  = meta.get("show_scalebar",  True)
            self._show_legend    = meta.get("show_legend",    True)
            self.image_path      = meta.get("image_path",    "")
            self._initial_data   = meta.get("data", [])
        else:
            self._initial_data = []

        self._create_ui()

    # ── UI ────────────────────────────────────────────────────────────────

    def _create_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(root)

        hbar = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label=_("Cancelar"))
        cancel_btn.connect("clicked", lambda _: self.destroy())
        hbar.pack_start(cancel_btn)
        self._save_btn = Gtk.Button(label=_("Gerar e Salvar"))
        self._save_btn.add_css_class("suggested-action")
        self._save_btn.connect("clicked", self._on_save_clicked)
        hbar.pack_end(self._save_btn)
        root.append(hbar)

        if not MATPLOTLIB_AVAILABLE:
            self._show_error_overlay(root)
            return

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        body.set_vexpand(True)
        root.append(body)

        # ── Left panel ────────────────────────────────────────────────────
        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left_scroll.set_size_request(350, -1)
        left_scroll.set_vexpand(True)
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        left_box.set_margin_top(12); left_box.set_margin_bottom(12)
        left_box.set_margin_start(12); left_box.set_margin_end(12)
        left_scroll.set_child(left_box)
        body.append(left_scroll)

        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        # ── Right panel ───────────────────────────────────────────────────
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right_box.set_vexpand(True); right_box.set_hexpand(True)
        right_box.set_margin_top(12); right_box.set_margin_bottom(12)
        right_box.set_margin_start(12); right_box.set_margin_end(12)
        body.append(right_box)

        lbl = Gtk.Label(label=_("Pré-visualização"))
        lbl.add_css_class("heading"); lbl.set_halign(Gtk.Align.START)
        right_box.append(lbl)

        scroll_img = Gtk.ScrolledWindow()
        scroll_img.set_vexpand(True)
        scroll_img.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._preview_picture = Gtk.Picture()
        self._preview_picture.set_can_shrink(True)
        self._preview_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        scroll_img.set_child(self._preview_picture)
        right_box.append(scroll_img)

        preview_btn = Gtk.Button(label=_("Atualizar pré-visualização"))
        preview_btn.connect("clicked", self._on_preview_clicked)
        right_box.append(preview_btn)

        self._status_label = Gtk.Label(label="")
        self._status_label.set_halign(Gtk.Align.START)
        self._status_label.add_css_class("dim-label")
        right_box.append(self._status_label)

        # ══════════════════════════════════════════════════════════════════
        # LEFT: settings groups
        # ══════════════════════════════════════════════════════════════════

        # ── Grupo 1: Título cartográfico ──────────────────────────────────
        titulo_group = Adw.PreferencesGroup(title=_("Título"))
        titulo_group.set_description(
            _("O título será composto como: Local: Tema (Ano)")
        )
        left_box.append(titulo_group)

        local_row = Adw.EntryRow(title=_("Local"))
        local_row.set_text(self._title_local)
        local_row.set_show_apply_button(False)
        local_row.connect("changed", lambda r: setattr(self, "_title_local", r.get_text()))
        titulo_group.add(local_row)

        tema_row = Adw.EntryRow(title=_("Tema"))
        tema_row.set_text(self._title_tema)
        tema_row.set_show_apply_button(False)
        tema_row.connect("changed", lambda r: setattr(self, "_title_tema", r.get_text()))
        titulo_group.add(tema_row)

        ano_row = Adw.EntryRow(title=_("Ano"))
        ano_row.set_text(self._title_ano)
        ano_row.set_show_apply_button(False)
        ano_row.connect("changed", lambda r: setattr(self, "_title_ano", r.get_text()))
        titulo_group.add(ano_row)

        # ── Grupo 2: Configurações visuais ───────────────────────────────
        cfg_group = Adw.PreferencesGroup(title=_("Configurações"))
        left_box.append(cfg_group)

        level_row = Adw.ComboRow(title=_("Nível geográfico"))
        level_model = Gtk.StringList()
        level_model.append(_("Brasil (estados)"))
        level_model.append(_("Mundo (países)"))
        level_row.set_model(level_model)
        level_row.set_selected(0 if self._map_level == "brazil" else 1)
        level_row.connect("notify::selected", self._on_level_changed)
        self._level_row = level_row
        cfg_group.add(level_row)

        cmap_row = Adw.ComboRow(title=_("Escala de cor"))
        cmap_model = Gtk.StringList()
        for cmap_key, label in self.COLORMAPS:
            cmap_model.append(label)
        cmap_row.set_model(cmap_model)
        cmap_row.set_selected(self._cmap_index)
        cmap_row.connect("notify::selected",
                         lambda r, _: setattr(self, "_cmap_index", r.get_selected()))
        cfg_group.add(cmap_row)

        # ── Grupo 3: Elementos cartográficos ─────────────────────────────
        cart_group = Adw.PreferencesGroup(title=_("Elementos Cartográficos"))
        cart_group.set_description(_("Gerados automaticamente a partir dos dados geográficos"))
        left_box.append(cart_group)

        def _switch(title, attr, active):
            row = Adw.SwitchRow(title=title)
            row.set_active(active)
            row.connect("notify::active", lambda r, _: setattr(self, attr, r.get_active()))
            return row

        cart_group.add(_switch(_("Rótulos das regiões"),     "_show_labels",    self._show_labels))
        cart_group.add(_switch(_("Rosa dos ventos (Norte)"), "_show_north",      self._show_north))
        cart_group.add(_switch(_("Barra de escala"),         "_show_scalebar",   self._show_scalebar))
        cart_group.add(_switch(_("Meridianos e paralelos"),  "_show_graticule",  self._show_graticule))
        cart_group.add(_switch(_("Legenda (colorbar)"),      "_show_legend",     self._show_legend))

        # ── Grupo 4: Legenda e fonte ──────────────────────────────────────
        leg_group = Adw.PreferencesGroup(title=_("Legenda e Fonte"))
        left_box.append(leg_group)

        legend_label_row = Adw.EntryRow(title=_("Rótulo da legenda"))
        legend_label_row.set_text(self._legend_label)
        legend_label_row.set_show_apply_button(False)
        legend_label_row.connect("changed",
                                 lambda r: setattr(self, "_legend_label", r.get_text()))
        leg_group.add(legend_label_row)

        source_row = Adw.EntryRow(title=_("Fonte dos dados"))
        source_row.set_text(self._source_text)
        source_row.set_show_apply_button(False)
        source_row.connect("changed",
                           lambda r: setattr(self, "_source_text", r.get_text()))
        leg_group.add(source_row)

        # ── Grupo 5: Dados ────────────────────────────────────────────────
        data_group = Adw.PreferencesGroup(title=_("Dados"))
        left_box.append(data_group)

        self._hint_label = Gtk.Label()
        self._hint_label.set_wrap(True)
        self._hint_label.set_xalign(0)
        self._hint_label.add_css_class("dim-label")
        self._update_hint()
        left_box.append(self._hint_label)

        self._rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        left_box.append(self._rows_box)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hdr_r = Gtk.Label(label=_("Região")); hdr_r.set_hexpand(True)
        hdr_r.set_xalign(0); hdr_r.add_css_class("caption-heading")
        hdr.append(hdr_r)
        hdr_v = Gtk.Label(label=_("Valor")); hdr_v.set_width_chars(12)
        hdr_v.set_xalign(0); hdr_v.add_css_class("caption-heading")
        hdr.append(hdr_v)
        hdr_sp = Gtk.Label(label=""); hdr_sp.set_size_request(34, -1)
        hdr.append(hdr_sp)
        self._rows_box.append(hdr)

        if self._initial_data:
            for region, value in self._initial_data:
                self._add_data_row(str(region), str(value))
        else:
            self._add_data_row("", "")
            self._add_data_row("", "")

        add_btn = Gtk.Button(label=_("+ Adicionar linha"))
        add_btn.add_css_class("flat")
        add_btn.connect("clicked", lambda _: self._add_data_row())
        left_box.append(add_btn)

    # ── Helpers ───────────────────────────────────────────────────────────

    def _composed_title(self):
        """Returns 'Local: Tema (Ano)' from the three fields."""
        parts = []
        local = self._title_local.strip()
        tema  = self._title_tema.strip()
        ano   = self._title_ano.strip()
        if local and tema:
            parts.append(f"{local}: {tema}")
        elif local:
            parts.append(local)
        elif tema:
            parts.append(tema)
        if ano:
            parts.append(f"({ano})")
        return " ".join(parts)

    def _update_hint(self):
        if self._map_level == "brazil":
            self._hint_label.set_text(
                _("Use o nome do estado (ex: São Paulo) ou sigla (ex: SP).")
            )
        else:
            self._hint_label.set_text(
                _("Use o nome do país em português ou inglês (ex: Brasil ou Brazil).")
            )

    def _on_level_changed(self, row, _):
        self._map_level = "brazil" if row.get_selected() == 0 else "world"
        self._update_hint()

    def _add_data_row(self, region="", value=""):
        self._rows_box.append(MapDataRow(region=region, value=value))

    def _collect_data(self):
        result = []
        child = self._rows_box.get_first_child()
        while child:
            if isinstance(child, MapDataRow):
                region  = child.entry_region.get_text().strip()
                val_str = child.entry_value.get_text().strip().replace(",", ".")
                if region and val_str:
                    try:
                        result.append((region, float(val_str)))
                    except ValueError:
                        pass
            child = child.get_next_sibling()
        return result

    # ── GeoJSON download / cache ──────────────────────────────────────────

    def _geodata_cache_dir(self):
        d = Path.home() / ".tac-writer" / "geodata"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _get_geodata(self, level: str):
        import json, urllib.request, ssl
        cache_path = self._geodata_cache_dir() / self.GEODATA_FILES[level]
        if cache_path.exists():
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                cache_path.unlink(missing_ok=True)
        url = self.GEODATA_URLS[level]
        try:
            ctx = ssl.create_default_context()
            req = urllib.request.Request(url)
            req.add_header("User-Agent", "TAC-Writer/1.0")
            with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
                raw = resp.read()
            with open(cache_path, "wb") as f:
                f.write(raw)
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            print(f"[MapDialog] GeoJSON download failed: {e}")
            return None

    # ── Region name normalisation ─────────────────────────────────────────

    @staticmethod
    def _normalise(s: str) -> str:
        import unicodedata
        s = unicodedata.normalize("NFD", s.upper())
        return "".join(c for c in s if unicodedata.category(c) != "Mn")

    def _resolve_region(self, user_input: str, level: str):
        key = self._normalise(user_input)
        if level == "brazil":
            if key in self.BR_ALIASES:
                return self.BR_ALIASES[key]
            for canonical in self.BR_ALIASES.values():
                if self._normalise(canonical) == key:
                    return canonical
        else:
            if key in self.COUNTRY_ALIASES:
                return self.COUNTRY_ALIASES[key]
            for canonical in self.COUNTRY_ALIASES.values():
                if self._normalise(canonical) == key:
                    return canonical
            return user_input
        return user_input

    # ── Cartographic helpers ───────────────────────────────────────────────

    @staticmethod
    def _haversine_km(lon1, lat1, lon2, lat2):
        """Great-circle distance in km between two lon/lat points."""
        import math
        R = 6371.0
        dlon = math.radians(lon2 - lon1)
        dlat = math.radians(lat2 - lat1)
        a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon/2)**2
        return R * 2 * math.asin(math.sqrt(a))

    @staticmethod
    def _draw_north_arrow(ax, x=0.97, y=0.97):
        """Draw a simple N-arrow in axes fraction coordinates (top-right)."""
        import matplotlib.patheffects as pe
        ax.annotate(
            "", xy=(x, y), xytext=(x, y - 0.07),
            xycoords="axes fraction", textcoords="axes fraction",
            arrowprops=dict(arrowstyle="-|>", color="black", lw=1.5),
        )
        ax.text(x, y + 0.01, "N", ha="center", va="bottom",
                fontsize=9, fontweight="bold", transform=ax.transAxes,
                path_effects=[pe.withStroke(linewidth=2, foreground="white")])

    @staticmethod
    def _draw_scale_bar(ax, x0_data, y0_data, km_length, x_frac=0.05, y_frac=0.05):
        """Draw a horizontal scale bar at bottom-left of axes."""
        import matplotlib.patheffects as pe
        # Convert km_length to degrees longitude at the given latitude
        import math
        deg_per_km = 1.0 / (111.32 * math.cos(math.radians(abs(y0_data))))
        bar_deg = km_length * deg_per_km

        # Draw bar
        ax.plot([x0_data, x0_data + bar_deg], [y0_data, y0_data],
                color="black", lw=2, solid_capstyle="butt",
                transform=ax.transData)
        # Ticks at ends
        tick_h = (ax.get_ylim()[1] - ax.get_ylim()[0]) * 0.008
        for xp in (x0_data, x0_data + bar_deg):
            ax.plot([xp, xp], [y0_data - tick_h, y0_data + tick_h],
                    color="black", lw=1.5)

        # Label
        label = f"{int(km_length)} km" if km_length >= 1 else f"{int(km_length*1000)} m"
        ax.text(x0_data + bar_deg / 2, y0_data - tick_h * 3,
                label, ha="center", va="top", fontsize=7,
                path_effects=[pe.withStroke(linewidth=2, foreground="white")])

    @staticmethod
    def _nice_interval(span: float, target_lines: int = 5) -> float:
        """Return a 'nice' graticule interval for the given coordinate span."""
        raw = span / target_lines
        for nice in (0.5, 1, 2, 5, 10, 15, 20, 30, 45, 60, 90):
            if raw <= nice:
                return nice
        return 60.0

    # ── Map generation ────────────────────────────────────────────────────

    def _generate_map_image(self, filepath, level, data, title,
                            cmap_name, show_labels, show_legend,
                            show_graticule, show_north, show_scalebar,
                            legend_label, source_text, geojson) -> bool:
        plt = _get_pyplot()  # garante o backend 'Agg' antes de qualquer uso
        import matplotlib.cm as cm
        import matplotlib.colors as mcolors
        import matplotlib.patches as mpatches
        from matplotlib.collections import PatchCollection
        import numpy as np

        name_prop = self.GEODATA_NAME_PROP[level]

        # Build value map
        value_map: dict = {}
        for (user_region, value) in data:
            canonical = self._resolve_region(user_region, level)
            if canonical:
                value_map[canonical] = value

        if not value_map:
            return False

        vals = list(value_map.values())
        vmin, vmax = min(vals), max(vals)
        if vmin == vmax:
            vmin -= 1

        cmap = cm.get_cmap(cmap_name)
        norm = mcolors.Normalize(vmin=vmin, vmax=vmax)

        fig, ax = plt.subplots(1, 1, figsize=(11, 7.5))
        ax.set_aspect("equal")

        patches_with_color = []
        no_data_patches    = []
        centroids: dict    = {}
        all_x, all_y       = [], []

        for feature in geojson.get("features", []):
            props    = feature.get("properties", {})
            geo_name = props.get(name_prop, "")
            geom     = feature.get("geometry", {})
            gtype    = geom.get("type", "")

            feat_val = value_map.get(geo_name)
            if feat_val is None:
                norm_geo = self._normalise(geo_name)
                for k, v in value_map.items():
                    if self._normalise(k) == norm_geo:
                        feat_val = v
                        break

            color = cmap(norm(feat_val)) if feat_val is not None else "#e0e0e0"

            def process_polygon(coords):
                ring = np.array(coords[0])
                all_x.extend(ring[:, 0]); all_y.extend(ring[:, 1])
                return mpatches.Polygon(ring, closed=True)

            polys = []
            if gtype == "Polygon":
                polys.append(process_polygon(geom["coordinates"]))
            elif gtype == "MultiPolygon":
                for part in geom["coordinates"]:
                    polys.append(process_polygon(part))

            if not polys:
                continue

            try:
                xy = np.array(geom["coordinates"][0][0]) if gtype == "Polygon" \
                     else np.array(geom["coordinates"][0][0][0])
                centroids[geo_name] = (xy[:, 0].mean(), xy[:, 1].mean())
            except Exception:
                pass

            for p in polys:
                if feat_val is not None:
                    patches_with_color.append((p, color))
                else:
                    no_data_patches.append(p)

        if no_data_patches:
            pc_nd = PatchCollection(no_data_patches, facecolor="#e0e0e0",
                                    edgecolor="#aaaaaa", linewidth=0.4)
            ax.add_collection(pc_nd)

        if patches_with_color:
            pc = PatchCollection([p for p, _ in patches_with_color],
                                 facecolor=[c for _, c in patches_with_color],
                                 edgecolor="#555555", linewidth=0.5)
            ax.add_collection(pc)

        ax.autoscale_view()
        xlim = ax.get_xlim()
        ylim = ax.get_ylim()

        # ── Meridianos e paralelos ────────────────────────────────────────
        if show_graticule and all_x and all_y:
            x_span = xlim[1] - xlim[0]
            y_span = ylim[1] - ylim[0]
            dx = self._nice_interval(x_span)
            dy = self._nice_interval(y_span)

            import math
            x_start = math.floor(xlim[0] / dx) * dx
            y_start = math.floor(ylim[0] / dy) * dy

            grat_kw = dict(color="#888888", linewidth=0.4,
                           linestyle="--", alpha=0.6, zorder=0)

            xm = x_start
            while xm <= xlim[1] + dx:
                if xlim[0] <= xm <= xlim[1]:
                    ax.axvline(xm, **grat_kw)
                    label = f"{abs(xm):.0f}°{'L' if xm >= 0 else 'O'}"
                    ax.text(xm, ylim[0] + y_span * 0.01, label,
                            ha="center", va="bottom", fontsize=5,
                            color="#666666", alpha=0.8)
                xm += dx

            ym = y_start
            while ym <= ylim[1] + dy:
                if ylim[0] <= ym <= ylim[1]:
                    ax.axhline(ym, **grat_kw)
                    label = f"{abs(ym):.0f}°{'N' if ym >= 0 else 'S'}"
                    ax.text(xlim[0] + x_span * 0.01, ym, label,
                            ha="left", va="center", fontsize=5,
                            color="#666666", alpha=0.8)
                ym += dy

        # ── Rótulos das regiões ───────────────────────────────────────────
        if show_labels:
            for geo_name, (cx, cy) in centroids.items():
                has_data = any(self._normalise(k) == self._normalise(geo_name)
                               for k in value_map)
                if not has_data and level == "world":
                    continue
                label = geo_name
                if level == "brazil":
                    for sigla, full in self.BR_ALIASES.items():
                        if len(sigla) == 2 and full == geo_name:
                            label = sigla; break
                fontsize = 5 if level == "world" else 6
                ax.text(cx, cy, label, ha="center", va="center",
                        fontsize=fontsize, color="#222222",
                        fontweight="bold" if has_data else "normal",
                        alpha=0.85)

        # ── Rosa dos ventos ───────────────────────────────────────────────
        if show_north:
            self._draw_north_arrow(ax)

        # ── Barra de escala ───────────────────────────────────────────────
        if show_scalebar and all_x and all_y:
            x_span  = xlim[1] - xlim[0]
            y_span  = ylim[1] - ylim[0]
            mid_lat = (ylim[0] + ylim[1]) / 2
            total_km = self._haversine_km(xlim[0], mid_lat, xlim[1], mid_lat)
            # Aim for ~15 % of map width
            target_km = total_km * 0.15
            # Round to nice number
            for nice in (10, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000):
                if nice >= target_km * 0.5:
                    km_bar = nice; break
            else:
                km_bar = round(target_km / 100) * 100 or 100

            bar_x = xlim[0] + x_span * 0.04
            bar_y = ylim[0] + y_span * 0.04
            self._draw_scale_bar(ax, bar_x, bar_y, km_bar)

        # ── Colorbar / legenda ────────────────────────────────────────────
        if show_legend and value_map:
            sm = cm.ScalarMappable(cmap=cmap, norm=norm)
            sm.set_array([])
            cbar = fig.colorbar(sm, ax=ax, fraction=0.03, pad=0.02, shrink=0.65)
            cbar.ax.tick_params(labelsize=8)
            if legend_label:
                cbar.set_label(legend_label, fontsize=9)

        # ── Título e fonte ────────────────────────────────────────────────
        if title:
            ax.set_title(title, fontsize=13, fontweight="bold", pad=12)

        if source_text:
            fig.text(0.5, 0.01, source_text, ha="center", va="bottom",
                     fontsize=7, color="#555555", style="italic")

        # ── Remove eixos mas mantém borda ────────────────────────────────
        for spine in ax.spines.values():
            spine.set_visible(True)
            spine.set_linewidth(0.5)
            spine.set_color("#aaaaaa")
        ax.set_xticks([]); ax.set_yticks([])

        plt.tight_layout(rect=[0, 0.03 if source_text else 0, 1, 1])
        plt.savefig(str(filepath), dpi=150, bbox_inches="tight")
        plt.close()
        return True

    # ── Callbacks ─────────────────────────────────────────────────────────

    def _build_generate_kwargs(self, data):
        """Collect all generation parameters into a dict."""
        return dict(
            level        = self._map_level,
            data         = data,
            title        = self._composed_title(),
            cmap_name    = self.COLORMAPS[self._cmap_index][0],
            show_labels  = self._show_labels,
            show_legend  = self._show_legend,
            show_graticule = self._show_graticule,
            show_north   = self._show_north,
            show_scalebar= self._show_scalebar,
            legend_label = self._legend_label,
            source_text  = self._source_text,
        )

    def _on_preview_clicked(self, _btn):
        self._status_label.set_text(_("Baixando/carregando dados geográficos…"))
        self._save_btn.set_sensitive(False)
        data  = self._collect_data()
        level = self._map_level

        def worker():
            geojson = self._get_geodata(level)
            GLib.idle_add(self._preview_done, geojson, data)

        threading.Thread(target=worker, daemon=True).start()

    def _preview_done(self, geojson, data):
        self._save_btn.set_sensitive(True)
        if geojson is None:
            self._status_label.set_text(
                _("Erro ao baixar dados geográficos. Verifique sua conexão."))
            return
        tmp_path = self._geodata_cache_dir() / f"map_preview_{uuid.uuid4().hex[:6]}.png"
        kw = self._build_generate_kwargs(data)
        ok = self._generate_map_image(tmp_path, geojson=geojson, **kw)
        if ok and tmp_path.exists():
            self._preview_picture.set_filename(str(tmp_path))
            self._status_label.set_text(_("Pré-visualização atualizada."))
        else:
            self._status_label.set_text(
                _("Nenhum dado reconhecido. Verifique os nomes das regiões."))

    def _on_save_clicked(self, _btn):
        if not MATPLOTLIB_AVAILABLE:
            return
        data = self._collect_data()
        if not data:
            self._status_label.set_text(
                _("Adicione pelo menos um dado válido antes de salvar."))
            return
        self._save_btn.set_sensitive(False)
        self._status_label.set_text(_("Gerando mapa…"))
        level = self._map_level

        def worker():
            geojson = self._get_geodata(level)
            GLib.idle_add(self._save_done, geojson, data)

        threading.Thread(target=worker, daemon=True).start()

    def _save_done(self, geojson, data):
        self._save_btn.set_sensitive(True)
        if geojson is None:
            self._status_label.set_text(
                _("Erro ao baixar dados geográficos. Verifique sua conexão."))
            return

        images_dir = self.config.data_dir / "images" / self.project.id
        images_dir.mkdir(parents=True, exist_ok=True)
        filepath = images_dir / f"map_{uuid.uuid4().hex[:8]}.png"

        kw = self._build_generate_kwargs(data)
        ok = self._generate_map_image(filepath, geojson=geojson, **kw)
        if not ok:
            self._status_label.set_text(
                _("Nenhum dado reconhecido. Verifique os nomes das regiões."))
            return

        cmap_name = self.COLORMAPS[self._cmap_index][0]
        meta = {
            "level":         self._map_level,
            "title_local":   self._title_local,
            "title_tema":    self._title_tema,
            "title_ano":     self._title_ano,
            "legend_label":  self._legend_label,
            "source_text":   self._source_text,
            "data":          [[r, v] for r, v in data],
            "cmap_index":    self._cmap_index,
            "cmap_name":     cmap_name,
            "show_labels":   self._show_labels,
            "show_graticule":self._show_graticule,
            "show_north":    self._show_north,
            "show_scalebar": self._show_scalebar,
            "show_legend":   self._show_legend,
            "image_path":    str(filepath),
        }

        from core.models import Paragraph, ParagraphType
        new_para = Paragraph(ParagraphType.MAP)
        new_para.formatting = {"map_data": meta}
        new_para.content    = f"[Mapa: {self._composed_title() or self._map_level}]"

        if self.edit_mode:
            if (self.image_path and os.path.exists(self.image_path)
                    and self.image_path != str(filepath)):
                try: os.remove(self.image_path)
                except OSError: pass
            self.emit("map-updated", new_para, self.edit_paragraph)
        else:
            self.emit("map-added", new_para, self.insert_after_index)

        self.destroy()

    def _show_error_overlay(self, root):
        label = Gtk.Label(
            label=_("A biblioteca \'matplotlib\' é necessária para gerar mapas.\\n"
                    "Instale via terminal: pip install matplotlib")
        )
        label.set_margin_top(40)
        label.set_justify(Gtk.Justification.CENTER)
        root.append(label)


class MindMapPreviewDialog(Adw.Window):
    """
    Shows both dark and light versions of a generated mind map so the user
    can compare and choose which one to insert into the document.
    """

    def __init__(self, parent, path_dark, path_light, base_meta, planner_dialog, **kwargs):
        super().__init__(**kwargs)

        self._path_dark      = path_dark
        self._path_light     = path_light
        self._base_meta      = base_meta
        self._planner        = planner_dialog   # MindMapPlannerDialog instance
        self._current_theme  = 'dark'           # starts showing dark

        self.set_title(_("Pré-visualização do Mapa Mental"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(900, 660)
        self.set_resizable(True)

        self._create_ui()

    # ── UI ────────────────────────────────────────────────────────────────

    def _create_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(root)

        # ── Header bar ──────────────────────────────────────────────────
        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)

        cancel_btn = Gtk.Button(label=_("Cancelar"))
        cancel_btn.connect('clicked', self._on_cancel)
        header.pack_start(cancel_btn)

        # Volta ao formulário mantendo tudo o que já foi preenchido
        edit_btn = Gtk.Button()
        edit_btn.set_icon_name('tac-edit-symbolic')
        edit_btn.set_tooltip_text(_("Editar respostas"))
        edit_btn.connect('clicked', self._on_edit)
        header.pack_start(edit_btn)

        # Theme toggle (icon + label inside a box)
        is_edit = getattr(self._planner, 'edit_mode', False)
        insert_btn = Gtk.Button(
            label=_("Atualizar Mapa Mental") if is_edit else _("Inserir este tema")
        )
        insert_btn.add_css_class('suggested-action')
        insert_btn.connect('clicked', self._on_insert)
        header.pack_end(insert_btn)

        self._toggle_btn = Gtk.Button()
        self._toggle_btn.set_tooltip_text(_("Alternar entre tema escuro e claro"))
        self._toggle_btn.connect('clicked', self._on_toggle_theme)
        header.pack_end(self._toggle_btn)
        self._update_toggle_btn()          # set initial icon + label

        root.append(header)

        # ── Theme badge label ────────────────────────────────────────────
        self._badge = Gtk.Label()
        self._badge.set_margin_top(8)
        self._badge.set_margin_bottom(4)
        self._update_badge()
        root.append(self._badge)

        # ── Image viewer ────────────────────────────────────────────────
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self._picture = Gtk.Picture()
        self._picture.set_can_shrink(True)
        self._picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._picture.set_margin_start(12)
        self._picture.set_margin_end(12)
        self._picture.set_margin_bottom(12)
        scroll.set_child(self._picture)
        root.append(scroll)

        self._load_current_image()

    # ── Helpers ───────────────────────────────────────────────────────────

    def _current_path(self):
        return self._path_dark if self._current_theme == 'dark' else self._path_light

    def _load_current_image(self):
        self._picture.set_filename(str(self._current_path()))

    def _update_toggle_btn(self):
        if self._current_theme == 'dark':
            self._toggle_btn.set_icon_name('tac-weather-clear-night-symbolic')
            self._toggle_btn.set_tooltip_text(_("Ver versão com fundo claro"))
        else:
            self._toggle_btn.set_icon_name('tac-weather-clear-symbolic')
            self._toggle_btn.set_tooltip_text(_("Ver versão com fundo escuro"))

    def _update_badge(self):
        if self._current_theme == 'dark':
            self._badge.set_markup(
                f"<b>{_('Tema atual:')}</b>  🌙 {_('Escuro')}"
            )
        else:
            self._badge.set_markup(
                f"<b>{_('Tema atual:')}</b>  ☀️ {_('Claro')}"
            )

    # ── Callbacks ─────────────────────────────────────────────────────────

    def _on_toggle_theme(self, _btn):
        self._current_theme = 'light' if self._current_theme == 'dark' else 'dark'
        self._update_toggle_btn()
        self._update_badge()
        self._load_current_image()

    def _on_insert(self, _btn):
        chosen  = self._current_path()
        discard = self._path_light if self._current_theme == 'dark' else self._path_dark

        # Delete the unused image file
        try:
            if discard.exists():
                discard.unlink()
        except OSError:
            pass

        meta = dict(self._base_meta)
        meta['image_path'] = str(chosen)

        # A limpeza da imagem anterior (em caso de edição) fica a cargo de
        # quem trata o sinal 'mindmap-generated' (ele já compara com o
        # mapa mental salvo anteriormente no projeto).
        self._planner.emit('mindmap-generated', meta)

        self._planner.destroy()
        self.destroy()

    def _on_edit(self, _btn):
        # Volta para o formulário sem apagar as respostas já digitadas,
        # apenas descartando as duas imagens recém-geradas (serão refeitas
        # quando o usuário gerar novamente após ajustar o texto).
        for p in (self._path_dark, self._path_light):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        self._planner.present()
        self.destroy()

    def _on_cancel(self, _btn):
        # Delete both generated images since the user cancelled everything
        for p in (self._path_dark, self._path_light):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        self._planner.destroy()
        self.destroy()

class MindMapPlannerDialog(Adw.Window):
    """
    Dialog for creating a guided Mind Map / Project Planner (Premium).
    The user answers 5 structured questions about their research/writing
    project and the app generates a visual mind map as an image paragraph.
    """

    __gtype_name__ = 'TacMindMapPlannerDialog'

    __gsignals__ = {
        'mindmap-generated': (GObject.SIGNAL_RUN_FIRST, None, (object,)),
    }

    # Labels and placeholder text for each question (index → dict)
    QUESTIONS = [
        {
            'label':       _("1. Tema principal / Objeto da pesquisa"),
            'placeholder': _("Ex: O impacto das redes sociais na política contemporânea"),
            'hint':        _("Este será o nó central do mapa. Seja objetivo."),
            'key':         'theme',
            'multiline':   False,
        },
        {
            'label':       _("2. Perguntas que o texto pretende responder"),
            'placeholder': _("Separe cada pergunta com ENTER\nEx:\nComo as redes sociais influenciam eleições?\nQuais grupos são mais afetados?"),
            'hint':        _("Use uma linha por pergunta."),
            'key':         'questions',
            'multiline':   True,
        },
        {
            'label':       _("3. Principais argumentos / respostas"),
            'placeholder': _("Separe cada argumento com ENTER\nEx:\nAlgoritmos criam bolhas de informação\nDesinformação acelera polarização"),
            'hint':        _("Use uma linha por argumento."),
            'key':         'arguments',
            'multiline':   True,
        },
        {
            'label':       _("4. Autores / dados / fontes de apoio"),
            'placeholder': _("Separe cada fonte com ENTER\nEx:\nFilterBubble – Eli Pariser (2011)\nIBGE – Pesquisa TIC Domicílios 2023"),
            'hint':        _("Use uma linha por fonte."),
            'key':         'sources',
            'multiline':   True,
        },
        {
            'label':       _("5. O que espera obter no final deste trabalho?"),
            'placeholder': _("Ex: Demonstrar que o consumo passivo de redes sociais reduz o senso crítico do eleitor"),
            'hint':        _("Descreva o objetivo ou contribuição esperada."),
            'key':         'goal',
            'multiline':   False,
        },
    ]

    def __init__(self, parent, project, existing_meta: dict = None, **kwargs):
        super().__init__(**kwargs)

        self.project = project
        self.config = parent.config

        # Quando existing_meta é fornecido, o formulário é pré-preenchido
        # com o mapa mental já salvo no projeto (edição), em vez de começar
        # em branco (criação).
        self.edit_mode             = existing_meta is not None
        self._existing_image_path  = (existing_meta or {}).get('image_path', '')
        self._edit_values = {}
        if self.edit_mode:
            meta = existing_meta
            self._edit_values = {
                'theme':     meta.get('theme', ''),
                'questions': "\n".join(meta.get('questions', [])),
                'arguments': "\n".join(meta.get('arguments', [])),
                'sources':   "\n".join(meta.get('sources', [])),
                'goal':      meta.get('goal', ''),
            }

        self.set_title(_("Editar Mapa Mental") if self.edit_mode else _("Mapa Mental e Plano Guiado"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(640, 680)
        self.set_resizable(True)

        # Will hold the Gtk.TextView widgets keyed by question 'key'
        self._text_widgets: dict = {}

        self._create_ui()

        if not MATPLOTLIB_AVAILABLE:
            self._warn_missing_matplotlib()

    # ── UI Construction ────────────────────────────────────────────────────

    def _create_ui(self):
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(content_box)

        # ── Header bar ──
        header_bar = Adw.HeaderBar()
        header_bar.set_show_end_title_buttons(False)

        cancel_btn = Gtk.Button(label=_("Cancelar"))
        cancel_btn.connect('clicked', lambda _b: self.destroy())
        header_bar.pack_start(cancel_btn)

        generate_btn = Gtk.Button(
            label=_("Atualizar Mapa Mental") if self.edit_mode else _("Gerar Mapa Mental")
        )
        generate_btn.add_css_class('suggested-action')
        generate_btn.connect('clicked', self._on_generate_clicked)
        header_bar.pack_end(generate_btn)

        content_box.append(header_bar)

        # ── Scrollable main area ──
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content_box.append(scrolled)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        main_box.set_margin_top(20)
        main_box.set_margin_bottom(24)
        main_box.set_margin_start(24)
        main_box.set_margin_end(24)
        scrolled.set_child(main_box)

        # ── Introductory banner ──
        banner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        banner_box.add_css_class('card')
        banner_box.set_margin_bottom(4)

        icon = Gtk.Image.new_from_icon_name('tac-find-location-symbolic')
        icon.set_pixel_size(32)
        icon.set_margin_start(16)
        icon.set_margin_top(12)
        icon.set_margin_bottom(12)
        banner_box.append(icon)

        banner_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        banner_text_box.set_margin_top(12)
        banner_text_box.set_margin_bottom(12)
        banner_text_box.set_margin_end(16)

        title_lbl = Gtk.Label()
        title_lbl.set_markup(f"<b>{_('Plano Guiado do Projeto')}</b>")
        title_lbl.set_xalign(0)
        banner_text_box.append(title_lbl)

        subtitle_lbl = Gtk.Label(
            label=_("Responda as perguntas abaixo. Tac Writer vai organizar suas ideias visualmente.")
        )
        subtitle_lbl.set_xalign(0)
        subtitle_lbl.set_wrap(True)
        subtitle_lbl.add_css_class('dim-label')
        banner_text_box.append(subtitle_lbl)

        banner_box.append(banner_text_box)
        main_box.append(banner_box)

        # ── One group per question ──
        for q in self.QUESTIONS:
            group = Adw.PreferencesGroup(title=q['label'])
            group.set_description(q['hint'])

            if q['multiline']:
                # Multi-line: use a Frame + TextView
                frame = Gtk.Frame()
                frame.set_margin_start(12)
                frame.set_margin_end(12)
                frame.set_margin_top(4)
                frame.set_margin_bottom(8)

                sw = Gtk.ScrolledWindow()
                sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
                sw.set_min_content_height(90)
                sw.set_max_content_height(160)

                tv = Gtk.TextView()
                tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
                tv.set_top_margin(8)
                tv.set_bottom_margin(8)
                tv.set_left_margin(10)
                tv.set_right_margin(10)

                # Placeholder: escreve em cinza, limpa ao focar (GTK4)
                buf = tv.get_buffer()
                placeholder = q['placeholder']
                existing = self._edit_values.get(q['key'], '') if self.edit_mode else ''

                if existing:
                    # Modo edição: mostra o texto já preenchido anteriormente
                    buf.set_text(existing)
                else:
                    buf.set_text(placeholder)
                    ph_tag = buf.create_tag('placeholder', foreground='gray')
                    buf.apply_tag(ph_tag, buf.get_start_iter(), buf.get_end_iter())

                focus_ctrl = Gtk.EventControllerFocus()

                def _on_focus_enter(fc, b=buf, ph=placeholder):
                    start, end = b.get_bounds()
                    if b.get_text(start, end, False) == ph:
                        b.set_text('')

                focus_ctrl.connect('enter', _on_focus_enter)
                tv.add_controller(focus_ctrl)

                sw.set_child(tv)
                frame.set_child(sw)
                group.add(frame)
                self._text_widgets[q['key']] = tv
            else:
                # Single-line: use Adw.EntryRow
                entry_row = Adw.EntryRow(title='')
                entry_row.set_show_apply_button(False)
                existing = self._edit_values.get(q['key'], '') if self.edit_mode else ''
                if existing:
                    entry_row.set_text(existing)
                group.add(entry_row)
                self._text_widgets[q['key']] = entry_row

            main_box.append(group)

    # ── Helpers ──────────────────────────────────────────────────────────

    def _get_text(self, key: str) -> str:
        """Retrieve and clean user text from a widget."""
        widget = self._text_widgets.get(key)
        if widget is None:
            return ''

        if isinstance(widget, Gtk.TextView):
            buf = widget.get_buffer()
            start, end = buf.get_bounds()
            raw = buf.get_text(start, end, False).strip()
            # Discard placeholder text
            for q in self.QUESTIONS:
                if q['key'] == key and raw == q['placeholder'].strip():
                    return ''
            return raw
        elif isinstance(widget, Adw.EntryRow):
            return widget.get_text().strip()
        return ''

    def _split_lines(self, text: str) -> list:
        """Split multi-line text into a clean list of non-empty items."""
        return [line.strip() for line in text.splitlines() if line.strip()]

    # ── Generation ────────────────────────────────────────────────────────

    def _on_generate_clicked(self, _btn):
        if not MATPLOTLIB_AVAILABLE:
            self._warn_missing_matplotlib()
            return

        theme     = self._get_text('theme')
        questions = self._split_lines(self._get_text('questions'))
        arguments = self._split_lines(self._get_text('arguments'))
        sources   = self._split_lines(self._get_text('sources'))
        goal      = self._get_text('goal')

        if not theme:
            self._show_validation_error(
                _("Campo obrigatório"),
                _("Por favor, preencha ao menos o Tema Principal (pergunta 1).")
            )
            return

        # ── Generate BOTH themes ──────────────────────────────────────────
        images_dir = self.config.data_dir / 'images' / self.project.id
        images_dir.mkdir(parents=True, exist_ok=True)

        hex_id = uuid.uuid4().hex[:8]
        path_dark  = images_dir / f"mindmap_{hex_id}_dark.png"
        path_light = images_dir / f"mindmap_{hex_id}_light.png"

        self._generate_mind_map_image(path_dark,  theme, questions, arguments, sources, goal, map_theme='dark')
        self._generate_mind_map_image(path_light, theme, questions, arguments, sources, goal, map_theme='light')

        base_meta = {
            'theme':      theme,
            'questions':  questions,
            'arguments':  arguments,
            'sources':    sources,
            'goal':       goal,
        }

        # ── Open preview dialog ───────────────────────────────────────────
        preview = MindMapPreviewDialog(
            parent       = self,
            path_dark    = path_dark,
            path_light   = path_light,
            base_meta    = base_meta,
            planner_dialog = self,
        )
        preview.present()

    # ── Matplotlib rendering ───────────────────────────────────────────────

    def _generate_mind_map_image(
        self, filepath, theme, questions, arguments, sources, goal,
        map_theme: str = 'dark'
    ):
        """
        Draw a radial mind map with matplotlib:

        Centre ── Perguntas
               ── Argumentos
               ── Fontes
               ── Objetivo

        map_theme: 'dark' (default) or 'light'
        """
        import math

        plt = _get_pyplot()  # matplotlib sob demanda, já no backend 'Agg'

        # ── Figure setup ──
        fig, ax = plt.subplots(figsize=(14, 10))
        ax.set_aspect('equal')
        ax.axis('off')

        # ── Colour palette ──
        BRANCH_COLORS = [
            '#3584e4',  # blue  – questions
            '#e5a50a',  # amber – arguments
            '#2ec27e',  # green – sources
            '#e01b24',  # red   – goal
        ]

        if map_theme == 'light':
            fig.patch.set_facecolor('#ffffff')
            ax.set_facecolor('#ffffff')
            CENTER_COLOR = '#9141ac'
            NODE_BG      = '#e0e0f0'
            TEXT_COLOR   = '#1c1c2e'
            DIM_COLOR    = '#555577'
        else:
            fig.patch.set_facecolor('#1e1e2e')
            ax.set_facecolor('#1e1e2e')
            CENTER_COLOR = '#9141ac'
            NODE_BG      = '#313244'
            TEXT_COLOR   = '#cdd6f4'
            DIM_COLOR    = '#a6adc8'

        # ── Helpers ──────────────────────────────────────────────────────

        def wrap(text: str, max_len: int = 28) -> str:
            """Naïve word-wrap for node labels."""
            words = text.split()
            lines, line = [], ''
            for w in words:
                if len(line) + len(w) + 1 <= max_len:
                    line = (line + ' ' + w).strip()
                else:
                    if line:
                        lines.append(line)
                    line = w
            if line:
                lines.append(line)
            return '\n'.join(lines)

        def draw_node(x, y, text, color, fontsize=9, alpha=1.0, bold=False):
            bbox_props = dict(
                boxstyle='round,pad=0.4',
                facecolor=color,
                edgecolor='none',
                alpha=alpha,
            )
            weight = 'bold' if bold else 'normal'
            ax.text(
                x, y, wrap(text),
                ha='center', va='center',
                fontsize=fontsize, color=TEXT_COLOR,
                fontweight=weight,
                bbox=bbox_props, zorder=3,
            )

        def draw_edge(x0, y0, x1, y1, color):
            ax.annotate(
                '', xy=(x1, y1), xytext=(x0, y0),
                arrowprops=dict(
                    arrowstyle='->', color=color,
                    lw=1.5, connectionstyle='arc3,rad=0.08'
                ),
                zorder=2,
            )

        # ── Layout ───────────────────────────────────────────────────────
        cx, cy = 0.0, 0.0  # centre

        branches = [
            (_("Perguntas"),   questions, BRANCH_COLORS[0]),
            (_("Argumentos"),  arguments, BRANCH_COLORS[1]),
            (_("Fontes"),      sources,   BRANCH_COLORS[2]),
            (_("Objetivo"),    [goal] if goal else [], BRANCH_COLORS[3]),
        ]

        # Angles for each branch (evenly distributed)
        n_branches = len(branches)
        branch_angles = [
            math.radians(90 + i * (360 / n_branches))
            for i in range(n_branches)
        ]
        branch_radius = 2.8   # distance from centre to branch label
        leaf_radius   = 4.6   # distance from centre to leaf nodes

        # ── Draw centre ──
        draw_node(cx, cy, theme, CENTER_COLOR, fontsize=11, bold=True)

        # ── Draw branches and leaves ──
        for (label, items, color), angle in zip(branches, branch_angles):
            bx = cx + branch_radius * math.cos(angle)
            by = cy + branch_radius * math.sin(angle)

            draw_edge(cx, cy, bx * 0.7, by * 0.7, color)
            draw_node(bx, by, label, color, fontsize=10, bold=True)

            if not items:
                continue

            # Spread leaves around the branch angle
            half_spread = math.radians(30)
            if len(items) == 1:
                leaf_angles = [angle]
            else:
                step = (2 * half_spread) / max(len(items) - 1, 1)
                leaf_angles = [
                    angle - half_spread + i * step
                    for i in range(len(items))
                ]

            for la, item in zip(leaf_angles, items[:6]):  # cap at 6 per branch
                lx = cx + leaf_radius * math.cos(la)
                ly = cy + leaf_radius * math.sin(la)
                draw_edge(bx, by, lx, ly, color)
                draw_node(lx, ly, item, NODE_BG, fontsize=8)

        # ── Title ──
        ax.set_title(
            theme, fontsize=13, color=TEXT_COLOR,
            fontweight='bold', pad=14
        )

        ax.set_xlim(-6.5, 6.5)
        ax.set_ylim(-6.5, 6.5)

        plt.tight_layout()
        plt.savefig(str(filepath), dpi=150, bbox_inches='tight',
                    facecolor=fig.get_facecolor())
        plt.close()

    # ── Error helpers ─────────────────────────────────────────────────────

    def _warn_missing_matplotlib(self):
        dialog = Adw.MessageDialog.new(
            self,
            _("Biblioteca ausente"),
            _("A biblioteca 'matplotlib' é necessária para gerar o Mapa Mental.\n"
              "Instale via terminal: pip install matplotlib")
        )
        dialog.add_response("ok", _("Entendi"))
        dialog.connect("response", lambda d, _r: self.destroy())
        dialog.present()

    def _show_validation_error(self, title: str, message: str):
        dialog = Adw.MessageDialog.new(self, title, message)
        dialog.add_response("ok", _("OK"))
        dialog.connect("response", lambda d, _r: d.destroy())
        dialog.present()

class DictionaryDialog(Adw.Window):
    """Dialog for synonyms and antonyms lookup (pt-BR formal writing)"""

    __gtype_name__ = 'TacDictionaryDialog'

    # Category display names
    _CATEGORY_LABELS = {
        'conectivos_conclusao':         _("Conectivos de Conclusão"),
        'conectivos_contraste':         _("Conectivos de Contraste"),
        'conectivos_adicao':            _("Conectivos de Adição"),
        'conectivos_causa_consequencia':_("Conectivos de Causa / Consequência"),
        'conectivos_condicao':          _("Conectivos de Condição"),
        'conectivos_enfase':            _("Conectivos de Ênfase"),
        'conectivos_finalidade':        _("Conectivos de Finalidade"),
        'conectivos_tempo':             _("Conectivos de Tempo"),
        'conectivos_conformidade':      _("Conectivos de Conformidade"),
        'conectivos_proporcao':         _("Conectivos de Proporção"),
        'conectivos_explicacao':        _("Conectivos de Explicação"),
        'conectivos_exemplificacao':    _("Conectivos de Exemplificação"),
        'conectivos_ordenacao':         _("Conectivos de Ordenação"),
        'verbos_argumentacao':          _("Verbos de Argumentação"),
        'verbos_citacao':               _("Verbos de Citação"),
        'verbos_analise':               _("Verbos de Análise"),
        'verbos_metodologia':           _("Verbos de Metodologia"),
        'verbos_relacao':               _("Verbos de Relação"),
        'adjetivos_relevancia':         _("Adjetivos de Relevância"),
        'adjetivos_quantidade':         _("Adjetivos de Quantidade"),
        'adjetivos_avaliacao':          _("Adjetivos de Avaliação"),
        'adjetivos_sensacao':           _("Adjetivos de Sensação"),
        'adjetivos_estruturais':        _("Adjetivos Estruturais"),
        'adverbios_modalizacao':        _("Advérbios de Modalização"),
        'substantivos_textuais':        _("Substantivos Textuais"),
        'substantivos_metodologia':     _("Substantivos de Metodologia"),
        'substantivos_acao_estado':     _("Substantivos de Ação / Estado"),
        'substantivos_atributo':        _("Substantivos de Atributo"),
        'substantivos_avaliacao':       _("Substantivos de Avaliação"),
    }

    def __init__(self, parent, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Dicionário de Sinônimos e Antônimos"))
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(560, 520)
        self.set_resizable(True)

        self._dict = self._load_dictionary()
        self._create_ui()

    # ── Data loading ─────────────────────────────────────────────────────

    def _load_dictionary(self) -> dict:
        """Load the JSON dictionary bundled with the app."""
        import json
        candidates = [
            # Installed layout: share/tac-writer/ (one level up from ui/)
            Path(__file__).parent.parent / 'dicionario_tacwriter.json',
            # Development fallback: repo root
            Path(__file__).parent.parent.parent / 'share' / 'tac-writer' / 'dicionario_tacwriter.json',
        ]
        for path in candidates:
            if path.exists():
                try:
                    with open(path, encoding='utf-8') as f:
                        return json.load(f)
                except Exception:
                    pass
        return {}

    # ── UI construction ──────────────────────────────────────────────────

    def _create_ui(self):
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(content_box)

        # ── Header bar ──
        header_bar = Adw.HeaderBar()
        content_box.append(header_bar)

        # ── Search bar (below header) ──
        search_bar_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        search_bar_box.set_margin_top(12)
        search_bar_box.set_margin_bottom(4)
        search_bar_box.set_margin_start(16)
        search_bar_box.set_margin_end(16)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Buscar palavra… (ex: portanto, analisar)"))
        self.search_entry.set_hexpand(True)
        self.search_entry.connect('activate', self._on_search)
        self.search_entry.connect('search-changed', self._on_search_changed)
        search_bar_box.append(self.search_entry)

        content_box.append(search_bar_box)

        # ── Scrollable results area ──
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content_box.append(scrolled)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(800)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)
        scrolled.set_child(clamp)

        self.results_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        clamp.set_child(self.results_box)

        # ── Initial placeholder ──
        self._show_placeholder()

        # Grab focus immediately
        self.search_entry.grab_focus()

    # ── Search logic ─────────────────────────────────────────────────────

    def _on_search_changed(self, entry):
        """Live search as the user types (triggers at 3+ characters)."""
        text = entry.get_text().strip()
        if not text:
            self._clear_results()
            self._show_placeholder()
        elif len(text) >= 3:
            self._do_search(text)

    def _on_search(self, entry):
        """Trigger search on Enter (works for any length)."""
        word = entry.get_text().strip()
        if word:
            self._do_search(word)

    def _do_search(self, word: str):
        """Core lookup — called both live and on Enter.

        Strategy (priority order):
        1. Exact key match
        2. Prefix key match (e.g. "dessa for" → "dessa forma")
        3. Found as synonym/antonym inside other entries (bidirectional)
        4. Not found
        """
        word = word.lower().strip()
        self._clear_results()

        if not self._dict:
            self._show_error(_("Dicionário não encontrado."),
                             _("Verifique se o arquivo dicionario_tacwriter.json está em share/tac-writer/."))
            return

        # 1. Exact key match
        entry_data = self._dict.get(word)
        if entry_data:
            self._show_results(word, entry_data)
            return

        # 2. Prefix key match
        key_candidates = [
            k for k in self._dict
            if k != '_meta' and k.startswith(word)
        ]
        if len(key_candidates) == 1:
            key = key_candidates[0]
            self._show_results(key, self._dict[key])
            return
        elif len(key_candidates) > 1:
            self._show_suggestions(word, key_candidates)
            return

        # 3. Bidirectional: search inside synonym/antonym lists
        # Supports exact match and prefix match ("inegavel" finds "inegavelmente")
        found_as = []  # list of (lemma, matched_term, relation)
        for key, entry in self._dict.items():
            if key == '_meta' or not isinstance(entry, dict):
                continue
            sins = [s.lower() for s in entry.get('sinonimos', [])]
            ants = [a.lower() for a in entry.get('antonimos', [])]
            sin_match = next((s for s in sins if s == word), None) \
                     or next((s for s in sins if s.startswith(word)), None)
            ant_match = next((a for a in ants if a == word), None) \
                     or next((a for a in ants if a.startswith(word)), None)
            if sin_match:
                found_as.append((key, sin_match, 'sinonimo'))
            elif ant_match:
                found_as.append((key, ant_match, 'antonimo'))

        if found_as:
            # Consolidate all parent hits into one clean result:
            # - if found as sinônimo of parent → parent's sinonimos are our sinonimos,
            #                                     parent's antonimos are our antonimos
            # - if found as antônimo of parent → parent's antonimos are our sinonimos,
            #                                     parent's sinonimos are our antonimos
            # Always remove the searched word from chips (it's not a synonym of itself)
            merged_sins = []
            merged_ants = []
            parent_labels = []
            for lemma, matched, relation in found_as:
                entry = self._dict[lemma]
                sins = [s for s in entry.get('sinonimos', []) if s.lower() != matched]
                ants = [a for a in entry.get('antonimos', []) if a.lower() != matched]
                if relation == 'sinonimo':
                    merged_sins.extend(sins)
                    merged_ants.extend(ants)
                    parent_labels.append(_("sinônimo de \"{}\"").format(lemma))
                else:
                    # antônimo relation: flip the lists
                    merged_sins.extend(ants)
                    merged_ants.extend(sins)
                    parent_labels.append(_("antônimo de \"{}\"").format(lemma))

            # Deduplicate preserving order
            seen = set()
            unique_sins = [w for w in merged_sins if not (w.lower() in seen or seen.add(w.lower()))]
            seen = set()
            unique_ants = [w for w in merged_ants if not (w.lower() in seen or seen.add(w.lower()))]
            # Also remove any overlap between the two lists
            ant_lower = {a.lower() for a in unique_ants}
            unique_sins = [w for w in unique_sins if w.lower() not in ant_lower]

            self._show_results_via_relation(matched, parent_labels, unique_sins, unique_ants)
        else:
            self._show_not_found(word)

    # ── Results rendering ────────────────────────────────────────────────

    def _clear_results(self):
        child = self.results_box.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.results_box.remove(child)
            child = nxt

    def _show_placeholder(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_vexpand(True)
        box.set_margin_top(48)

        icon = Gtk.Image.new_from_icon_name('tac-dictionary')
        icon.set_pixel_size(48)
        icon.add_css_class('dim-label')
        box.append(icon)

        lbl = Gtk.Label(label=_("Digite uma palavra para buscar sinônimos e antônimos"))
        lbl.add_css_class('dim-label')
        lbl.set_wrap(True)
        lbl.set_justify(Gtk.Justification.CENTER)
        box.append(lbl)

        hint = Gtk.Label(label=_("Ex: portanto · analisar · fundamental · no entanto"))
        hint.add_css_class('dim-label')
        hint.add_css_class('caption')
        hint.set_wrap(True)
        hint.set_justify(Gtk.Justification.CENTER)
        box.append(hint)

        self.results_box.append(box)

    def _show_suggestions(self, typed: str, candidates: list):
        """Show a list of clickable suggestions when multiple prefix matches exist."""
        group = Adw.PreferencesGroup()
        group.set_title(_('Sugestões para "{}"').format(typed))
        self.results_box.append(group)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(5)
        flow.set_row_spacing(6)
        flow.set_column_spacing(6)
        flow.set_margin_top(4)
        flow.set_margin_bottom(4)
        flow.set_margin_start(4)
        flow.set_margin_end(4)

        for candidate in sorted(candidates):
            btn = Gtk.Button(label=candidate)
            btn.add_css_class('pill')
            btn.set_tooltip_text(_('Buscar "{}"').format(candidate))
            btn.connect('clicked', self._on_suggestion_clicked, candidate)
            flow.append(btn)

        frame = Gtk.Frame()
        frame.set_child(flow)
        frame.set_margin_start(8)
        frame.set_margin_end(8)

        row = Adw.ActionRow()
        row.set_activatable(False)
        row.set_child(frame)
        group.add(row)

    def _on_suggestion_clicked(self, btn, word: str):
        """Fill the search entry with the suggestion and search it."""
        self.search_entry.set_text(word)
        # Move cursor to end
        self.search_entry.set_position(-1)
        self._do_search(word)

    def _show_not_found(self, word: str):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_margin_top(48)

        icon = Gtk.Image.new_from_icon_name('tac-dialog-warning-symbolic')
        icon.set_pixel_size(40)
        icon.add_css_class('dim-label')
        box.append(icon)

        lbl = Gtk.Label(label=_("\"{}\" não encontrado no dicionário.").format(word))
        lbl.add_css_class('dim-label')
        lbl.set_wrap(True)
        lbl.set_justify(Gtk.Justification.CENTER)
        box.append(lbl)

        hint = Gtk.Label(label=_("O dicionário cobre conectivos, verbos e adjetivos de escrita formal."))
        hint.add_css_class('dim-label')
        hint.add_css_class('caption')
        hint.set_wrap(True)
        hint.set_justify(Gtk.Justification.CENTER)
        box.append(hint)

        self.results_box.append(box)

    def _show_error(self, title: str, detail: str):
        lbl = Gtk.Label(label=f"{title}\n{detail}")
        lbl.add_css_class('dim-label')
        lbl.set_wrap(True)
        lbl.set_margin_top(32)
        self.results_box.append(lbl)

    def _show_results(self, word: str, data: dict):
        # ── Word header ──
        header_group = Adw.PreferencesGroup()
        cat_key = data.get('categoria', '')
        cat_label = self._CATEGORY_LABELS.get(cat_key, cat_key.replace('_', ' ').title())
        header_group.set_title(word.capitalize())
        header_group.set_description(cat_label)
        self.results_box.append(header_group)

        # ── Sinônimos ──
        sinonimos = data.get('sinonimos', [])
        self._append_word_chips(
            title=_("Sinônimos"),
            words=sinonimos,
            css_class='suggested-action',
        )

        # ── Antônimos ──
        antonimos = data.get('antonimos', [])
        if antonimos:
            self._append_word_chips(
                title=_("Antônimos"),
                words=antonimos,
                css_class='destructive-action',
            )

    def _show_results_via_relation(self, searched: str, parent_labels: list,
                                    sinonimos: list, antonimos: list):
        """Show a unified result built from bidirectional lookup.

        Args:
            searched:      the term that was actually matched in a list
            parent_labels: human-readable strings like ['sinônimo de "X"', 'antônimo de "Y"']
            sinonimos:     deduplicated synonym list (searched word already removed)
            antonimos:     deduplicated antonym list (searched word already removed)
        """
        # ── Header with context note ──
        header_group = Adw.PreferencesGroup()
        header_group.set_title(searched.capitalize())
        header_group.set_description(_(", ").join(parent_labels).capitalize())
        self.results_box.append(header_group)

        # ── Sinônimos ──
        if sinonimos:
            self._append_word_chips(
                title=_("Sinônimos"),
                words=sinonimos,
                css_class='suggested-action',
            )

        # ── Antônimos ──
        if antonimos:
            self._append_word_chips(
                title=_("Antônimos"),
                words=antonimos,
                css_class='destructive-action',
            )

    def _append_word_chips(self, title: str, words: list, css_class: str):
        """Render a labelled group of clickable word chips."""
        group = Adw.PreferencesGroup()
        group.set_title(title)
        self.results_box.append(group)

        # FlowBox for responsive chip layout
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(6)
        flow.set_row_spacing(6)
        flow.set_column_spacing(6)
        flow.set_margin_top(4)
        flow.set_margin_bottom(4)
        flow.set_margin_start(4)
        flow.set_margin_end(4)

        for w in words:
            btn = Gtk.Button(label=w)
            btn.add_css_class('pill')
            btn.add_css_class(css_class)
            btn.set_tooltip_text(_("Clique para copiar \"{}\"").format(w))
            btn.connect('clicked', self._on_chip_clicked, w)
            flow.append(btn)

        # Wrap in a frame to visually group
        frame = Gtk.Frame()
        frame.set_child(flow)
        frame.set_margin_start(8)
        frame.set_margin_end(8)
        frame.set_margin_bottom(4)

        # Use an ActionRow as a container so it sits inside the PreferencesGroup
        row = Adw.ActionRow()
        row.set_activatable(False)
        row.set_child(frame)
        group.add(row)

    # ── Chip interaction ─────────────────────────────────────────────────

    def _on_chip_clicked(self, btn, word: str):
        """Copy word to clipboard and show a toast."""
        clipboard = self.get_clipboard()
        clipboard.set(word)
        self._show_toast(_("\"{}\" copiado para a área de transferência.").format(word))

    # ── Toast helper ─────────────────────────────────────────────────────

    def _show_toast(self, message: str):
        toast = Adw.Toast.new(message)
        self.toast_overlay.add_toast(toast)
