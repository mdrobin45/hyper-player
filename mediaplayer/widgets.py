"""Small helpers shared by the screens."""

from gi.repository import Gtk


def icon_button(icon, tooltip, callback, kind=Gtk.Button, **properties):
    button = kind(
        icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER, **properties
    )
    button.add_css_class("flat")
    button.connect("clicked", lambda *_: callback())
    return button
