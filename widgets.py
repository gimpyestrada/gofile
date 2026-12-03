"""Small reusable Tkinter widgets."""

import tkinter as tk
from tkinter import scrolledtext, ttk

import theme


class Tooltip:
    """Hover tooltip for a Tkinter widget."""

    def __init__(self, widget, text: str):
        """
        Attach a tooltip to a widget.

        Parameters
        ----------
        widget : tkinter.Widget
            The widget the tooltip describes.
        text : str
            The text to show on hover.
        """
        self.widget = widget
        self.text = text
        self.tipwindow = None
        self.id = None
        self.x = self.y = 0

        self.widget.bind("<Enter>", self.showtip, add=True)
        self.widget.bind("<Leave>", self.hidetip, add=True)

    def showtip(self, _event=None) -> None:
        """Display the tooltip below the widget."""
        if self.tipwindow or not self.text:
            return

        x = self.widget.winfo_rootx() + self.widget.winfo_width() // 2
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5

        self.tipwindow = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")

        label = tk.Label(tw, text=self.text, relief=tk.SOLID, borderwidth=1,
                         font=("Arial", 8))
        theme.set_role(label, "tooltip")
        label.pack(ipadx=5, ipady=2)

    def hidetip(self, _event=None) -> None:
        """Hide the tooltip."""
        tw = self.tipwindow
        self.tipwindow = None
        if tw:
            tw.destroy()


class ThemedScrolledText(scrolledtext.ScrolledText):
    """
    ScrolledText with a ttk scrollbar.

    The stock ScrolledText uses a plain Tk scrollbar, which on Windows is
    drawn natively and ignores color options, so it would stay light in
    dark mode. A ttk scrollbar follows the ttk style instead.
    """

    def __init__(self, master=None, **kw):
        """Build the text widget, then swap in a ttk scrollbar."""
        super().__init__(master, **kw)
        self.vbar.destroy()
        self.vbar = ttk.Scrollbar(self.frame, orient=tk.VERTICAL,
                                  command=self.yview)
        # Pack ahead of the text so the scrollbar keeps its width when
        # the window is narrow, as the stock layout does. The text's own
        # path is self._w: ScrolledText's str() gives its outer frame's.
        self.vbar.pack(side=tk.RIGHT, fill=tk.Y, before=self._w)
        self.configure(yscrollcommand=self.vbar.set)
