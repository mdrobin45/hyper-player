import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, AUTHOR, VERSION, WEBSITE  # noqa: E402


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        GLib.set_application_name(APP_NAME)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        Gtk.Window.set_default_icon_name(APP_ID)
        for name, callback in (("about", self._about), ("quit", self._quit)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def do_activate(self):
        self._window().present()

    def do_open(self, files, _count, _hint):
        window = self._window()
        window.present()
        window.open_paths([f.get_path() or f.get_uri() for f in files])

    def _window(self):
        if self.props.active_window is None:
            from .store import Store
            from .window import PlayerWindow

            data = os.path.join(GLib.get_user_data_dir(), "hyper-player")
            PlayerWindow(self, Store(os.path.join(data, "player.db")))
        return self.props.active_window or self.get_windows()[0]

    def _about(self, *_):
        Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=VERSION,
            developer_name=AUTHOR,
            website=WEBSITE,
            issue_url=f"{WEBSITE}/issues",
            license_type=Gtk.License.GPL_3_0,
        ).present(self.props.active_window)

    def _quit(self, *_):
        for window in self.get_windows():
            window.close()


def main():
    try:
        from . import libmpv  # noqa: F401
    except (ImportError, OSError):
        sys.exit(
            "The video engine is missing. Install it with:\n"
            "  sudo apt install libmpv2 python3-mpv"
        )
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
