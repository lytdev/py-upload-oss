"""共享的桌面主题和矢量图标。Tk 8.6 使用标准控件边框与文字按钮。"""
import tkinter as tk
from tkinter import ttk

BG, WHITE, LINE = "#f2f5fa", "#ffffff", "#dce4ef"
INK, MUTED, BLUE, RED = "#182944", "#566984", "#205ee9", "#c63242"
SOFT = "#eff5ff"
FAMILY = "Microsoft YaHei UI"
BODY, SMALL, BOLD = (FAMILY, 10), (FAMILY, 9), (FAMILY, 10, "bold")

_GLYPHS = {
    "download": "M12 3v12m-5-5 5 5 5-5M3 15v4q0 2 2 2h14q2 0 2-2v-4",
    "upload": "M6 18a5 5 0 0 1-1-9.9A7 7 0 0 1 18.7 9 4.5 4.5 0 0 1 18 18 M12 21V10m-4 4 4-4 4 4",
    "files": "M2 7V5q0-1 1-1h6l3 3h9q1 0 1 1v10q0 2-2 2H4q-2 0-2-2ZM2 10h20",
    "copy": "M10 8h9q2 0 2 2v10q0 2-2 2h-9q-2 0-2-2V10q0-2 2-2M4 16q-2 0-2-2V4q0-2 2-2h10q2 0 2 2",
    "delete": "M3 6h18M9 6V3h6v3M5 6l1 14q0 1 1 1h10q1 0 1-1l1-14M10 10v7m4-7v7",
    "up": "M12 21V4m-7 7 7-7 7 7",
    "refresh": "M20 4v6h-6M4 20v-6h6M20 10A8.2 8.2 0 0 0 4 9m0 5a8.2 8.2 0 0 0 16 1",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6",
    "user": "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21v-2a8 6 0 0 1 16 0v2",
}
_ART = {
    "logo": '''<path fill="#194ad6" d="M2 13l10 5 10-5v4l-10 5-10-5z"/>
        <path fill="#4288ff" d="M2 8l10 5 10-5v4l-10 5-10-5z"/>
        <path fill="#69c6ff" d="M2 6.7l10-5 10 5-10 5z"/>''',
    "folder": '''<path fill="#ed9b1c" d="M2 6q0-2 2-2h6l2 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2z"/>
        <rect fill="#ffc044" x="2" y="9" width="20" height="11" rx="2"/>''',
    "file": '''<path fill="#eaf2ff" stroke="#5784cf" stroke-width="1.5" d="M5 2h9l5 5v15H5z"/>
        <path fill="none" stroke="#5784cf" stroke-width="1.5" d="M14 2v6h5M8 12h8m-8 4h6"/>''',
}


def svg(widget, source):
    root = widget.winfo_toplevel()
    if tk.TkVersion < 9:
        return ""
    if not hasattr(root, "_ui_images"):
        root._ui_images = {}
    if source not in root._ui_images:
        try:
            root._ui_images[source] = tk.PhotoImage(master=root, data=source, format="svg")
        except tk.TclError:
            return ""
    return root._ui_images[source]


def icon(widget, name, color=MUTED, size=17):
    art = _ART.get(name)
    if not art:
        art = (f'<path fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" '
               f'stroke-linejoin="round" d="{_GLYPHS[name]}"/>')
    gap = 5 if name in ("folder", "file") else 0
    return svg(widget, f'<svg width="{size + gap}" height="{size}" viewBox="0 0 24 24" '
                       f'preserveAspectRatio="xMinYMid meet">{art}</svg>')


def illustration(widget, size, dark=False):
    """登录页和空列表共用的云端文件插图。"""
    base = "#2450c1" if dark else "#e7efff"
    orbit = "#578afb" if dark else "#d4e4ff"
    return svg(widget, f'''<svg width="{size}" height="{int(size * .8)}" viewBox="0 0 320 256">
      <circle fill="{base}" cx="160" cy="134" r="110"/>
      <g fill="none" stroke="{orbit}" stroke-width="1.5">
        <ellipse cx="160" cy="167" rx="155" ry="64"/>
        <ellipse cx="160" cy="167" rx="132" ry="52"/>
      </g>
      <circle fill="#69e2e5" cx="27" cy="134" r="5"/><circle fill="#ffc36a" cx="284" cy="196" r="6"/>
      <path fill="#1542bb" d="M67 155l93-41 93 41v35l-93 44-93-44z"/>
      <path fill="#327aff" d="M67 155l93 41v38l-93-44z"/>
      <path fill="#7ebbff" d="M67 155l93-41 93 41-93 44z"/>
      <path fill="#d0eaff" d="M91 155l69-30 69 30-69 32z"/>
      <path fill="#a5ebff" d="M80 176l20 9v5l-20-9z"/>
      <path fill="#8ec2ff" d="M116 132a34 34 0 0 1-2-68 49 49 0 0 1 96 9 30 30 0 0 1 0 59z"/>
      <path fill="#fff" d="M110 125a34 34 0 0 1-2-68 49 49 0 0 1 96 9 30 30 0 0 1 0 59z"/>
      <path fill="#1e5bed" d="M130 92l30-32 30 32h-19v33h-22V92z"/>
      <path fill="#3b8fff" d="M149 125h22v18h-22zm0 23h22v8h-22z"/>
      <g fill="#b8ecff"><path d="M53 42h3v16h-3zm-6 7h15v3H47zm217 37h3v16h-3zm-6 7h15v3h-15z"/>
      <circle cx="239" cy="32" r="4"/><circle cx="42" cy="84" r="3"/></g>
    </svg>''')


