import sys


def run() -> None:
    """Entry point for `melquiades` and `python -m melquiades`."""
    try:
        import tkinter  # noqa: F401
    except ImportError:
        sys.exit("Melquiades needs Tkinter, which this Python was built without.\n"
                 "Debian/Ubuntu: sudo apt install python3-tk   Fedora: sudo dnf install python3-tkinter\n"
                 "Arch: sudo pacman -S tk   macOS (Homebrew): brew install python-tk")
    from melquiades.app import main
    main()


if __name__ == "__main__":
    run()
