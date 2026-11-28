"""Installed command-line entry point for the desktop application."""


def main():
    from gui import Spectrum

    Spectrum().mainloop()


if __name__ == "__main__":
    main()
