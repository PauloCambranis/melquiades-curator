import sys


def run() -> None:
    """Entry point for `bert-curator` and `python -m curator`."""
    try:
        import tkinter  # noqa: F401
    except ImportError:
        sys.exit("BERT Curator needs Tkinter, which this Python was built without.\n"
                 "Debian/Ubuntu: sudo apt install python3-tk   Fedora: sudo dnf install python3-tkinter\n"
                 "Arch: sudo pacman -S tk   macOS (Homebrew): brew install python-tk")
    from curator.app import main
    main()


if __name__ == "__main__":
    run()
