"""Entry point without a console, used by the menus and by "Open on startup"."""
import sys

from philips_controller.cli import main_windowed

if __name__ == "__main__":
    sys.exit(main_windowed())
