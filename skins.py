"""Color palettes shared by Tk controls and the RF spectrum display."""

from tkinter import ttk


def _palette(bg, surface, text, edge, accent, select, marker, verified, possible, unknown):
    return {
        "root_bg": bg,
        "plot_bg": surface,
        "plot_grid": edge,
        "plot_text": text,
        "plot_trace": accent,
        "plot_marker": marker,
        "plot_verified": verified,
        "plot_possible": possible,
        "plot_unknown": unknown,
        "text_bg": surface,
        "text_fg": text,
        "selection": select,
    }


SKINS = {
    "dark": _palette("#101824", "#172331", "#E2EDF6", "#364B60", "#63E6CE",
                     "#215366", "#92CBF8", "#71E4A8", "#F7CC77", "#A6B7CB"),
    "light": _palette("#E9EEF4", "#FFFFFF", "#192C40", "#CBD6E0", "#08776D",
                      "#CBEAE8", "#1D63A5", "#08733F", "#885600", "#536A82"),
    "amber": _palette("#221910", "#302218", "#FFE7BF", "#634C35", "#FFB45E",
                      "#664523", "#FFE39C", "#B0EA9D", "#FFC270", "#D4BFA1"),
    "forest": _palette("#111E1A", "#1B2E26", "#DEF3E7", "#385649", "#8CE8A7",
                       "#2A5B46", "#85E0DB", "#A5E88C", "#F6CF7F", "#A6C2B5"),
    "violet": _palette("#211B32", "#2C2541", "#F1E9FF", "#54476B", "#BEA3FF",
                        "#534275", "#C5C4FF", "#8FE9C6", "#FFCB8B", "#C7B7DF"),
}


def apply_skin(root, name="dark"):
    """Apply a named skin and return colors for classic Tk widgets."""
    palette = SKINS[name]
    bg, surface, fg = (palette[key] for key in ("root_bg", "text_bg", "text_fg"))
    edge, accent, selected = (palette[key] for key in ("plot_grid", "plot_trace", "selection"))
    root.configure(background=bg)
    root.option_add("*Toplevel.background", bg)
    root.option_add("*Text.background", surface)
    root.option_add("*Text.foreground", fg)
    root.option_add("*Text.insertBackground", fg)
    root.option_add("*Text.selectBackground", selected)
    root.option_add("*Text.selectForeground", fg)
    root.option_add("*TCombobox*Listbox.background", surface)
    root.option_add("*TCombobox*Listbox.foreground", fg)
    root.option_add("*TCombobox*Listbox.selectBackground", selected)
    root.option_add("*TCombobox*Listbox.selectForeground", fg)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=bg, foreground=fg, bordercolor=edge,
                    lightcolor=edge, darkcolor=edge, focuscolor=accent,
                    fieldbackground=surface, troughcolor=bg, arrowcolor=fg)
    style.configure("TButton", background=surface, padding=(9, 5))
    style.configure("TCombobox", background=surface, fieldbackground=surface,
                    selectbackground=selected, selectforeground=fg, padding=4)
    style.configure("TEntry", insertcolor=fg, padding=4)
    style.configure("Treeview", background=surface, fieldbackground=surface,
                    foreground=fg, rowheight=25)
    style.configure("Treeview.Heading", background=bg, padding=(6, 5))
    style.configure("TNotebook.Tab", padding=(9, 5))
    style.map("TButton", background=[("active", selected)])
    style.map("TNotebook.Tab", background=[("selected", surface)])
    style.map("Treeview", background=[("selected", selected)], foreground=[("selected", fg)])
    style.map("TCombobox", fieldbackground=[("disabled", bg), ("readonly", surface)],
              foreground=[("disabled", palette["plot_unknown"]), ("readonly", fg)])
    return palette
