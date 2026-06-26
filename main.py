"""
DRB Editor with Icon Manager.
Handles DRB file parsing (STR and TEXI blocks) and icon mapping via sidecar JSON.
"""

import csv
import json
import queue
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

try:
    import ttkbootstrap as tb
    BOOTSTRAP = True
except Exception:
    tb = None
    BOOTSTRAP = False

ICONS_PER_ROW   = 12
LEFT_COL0       = 1
LEFT_STEP       = 164
TOP_ROW0        = 1
TOP_STEP        = 184
DEFAULT_WIDTH   = 160
DEFAULT_HEIGHT  = 180

DRB_MAGIC        = b"DRB\x00"
DRB_HEADER_SIZE  = 16
BLOCK_HDR_SIZE   = 16
UTF16_TERM       = b"\x00\x00"

KEYWORDS = [
    "name","text","label","title","dialog","button","menu","tab",
    "help","scroll","frame","category","icon","caption","prompt",
    "cursor","list","param","texture","magic","status","slot",
]


def icon_default_coords(icon_id: int) -> tuple[int,int,int,int]:
    """Calculates coordinates based on Dark Souls atlas layout rules."""
    col = icon_id % ICONS_PER_ROW
    row = icon_id // ICONS_PER_ROW
    left = LEFT_COL0 if col == 0 else 2 + col * LEFT_STEP
    top  = TOP_ROW0  if row == 0 else 2 + row * TOP_STEP
    return left, top, DEFAULT_WIDTH, DEFAULT_HEIGHT


@dataclass
class StringEntry:
    index: int
    offset: int
    value: str
    original_len: int

    @property
    def ascii_preview(self):
        return self.value.replace("\n"," ").replace("\r"," ")

    def offset_int(self):  return self.offset
    def offset_hex(self):  return f"0x{self.offset:X}"
    def offset_bin(self):  return bin(self.offset)

    def score(self):
        """Scores entry based on probability of being a critical UI element."""
        v = self.value.lower()
        s = 0
        if any(k in v for k in KEYWORDS): s += 3
        if v.startswith(("s","i","d","t","menu","dialog","scroll","frame","icon","text")): s += 2
        if "_" in v: s += 1
        if len(v) <= 32: s += 1
        return s


@dataclass
class IconEntry:
    icon_id:   int
    texture:   str  = "Icon00"
    left_edge: int  = 1
    top_edge:  int  = 1
    width:     int  = DEFAULT_WIDTH
    height:    int  = DEFAULT_HEIGHT

    def as_row(self):
        return [self.icon_id, self.texture, self.left_edge, self.top_edge, self.width, self.height]


