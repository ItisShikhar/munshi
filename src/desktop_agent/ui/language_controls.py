"""Connect language settings, menus and live Qt retranslation."""

from PySide6.QtWidgets import QApplication, QWidget

from desktop_agent.i18n import reload_catalogs, set_language
from desktop_agent.ui.typography import medium_ui_font


def connect_language_controls(settings, window, selected_language):
    window.set_language_choice(selected_language)

    def update_language(language):
        set_language(language)
        application = QApplication.instance()
        if application is not None:
            application.setFont(medium_ui_font(application.font()))
            for widget in (settings, *settings.findChildren(QWidget), window, *window.findChildren(QWidget)):
                original = widget.font()
                font = medium_ui_font(original)
                font.setWeight(original.weight())
                widget.setFont(font)
                base = getattr(widget, "_munshi_base_font", None)
                if base is not None:
                    updated_base = medium_ui_font(base)
                    updated_base.setWeight(base.weight())
                    widget._munshi_base_font = updated_base
        settings._translate_widget_tree(settings.centralWidget())
        settings.refresh_language_choices()
        window.set_language_choice(language)
        window.retranslate_interface()
        settings._apply_appearance()
        window._apply_appearance()
        window._title_bar.refresh_menu_width()
        window._title_bar.layout().invalidate()

    def select_language(language):
        if not settings.save_language(language):
            window.set_language_choice(settings._settings.language)

    def reload_languages():
        reload_catalogs()
        window.refresh_language_choices()
        update_language(settings._settings.language)

    window.language_selected.connect(select_language)
    settings.language_saved.connect(update_language)
    window.language_catalog_reload_requested.connect(reload_languages)
