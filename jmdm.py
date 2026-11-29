#!/usr/bin/env python3
"""JM Download Manager — starts the app. The code lives in the jmdm_app package.

Run:   python jmdm.py                -> the app window
       python jmdm.py <url>          -> the window with the Add dialog filled in
       python jmdm.py --background   -> started by the browser: window minimized
       python jmdm.py --cli <url> [-o folder] [-n connections] [--limit KB/s]
"""
import sys


def main():
    from jmdm_app.net import use_bundled_certificates
    use_bundled_certificates()
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from jmdm_app.cli import run_cli
        return run_cli(sys.argv[2:])
    from jmdm_app.gui import run_gui
    args = sys.argv[1:]
    background = "--background" in args
    args = [a for a in args if a != "--background"]
    return run_gui(args[0] if args else None, background=background)


if __name__ == "__main__":
    sys.exit(main())