class DrbDocument:
    def __init__(self, data: bytes):
        self.data    = bytearray(data)
        self.header  = bytes(data[:DRB_HEADER_SIZE])
        self.entries: list[StringEntry] = []
        self.icons:   list[IconEntry]   = []
        self._blocks:    dict[str, tuple[int,int,int]] = {}
        self._str_table: dict[int,str]  = {}
        self._texi_names: list[str]     = []
        self._scan_blocks()
        self._parse_str()
        self._parse_texi()
        self._build_string_entries()
        self._build_icons()

    def _scan_blocks(self):
        pos, n = DRB_HEADER_SIZE, len(self.data)
        while pos + BLOCK_HDR_SIZE <= n:
            try:
                name     = self.data[pos:pos+4].decode("ascii","replace")
                dsize    = struct.unpack_from("<i", self.data, pos+4)[0]
                count    = struct.unpack_from("<i", self.data, pos+8)[0]
                dstart   = pos + BLOCK_HDR_SIZE
                if dsize < 0 or dstart + dsize > n: break
                self._blocks[name] = (dstart, dsize, count)
                pos = dstart + dsize
            except Exception: break

    def _parse_str(self):
        key = "STR\x00"
        if key not in self._blocks: return
        dstart, dsize, _ = self._blocks[key]
        end, pos = dstart + dsize, dstart
        while pos < end:
            off = pos - dstart
            j   = pos
            while j+2 <= end and not (self.data[j]==0 and self.data[j+1]==0):
                j += 2
            raw = bytes(self.data[pos:j])
            try: text = raw.decode("utf-16-le")
            except: text = ""
            if text: self._str_table[off] = text
            pos = j + 2

    def _parse_texi(self):
        if "TEXI" not in self._blocks: return
        dstart, dsize, count = self._blocks["TEXI"]
        if count <= 0 or dsize <= 0: return
        rsz = dsize // count
        if rsz < 4: return
        pos = dstart
        for _ in range(count):
            if pos+4 > dstart+dsize: break
            off  = struct.unpack_from("<i", self.data, pos)[0]
            name = self._str_table.get(off,"")
            if name: self._texi_names.append(name)
            pos += rsz

    def _build_string_entries(self):
        if "STR\x00" in self._blocks:
            dstart = self._blocks["STR\x00"][0]
            for idx,(off,val) in enumerate(sorted(self._str_table.items())):
                enc = val.encode("utf-16-le") + b"\x00\x00"
                self.entries.append(StringEntry(idx, dstart+off, val, len(enc)))
        else:
            i, idx, n = DRB_HEADER_SIZE, 0, len(self.data)
            while i+2 <= n:
                if self.data[i:i+2] == UTF16_TERM: i+=2; continue
                j = i
                while j+2<=n and not (self.data[j]==0 and self.data[j+1]==0): j+=2
                raw = bytes(self.data[i:j])
                try: txt = raw.decode("utf-16-le").strip("\x00")
                except: txt = ""
                if txt:
                    self.entries.append(StringEntry(idx, i, txt, len(raw)+2))
                    idx += 1
                i = j+2

    def _build_icons(self):
        """Infers icon tracking counts using numeric suffixes found within STR names."""
        tex = self._texi_names[0] if self._texi_names else "Icon00"
        max_id = -1
        for val in self._str_table.values():
            parts = val.replace("-","_").split("_")
            tail  = parts[-1] if parts else ""
            if tail.isdigit():
                max_id = max(max_id, int(tail))

        if max_id >= 0:
            for iid in range(max_id + 1):
                l, t, w, h = icon_default_coords(iid)
                t_name = (self._texi_names[iid // 400] if len(self._texi_names) > iid // 400 else tex)
                self.icons.append(IconEntry(iid, t_name, l, t, w, h))
        else:
            for iid in range(400):
                l, t, w, h = icon_default_coords(iid)
                t_name = (self._texi_names[iid // 396] if len(self._texi_names) > iid // 396 else tex)
                self.icons.append(IconEntry(iid, t_name, l, t, w, h))

    def load_icon_sidecar(self, path: Path):
        sc = path.with_suffix(path.suffix + ".icons.json")
        if not sc.exists(): return
        try:
            with open(sc, encoding="utf-8") as f:
                rows = json.load(f)
            loaded = [IconEntry(
                icon_id   = int(r.get("icon_id",   0)),
                texture   = str(r.get("texture",   "Icon00")),
                left_edge = int(r.get("left_edge", 1)),
                top_edge  = int(r.get("top_edge",  1)),
                width     = int(r.get("width",     DEFAULT_WIDTH)),
                height    = int(r.get("height",    DEFAULT_HEIGHT)),
            ) for r in rows]
            if loaded: self.icons = loaded
        except Exception: pass

    def save_icon_sidecar(self, path: Path):
        sc = path.with_suffix(path.suffix + ".icons.json")
        rows = [{"icon_id":   i.icon_id,
                 "texture":   i.texture,
                 "left_edge": i.left_edge,
                 "top_edge":  i.top_edge,
                 "width":     i.width,
                 "height":    i.height} for i in self.icons]
        with open(sc, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)

    def add_entry(self, value="new_field", offset=None):
        value   = str(value)
        encoded = value.encode("utf-16-le") + UTF16_TERM
        ins     = len(self.data) if offset is None else int(offset)
        if ins < DRB_HEADER_SIZE: ins = len(self.data)
        self.data[ins:ins] = encoded
        self.entries.append(StringEntry(len(self.entries), ins, value, len(encoded)))

    def replace(self, index, new_value):
        e         = self.entries[index]
        old_bytes = e.value.encode("utf-16-le") + UTF16_TERM
        new_bytes = new_value.encode("utf-16-le") + UTF16_TERM
        if len(new_bytes) > len(old_bytes):
            raise ValueError(f"New string ({len(new_bytes)} B) exceeds size layout constraints ({len(old_bytes)} B).")
        start, end = e.offset, e.offset + len(old_bytes)
        self.data[start:end] = new_bytes + b"\x00"*(len(old_bytes)-len(new_bytes))
        e.value = new_value

    def available_textures(self) -> list[str]:
        result, seen = list(self._texi_names), set(self._texi_names)
        for e in self.entries:
            v = e.value.strip()
            if not v or v in seen: continue
            if (v.lower().startswith("icon") or "tex" in v.lower() or v.lower().startswith("menu_")):
                seen.add(v); result.append(v)
        return result or ["Icon00"]

    def add_icon(self, icon_id=None):
        if icon_id is None:
            icon_id = max((i.icon_id for i in self.icons), default=-1) + 1
        icon_id = int(icon_id)
        l, t, w, h = icon_default_coords(icon_id)
        tex = self.available_textures()[0]
        icon = IconEntry(icon_id, tex, l, t, w, h)
        self.icons.append(icon)
        self.icons.sort(key=lambda x: x.icon_id)
        return icon

    def remove_icon(self, icon_id):
        self.icons = [i for i in self.icons if i.icon_id != int(icon_id)]

    @classmethod
    def load(cls, path):
        doc = cls(Path(path).read_bytes())
        doc.load_icon_sidecar(Path(path))
        return doc

    def save(self, path):
        path = Path(path)
        bak  = path.with_suffix(path.suffix + ".bak")
        if path.exists() and not bak.exists():
            bak.write_bytes(path.read_bytes())
        path.write_bytes(bytes(self.data))
        self.save_icon_sidecar(path)

    def restore_backup(self, path):
        path = Path(path)
        bak  = path.with_suffix(path.suffix + ".bak")
        if not bak.exists():
            raise FileNotFoundError("No .bak file found.")
        path.write_bytes(bak.read_bytes())

    def export_csv(self, path):
        with open(path,"w",newline="",encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["index","offset_int","offset_hex","offset_bin","score","value"])
            for e in self.entries:
                w.writerow([e.index,e.offset_int(),e.offset_hex(),e.offset_bin(),e.score(),e.value])

    def export_icons_csv(self, path):
        with open(path,"w",newline="",encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["ID","Texture","Left Edge","Top Edge","Width","Height"])
            for i in self.icons:
                w.writerow(i.as_row())


class LoadWorker(threading.Thread):
    def __init__(self, path, outq):
        super().__init__(daemon=True)
        self.path, self.outq = path, outq

    def run(self):
        try:
            self.outq.put(("ok", DrbDocument.load(self.path)))
        except Exception as e:
            self.outq.put(("err", str(e)))


class DRBEditorApp:
    def __init__(self):
        self.q                   = queue.Queue()
        self.doc: DrbDocument | None = None
        self.path: str | None    = None
        self.current_index: int | None      = None
        self.current_icon_iid: str | None   = None
        self.theme_dark          = True
        self._build_root()
        self._build_ui()
        self._poll_queue()

    def _build_root(self):
        if BOOTSTRAP:
            self.root = tb.Window(themename="darkly")
        else:
            self.root = tk.Tk()
            try: ttk.Style().theme_use("clam")
            except: pass
            self.root.configure(bg="#1e1e1e")
        self.root.title("DRB Editor")
        self.root.geometry("1440x900")
        self.root.minsize(1100, 700)

    def _build_ui(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        top = ttk.Frame(self.root, padding=8)
        top.grid(row=0, column=0, sticky="ew")

        self.btn_open       = ttk.Button(top, text="Open",            command=self.open_file)
        self.btn_save       = ttk.Button(top, text="Save",            command=self.save_file)
        self.btn_save_as    = ttk.Button(top, text="Save As",         command=self.save_file_as)
        self.btn_restore    = ttk.Button(top, text="Restore",         command=self.restore_backup)
        self.btn_export_str = ttk.Button(top, text="Export Strings",  command=self.export_csv)
        self.btn_export_ico = ttk.Button(top, text="Export Icons CSV",command=self.export_icons_csv)
        self.btn_add_str    = ttk.Button(top, text="Add String Field", command=self.add_field)
        self.btn_theme      = ttk.Button(top, text="Toggle Theme",    command=self.toggle_theme)

        for i, b in enumerate([self.btn_open, self.btn_save, self.btn_save_as,
                                self.btn_restore, self.btn_export_str,
                                self.btn_export_ico, self.btn_add_str,
                                self.btn_theme]):
            b.grid(row=0, column=i, padx=3)

        self.search_var   = tk.StringVar()
        self.filter_var   = tk.StringVar(value="all")
        self.offset_mode  = tk.StringVar(value="hex")

        ttk.Label(top, text="Search").grid(row=1,column=0,padx=(0,4),pady=(8,0),sticky="w")
        se = ttk.Entry(top, textvariable=self.search_var, width=26)
        se.grid(row=1, column=1, padx=4, pady=(8,0), sticky="w")
        se.bind("<KeyRelease>", lambda e: self.refresh_strings())

        ttk.Label(top, text="Filter").grid(row=1,column=2,padx=(8,4),pady=(8,0),sticky="w")
        fc = ttk.Combobox(top, textvariable=self.filter_var, values=["all","high-score","short","long"], width=11, state="readonly")
        fc.grid(row=1, column=3, padx=4, pady=(8,0), sticky="w")
        fc.bind("<<ComboboxSelected>>", lambda e: self.refresh_strings())

        ttk.Label(top, text="Offsets").grid(row=1,column=4,padx=(8,4),pady=(8,0),sticky="w")
        oc = ttk.Combobox(top, textvariable=self.offset_mode, values=["int","hex","bin"], width=7, state="readonly")
        oc.grid(row=1, column=5, padx=4, pady=(8,0), sticky="w")
        oc.bind("<<ComboboxSelected>>", lambda e: self.refresh_strings())

        pf = ttk.Frame(self.root, padding=(8,0,8,6))
        pf.grid(row=1, column=0, sticky="ew")
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(pf, textvariable=self.status_var).grid(row=0,column=0,sticky="w")
        self.progress = ttk.Progressbar(pf, mode="indeterminate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=12)
        pf.columnconfigure(1, weight=1)

        main = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0,8))

        left_frame = ttk.Frame(main, padding=8)
        notebook   = ttk.Notebook(main)
        main.add(left_frame, weight=2)
        main.add(notebook,   weight=5)

        ttk.Label(left_frame, text="Strings").pack(anchor="w")
        self.listbox = tk.Listbox(left_frame, activestyle="dotbox", height=30)
        self.listbox.pack(fill="both", expand=True, pady=(4,0))
        self.listbox.bind("<<ListboxSelect>>", self.on_select_string)

        self.string_tab = ttk.Frame(notebook, padding=8)
        self.icon_tab   = ttk.Frame(notebook, padding=6)
        notebook.add(self.string_tab, text="Strings")
        notebook.add(self.icon_tab,   text="Icons")

        self._build_string_tab()
        self._build_icon_tab()
        self._set_theme()

    def _build_string_tab(self):
        tab = self.string_tab
        tab.columnconfigure(1, weight=1)
        ttk.Label(tab, text="Selected entry").grid(row=0,column=0,columnspan=2,sticky="w")
        self.string_vars = {k: tk.StringVar() for k in ["index","offset","value","score","length"]}
        for r, key in enumerate(["index","offset","score","length","value"], start=1):
            ttk.Label(tab, text=key.capitalize()).grid(row=r,column=0,sticky="w",pady=4)
            ent = ttk.Entry(tab, textvariable=self.string_vars[key])
            ent.grid(row=r, column=1, sticky="ew", pady=4)
            if key != "value": ent.state(["readonly"])
        ttk.Button(tab, text="Apply Change", command=self.apply_string_change).grid(row=6, column=0, columnspan=2, sticky="ew", pady=(8,4))
        ttk.Label(tab, text="Details").grid(row=7,column=0,columnspan=2,sticky="w",pady=(8,4))
        self.details = tk.Text(tab, height=18, wrap="word")
        self.details.grid(row=8, column=0, columnspan=2, sticky="nsew")
        tab.rowconfigure(8, weight=1)

    def _build_icon_tab(self):
        tab = self.icon_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(tab)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0,4))

        self.game_dir_var = tk.StringVar(value="No file loaded")
        ttk.Label(toolbar, text="File:").pack(side="left")
        ttk.Label(toolbar, textvariable=self.game_dir_var, foreground="#7ec8e3").pack(side="left", padx=(4,16))

        ttk.Button(toolbar, text="Browse",  command=self.open_file).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Save",    command=self.save_file).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Restore", command=self.restore_backup).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Export Icons CSV", command=self.export_icons_csv).pack(side="left", padx=2)

        ttk.Label(toolbar, text="  Icon ID:").pack(side="left", padx=(16,2))
        self.new_icon_id_var = tk.StringVar(value="0")
        ttk.Entry(toolbar, textvariable=self.new_icon_id_var, width=8).pack(side="left")
        ttk.Button(toolbar, text="Add Icon", command=self.add_icon).pack(side="left", padx=4)

        cols = ("ID", "Texture", "Left Edge", "Top Edge", "Width", "Height")
        tree_frame = ttk.Frame(tab)
        tree_frame.grid(row=1, column=0, sticky="nsew")
        tree_frame.columnconfigure(0, weight=1)
        tree_frame.rowconfigure(0, weight=1)

        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")

        col_widths = {"ID": 60, "Texture": 400, "Left Edge": 90, "Top Edge": 80, "Width": 60, "Height": 60}
        for c in cols:
            self.tree.heading(c, text=c, command=lambda _c=c: self._sort_tree(_c))
            self.tree.column(c, width=col_widths.get(c,80), anchor="w", stretch=(c=="Texture"))

        vsb = ttk.Scrollbar(tree_frame, orient="vertical",   command=self.tree.yview)
        hsb = ttk.Scrollbar(tree_frame, orient="horizontal",  command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self.on_select_icon)
        self.tree.bind("<Double-1>", self._on_icon_double_click)

        edit_frame = ttk.LabelFrame(tab, text="Edit Selected Icon", padding=6)
        edit_frame.grid(row=2, column=0, sticky="ew", pady=(6,0))
        tab.rowconfigure(2, weight=0)

        self.icon_vars = {k: tk.StringVar() for k in ["icon_id","texture","left_edge","top_edge","width","height"]}
        field_labels = {"icon_id":"ID", "texture":"Texture", "left_edge":"Left Edge", "top_edge":"Top Edge", "width":"Width", "height":"Height"}

        for col_idx, key in enumerate(["icon_id","texture","left_edge","top_edge","width","height"]):
            edit_frame.columnconfigure(col_idx*2+1, weight=1 if key=="texture" else 0)
            ttk.Label(edit_frame, text=field_labels[key]+":").grid(row=0, column=col_idx*2, sticky="e", padx=(8,2))
            if key == "texture":
                self.texture_combo = ttk.Combobox(edit_frame, textvariable=self.icon_vars[key], values=[], width=22)
                self.texture_combo.grid(row=0, column=col_idx*2+1, sticky="ew", padx=2)
            else:
                w = 10 if key in ("left_edge","top_edge") else 6
                ent = ttk.Entry(edit_frame, textvariable=self.icon_vars[key], width=w)
                ent.grid(row=0, column=col_idx*2+1, sticky="ew", padx=2)
                if key == "icon_id": ent.state(["readonly"])

        btn_row = ttk.Frame(edit_frame)
        btn_row.grid(row=1, column=0, columnspan=12, sticky="w", pady=(6,0))
        ttk.Button(btn_row, text="Apply Change", command=self.apply_icon_change).pack(side="left", padx=2)
        ttk.Button(btn_row, text="Remove Selected", command=self.remove_icon).pack(side="left", padx=2)
        ttk.Button(btn_row, text="Reset Coords to Default", command=self._reset_icon_coords).pack(side="left", padx=2)

        sf2 = ttk.Frame(tab)
        sf2.grid(row=3, column=0, sticky="ew", pady=(4,0))
        ttk.Label(sf2, text="Search icons:").pack(side="left")
        self.icon_search_var = tk.StringVar()
        ise = ttk.Entry(sf2, textvariable=self.icon_search_var, width=24)
        ise.pack(side="left", padx=4)
        ise.bind("<KeyRelease>", lambda e: self.refresh_icons())
        ttk.Button(sf2, text="Clear", command=lambda:(self.icon_search_var.set(""), self.refresh_icons())).pack(side="left")
        self._sort_col = "ID"
        self._sort_rev = False

    def _set_theme(self):
        bg = "#1f1f1f" if self.theme_dark else "#f2f2f2"
        fg = "#eaeaea" if self.theme_dark else "#222222"
        if not BOOTSTRAP:
            self.root.configure(bg=bg)
        try: ttk.Style().configure("TLabel", foreground=fg)
        except: pass

    def toggle_theme(self):
        self.theme_dark = not self.theme_dark
        if BOOTSTRAP:
            self.root.style.theme_use("darkly" if self.theme_dark else "flatly")
        self._set_theme()

    def open_file(self):
        path = filedialog.askopenfilename(filetypes=[("DRB files","*.drb"),("All files","*.*")])
        if not path: return
        self.path = path
        self.status_var.set("Loading…")
        self.progress.start(12)
        self.btn_open.state(["disabled"])
        LoadWorker(path, self.q).start()

    def save_file(self):
        if not self.doc or not self.path: return self.save_file_as()
        try:
            self.apply_string_change(silent=True)
            self.apply_icon_change(silent=True)
            self.doc.save(self.path)
            self.status_var.set("Saved.")
            messagebox.showinfo("Saved", "File saved.\nIcon table written to .icons.json sidecar.")
        except Exception as e:
            messagebox.showerror("Save error", str(e))

    def save_file_as(self):
        if not self.doc: return
        path = filedialog.asksaveasfilename(defaultextension=".drb", filetypes=[("DRB files","*.drb"),("All files","*.*")])
        if not path: return
        try:
            self.apply_string_change(silent=True)
            self.apply_icon_change(silent=True)
            self.doc.save(path)
            self.path = path
            self.status_var.set("Saved.")
            messagebox.showinfo("Saved", f"Saved to:\n{path}")
        except Exception as e:
            messagebox.showerror("Save error", str(e))

    def restore_backup(self):
        if not self.doc or not self.path: return
        if not messagebox.askyesno("Restore", "Restore from .bak backup and reload?"): return
        try:
            self.doc.restore_backup(self.path)
            self.status_var.set("Backup restored. Reloading…")
            self.progress.start(12)
            self.btn_open.state(["disabled"])
            LoadWorker(self.path, self.q).start()
        except Exception as e:
            messagebox.showerror("Restore error", str(e))

    def add_field(self):
        if not self.doc:
            messagebox.showwarning("No file","Open a DRB file first."); return
        name = simpledialog.askstring("Add string field", "Enter new field name:", parent=self.root)
        if name is None: return
        try:
            self.doc.add_entry(name)
            self.refresh_strings()
            self.status_var.set("String field added.")
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def export_csv(self):
        if not self.doc: return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV","*.csv")])
        if not path: return
        try: self.doc.export_csv(path); messagebox.showinfo("Exported","Strings CSV exported.")
        except Exception as e: messagebox.showerror("Error", str(e))

    def export_icons_csv(self):
        if not self.doc: return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV","*.csv")])
        if not path: return
        try: self.doc.export_icons_csv(path); messagebox.showinfo("Exported","Icons CSV exported.")
        except Exception as e: messagebox.showerror("Error", str(e))

    def add_icon(self):
        if not self.doc:
            messagebox.showwarning("No file","Open a DRB file first."); return
        raw = self.new_icon_id_var.get().strip()
        try: icon_id = int(raw)
        except ValueError:
            messagebox.showerror("Invalid","Icon ID must be an integer."); return
        try:
            icon = self.doc.add_icon(icon_id)
            self.refresh_icons()
            for iid in self.tree.get_children():
                if self.tree.item(iid,"values")[0] == str(icon.icon_id):
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
                    break
            self.status_var.set(f"Icon {icon_id} added.")
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def remove_icon(self):
        if not self.doc: return
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("No selection","Select an icon first."); return
        vals    = self.tree.item(sel[0],"values")
        icon_id = int(vals[0])
        if not messagebox.askyesno("Remove icon", f"Remove icon ID {icon_id}?"): return
        self.doc.remove_icon(icon_id)
        self.current_icon_iid = None
        self._clear_icon_editor()
        self.refresh_icons()
        self.status_var.set(f"Icon {icon_id} removed.")

    def _reset_icon_coords(self):
        raw = self.icon_vars["icon_id"].get().strip()
        if not raw: return
        try: iid = int(raw)
        except: return
        l, t, w, h = icon_default_coords(iid)
        self.icon_vars["left_edge"].set(str(l))
        self.icon_vars["top_edge"].set(str(t))
        self.icon_vars["width"].set(str(w))
        self.icon_vars["height"].set(str(h))

    def apply_string_change(self, silent=False):
        if not self.doc or self.current_index is None: return
        new_val = self.string_vars["value"].get()
        try:
            self.doc.replace(self.current_index, new_val)
            self.refresh_strings()
            if not silent: messagebox.showinfo("Updated","String entry updated.")
        except Exception as e:
            if not silent: messagebox.showerror("Error", str(e))

    def apply_icon_change(self, silent=False):
        if not self.doc or not self.tree.selection(): return
        sel  = self.tree.selection()[0]
        vals = self.tree.item(sel,"values")
        icon_id = int(vals[0])
        icon = next((i for i in self.doc.icons if i.icon_id == icon_id), None)
        if icon is None: return
        try:
            icon.texture   = self.icon_vars["texture"].get().strip()   or icon.texture
            icon.left_edge = int(self.icon_vars["left_edge"].get() or icon.left_edge)
            icon.top_edge  = int(self.icon_vars["top_edge"].get()  or icon.top_edge)
            icon.width     = int(self.icon_vars["width"].get()     or icon.width)
            icon.height    = int(self.icon_vars["height"].get()    or icon.height)
            self.refresh_icons()
            for iid in self.tree.get_children():
                if self.tree.item(iid,"values")[0] == str(icon_id):
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
                    break
            if not silent: messagebox.showinfo("Updated","Icon updated.")
        except Exception as e:
            if not silent: messagebox.showerror("Error", str(e))

    def _poll_queue(self):
        try:
            msg = self.q.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll_queue); return
        kind, payload = msg
        self.progress.stop()
        self.btn_open.state(["!disabled"])
        if kind == "ok":
            self.doc = payload
            self.current_index    = None
            self.current_icon_iid = None
            self.refresh_all()
            tex = len(self.doc.available_textures())
            self.status_var.set(f"Loaded — {len(self.doc.entries)} strings, {len(self.doc.icons)} icons, {tex} textures.")
            self._set_header_info()
            if self.path: self.game_dir_var.set(self.path)
        else:
            self.status_var.set("Load failed.")
            messagebox.showerror("Load error", payload)
        self.root.after(100, self._poll_queue)

    def _visible_entries(self):
        q    = self.search_var.get().strip().lower()
        filt = self.filter_var.get()
        out  = []
        for e in self.doc.entries:
            t = e.value.lower(); ok = True
            if q and q not in t: ok = False
            if filt=="high-score" and e.score()<4:   ok = False
            elif filt=="short"  and len(e.value)>=18: ok = False
            elif filt=="long"   and len(e.value)<18:  ok = False
            if ok: out.append(e)
        return out

    def _visible_icons(self):
        q = self.icon_search_var.get().strip().lower()
        if not q: return list(self.doc.icons)
        return [i for i in self.doc.icons if q in str(i.icon_id) or q in i.texture.lower()]

    def refresh_all(self):
        self.refresh_strings()
        self.refresh_icons()

    def refresh_strings(self):
        self.listbox.delete(0, tk.END)
        if not self.doc: return
        vis  = self._visible_entries()
        mode = self.offset_mode.get()
        for e in vis:
            off = (str(e.offset_int()) if mode=="int" else e.offset_bin() if mode=="bin" else e.offset_hex())
            px  = "★" if e.score()>=4 else " "
            self.listbox.insert(tk.END, f"{px} {e.index:04d} | {off} | {e.ascii_preview[:88]}")
        self.status_var.set(f"Entries: {len(self.doc.entries)} | Icons: {len(self.doc.icons)} | Visible strings: {len(vis)}")

    def refresh_icons(self):
        if not self.doc: return
        textures = self.doc.available_textures()
        try: self.texture_combo["values"] = textures
        except: pass

        prev_id = None
        if self.tree.selection():
            v = self.tree.item(self.tree.selection()[0], "values")
            if v: prev_id = v[0]

        self.tree.delete(*self.tree.get_children())
        for ic in self._visible_icons():
            self.tree.insert("", tk.END, values=(ic.icon_id, ic.texture, ic.left_edge, ic.top_edge, ic.width, ic.height))

        if prev_id:
            for iid in self.tree.get_children():
                if self.tree.item(iid,"values")[0] == prev_id:
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
                    break

    def _sort_tree(self, col):
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col, self._sort_rev = col, False
        numeric = col in ("ID","Left Edge","Top Edge","Width","Height")
        items   = [(self.tree.set(k, col), k) for k in self.tree.get_children("")]
        items.sort(key=lambda t: (int(t[0]) if numeric else t[0].lower()), reverse=self._sort_rev)
        for idx, (_, k) in enumerate(items):
            self.tree.move(k, "", idx)

    def on_select_string(self, event=None):
        if not self.doc: return
        sel = self.listbox.curselection()
        if not sel: return
        vis = self._visible_entries()
        idx = sel[0]
        if idx >= len(vis): return
        e = vis[idx]
        self.current_index = e.index
        self.string_vars["index"].set(str(e.index))
        self.string_vars["offset"].set(f"{e.offset} / 0x{e.offset:X} / {bin(e.offset)}")
        self.string_vars["value"].set(e.value)
        self.string_vars["score"].set(str(e.score()))
        self.string_vars["length"].set(str(len(e.value)))
        self._show_string_details(e)

    def on_select_icon(self, event=None):
        if not self.doc: return
        sel = self.tree.selection()
        if not sel: return
        self.current_icon_iid = sel[0]
        vals = self.tree.item(sel[0], "values")
        if not vals: return
        icon_id = int(vals[0])
        icon    = next((i for i in self.doc.icons if i.icon_id == icon_id), None)
        if icon is None: return
        self.icon_vars["icon_id"].set(str(icon.icon_id))
        self.icon_vars["texture"].set(icon.texture)
        self.icon_vars["left_edge"].set(str(icon.left_edge))
        self.icon_vars["top_edge"].set(str(icon.top_edge))
        self.icon_vars["width"].set(str(icon.width))
        self.icon_vars["height"].set(str(icon.height))

    def _on_icon_double_click(self, event=None):
        try: self.texture_combo.focus_set()
        except: pass

    def _show_string_details(self, e: StringEntry):
        self.details.delete("1.0", tk.END)
        self.details.insert(tk.END, f"Index    : {e.index}\n")
        self.details.insert(tk.END, f"Offset   : {e.offset_int()} / {e.offset_hex()} / {e.offset_bin()}\n")
        self.details.insert(tk.END, f"Score    : {e.score()}\n")
        self.details.insert(tk.END, f"Byte len : {e.original_len}\n")
        self.details.insert(tk.END, f"Value    : {e.value!r}\n")

    def _clear_icon_editor(self):
        for k in self.icon_vars: self.icon_vars[k].set("")

    def _set_header_info(self):
        if not self.doc: return
        magic  = self.doc.header[:4].decode("ascii","replace")
        unk    = self.doc.header[4:16].hex(" ")
        blocks = ", ".join(self.doc._blocks.keys())
        self.details.delete("1.0", tk.END)
        self.details.insert(tk.END, f"Magic        : {magic}\n")
        self.details.insert(tk.END, f"Header[4:16] : {unk}\n")
        self.details.insert(tk.END, f"DRB sections : {blocks}\n")
        self.details.insert(tk.END, f"Strings      : {len(self.doc.entries)}\n")
        self.details.insert(tk.END, f"Icons        : {len(self.doc.icons)}\n")
        self.details.insert(tk.END, f"Textures     : {len(self.doc.available_textures())}\n")

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    DRBEditorApp().run()