def button(parent, text, command, glyph=None, style="TButton", **kwargs):
    color = {"Primary.TButton": WHITE, "Danger.TButton": RED}.get(style, MUTED)
    if glyph:
        kwargs.update(image=icon(parent, glyph, color), compound="left")
    return ttk.Button(parent, text=text, command=command, style=style, cursor="hand2", **kwargs)


def _tile(root, fill, outline, radius=6):
    # ttk 以平铺方式填充中心。较大的中心块可减少大窗口重绘次数。
    w, h = (192, 120) if radius == 10 else (48, 32)
    return svg(root, f'<svg width="{w}" height="{h}"><rect x=".5" y=".5" width="{w-1}" height="{h-1}" '
                     f'rx="{radius}" fill="{fill}" stroke="{outline}"/></svg>')


def setup(widget):
    root = widget.winfo_toplevel()
    if getattr(root, "_theme_ready", False):
        return
    style = ttk.Style(root)
    style.theme_use("clam")
    root.configure(background=BG)
    root.option_add("*TCombobox*Listbox.font", BODY)
    style.configure(".", font=BODY, foreground=INK, background=WHITE, bordercolor=LINE,
                    lightcolor=WHITE, darkcolor=WHITE, focuscolor=BLUE, selectbackground=BLUE)
    style.configure("Page.TFrame", background=BG)
    style.configure("Muted.TLabel", foreground=MUTED, font=SMALL)
    style.configure("Title.TLabel", font=(FAMILY, 13, "bold"))
    style.configure("Card.TFrame", borderwidth=1, relief="solid")
    surface = _tile(root, WHITE, LINE, 10)
    if surface:
        style.configure("Card.TFrame", background=BG)
        style.element_create("Card.surface", "image", surface, border=11, padding=0, sticky="nsew")
        style.layout("Card.TFrame", [("Card.surface", {"sticky": "nsew"})])
    style.layout("Main.TNotebook.Tab", [])
    style.configure("Main.TNotebook", background=BG, borderwidth=0, tabmargins=0)

    # 图像边框只拉伸中间的纯色部分，按钮宽度随文本和字体变化。
    for name, fill, edge, fg, active, pressed in (
        ("TButton", WHITE, "#ced9e8", INK, "#f3f7fe", "#e3edff"),
        ("Primary.TButton", BLUE, BLUE, WHITE, "#174fd4", "#103fb3"),
        ("Danger.TButton", "#fff6f6", "#f6cbd0", RED, "#ffe8ea", "#ffdce1"),
    ):
        style.configure(name, foreground=fg, background=fill, bordercolor=edge, borderwidth=1,
                        relief="flat", padding=(14, 8), width=0, anchor="center")
        style.map(name, foreground=[("disabled", "#8797ac")],
                  background=[("disabled", "#f1f4f8"), ("pressed", pressed), ("active", active)])
        if surface:
            element = name + ".surface"
            style.element_create(element, "image", _tile(root, fill, edge),
                                 ("disabled", _tile(root, "#f1f4f8", "#e4eaf1")),
                                 ("pressed", _tile(root, pressed, edge)),
                                 ("active", _tile(root, active, edge)),
                                 ("focus", _tile(root, fill, "#75a5ff")), border=7, padding=0, sticky="nsew")
            style.configure(name, background=WHITE)
            style.map(name, background=[])
            style.layout(name, [(element, {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})
            ]})])
    for name in ("TCombobox", "TEntry"):
        style.configure(name, padding=(9, 7), fieldbackground=WHITE, bordercolor="#ced9e8",
                        arrowsize=16, arrowcolor=MUTED, insertcolor=INK)
        style.map(name, bordercolor=[("focus", BLUE), ("active", "#9fb9dd")],
                  fieldbackground=[("disabled", "#f6f8fc"), ("readonly", WHITE)],
                  foreground=[("disabled", "#8897a8"), ("readonly", INK)],
                  selectbackground=[("readonly", WHITE)], selectforeground=[("readonly", INK)])
    style.configure("TCheckbutton", padding=4, indicatormargin=(0, 0, 6, 0))
    style.map("TCheckbutton", background=[("active", WHITE)])
    style.layout("Horizontal.TProgressbar", [("Horizontal.Progressbar.trough", {
        "sticky": "nsew", "children": [("Horizontal.Progressbar.pbar", {"side": "left", "sticky": "ns"})]})])
    style.configure("Horizontal.TProgressbar", background=BLUE, troughcolor="#e8eef6",
                    lightcolor=BLUE, darkcolor=BLUE, borderwidth=0, bordercolor="#e8eef6",
                    arrowsize=8, gripsize=8, sliderlength=8)
    for direction in ("Vertical", "Horizontal"):
        name = direction + ".TScrollbar"
        style.configure(name, arrowsize=11, background="#cdd7e5", troughcolor="#f5f8fc",
                        borderwidth=0, arrowcolor=MUTED, gripcount=0)
        style.map(name, background=[("active", "#acbbcf")])
    style.configure("Files.Treeview", background=WHITE, fieldbackground=WHITE,
                    borderwidth=0, font=BODY, rowheight=36)
    style.map("Files.Treeview", background=[("selected", "#dceaff")],
              foreground=[("selected", "#123f99")])
    style.configure("Files.Treeview.Heading", background="#f2f6fb", foreground=MUTED,
                    font=(FAMILY, 9, "bold"), relief="flat", padding=(10, 8))
    root._theme_ready = True
