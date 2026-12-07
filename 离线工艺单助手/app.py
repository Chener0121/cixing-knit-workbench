"""Windows 本地工艺单复核窗口。以 python app.py 或 pythonw app.py 启动。"""

import math
import queue
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

import workflow


SAMPLE = Path(r"E:\cixingzb\696b43a1d763d7d08370cb8160af49f7.jpg")
ENGINES = {"RapidOCR": "rapid", "Windows OCR": "windows"}
PARTS = {"前片下摆": "front", "后片下摆": "back", "袖口": "sleeve"}
MACHINE = "H3 · 7 针 · 52 英寸 · 三系统 · 无起底板 · 1×1 矩形罗纹"


def plain(value):
    return "" if value is None else str(value)


def shown_box(item):
    return item.get("upright_box") or item.get("box")


class PaperView(ttk.Frame):
    def __init__(self, parent, pick_line, mark_region):
        super().__init__(parent)
        self.pick_line, self.mark_region = pick_line, mark_region
        self.image = self.photo = self.selected = self.corner = self.render_task = None
        self.lines = []
        self.scale, self.fit_mode, self.marking = 1.0, True, False
        self.ox = self.oy = 0
        self.scroll_positions = {}
        top = ttk.Frame(self)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.zoom_text = tk.StringVar(value="原始工艺单")
        ttk.Label(top, textvariable=self.zoom_text).pack(side="left")
        for label, op in (("适应", self.fit), ("－", lambda: self.zoom(.8)), ("＋", lambda: self.zoom(1.25))):
            ttk.Button(top, text=label, width=5, command=op).pack(side="right", padx=2)
        self.boxes_visible = tk.BooleanVar()
        ttk.Checkbutton(top, text="显示文字框", variable=self.boxes_visible, command=self.schedule).pack(side="right", padx=8)
        self.canvas = tk.Canvas(self, bg="#e5e9e5", highlightthickness=0, width=400, height=360)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hbar.grid(row=2, column=0, sticky="ew")
        self.vbar.grid(row=1, column=1, sticky="ns")
        self.canvas.configure(xscrollcommand=lambda a,b: self._scroll(self.hbar,a,b),
                              yscrollcommand=lambda a,b: self._scroll(self.vbar,a,b))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.canvas.bind("<Configure>", self._resize)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Control-MouseWheel>", lambda e: self.zoom(1.25 if e.delta > 0 else .8))
        self.canvas.bind("<Escape>", lambda _e: self.cancel_mark())
        self.hint = tk.StringVar(value="打开工艺单后，可在这里查看原图。")
        ttk.Label(self, textvariable=self.hint).grid(row=3, column=0, columnspan=2, sticky="w", pady=(5,0))

    def _scroll(self, bar, a, b):
        bar.set(a, b)
        if self.scroll_positions.get(bar) != (a,b):
            self.scroll_positions[bar] = (a,b)
            self.schedule()

    def schedule(self):
        if self.render_task is None:
            self.render_task = self.after_idle(self._render)

    def load(self, path):
        with Image.open(path) as im:
            self.image = ImageOps.exif_transpose(im).convert("RGB")
        self.selected, self.lines = None, []
        self.cancel_mark()
        self.fit()

    def cancel_mark(self):
        self.marking, self.corner = False, None
        self.canvas.configure(cursor="")
        self.canvas.delete("rubber")
        self.hint.set("点文字框查看原文。按住 Ctrl 滚轮缩放。")

    def begin_mark(self):
        if self.image is None:
            return
        self.marking = True
        self.canvas.configure(cursor="crosshair")
        self.canvas.focus_set()
        self.hint.set("按住左键框选手写或漏识区域。Esc 取消。")

    def _resize(self, _event):
        if self.image is not None:
            if self.fit_mode:
                self.fit()
            else:
                self._geometry()
        self.schedule()

    def _wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def fit(self):
        if self.image is None:
            return
        w, h = self.image.size
        self.scale = max(.03, min(max(1,self.canvas.winfo_width()-8)/w,
                                  max(1,self.canvas.winfo_height()-8)/h, 2.5))
        self.fit_mode = True
        self._geometry()
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)

    def _geometry(self):
        w, h = self.image.size
        vw,vh = self.canvas.winfo_width(),self.canvas.winfo_height()
        self.ox,self.oy = max(0,(vw-w*self.scale)/2),max(0,(vh-h*self.scale)/2)
        self.canvas.configure(scrollregion=(0,0,max(vw,w*self.scale),max(vh,h*self.scale)))
        self.zoom_text.set(f"{w} × {h}   ·   {self.scale:.0%}")
        self.schedule()

    def _center(self, x, y):
        vw,vh = self.canvas.winfo_width(),self.canvas.winfo_height()
        w,h = self.image.size
        self.canvas.xview_moveto(max(0, self.ox+x*self.scale-vw/2)/max(vw,w*self.scale))
        self.canvas.yview_moveto(max(0, self.oy+y*self.scale-vh/2)/max(vh,h*self.scale))
        self.schedule()

    def zoom(self, factor):
        if self.image is None:
            return
        x,y = self._point(self.canvas.winfo_width()/2,self.canvas.winfo_height()/2)
        self.scale = min(5,max(.03,self.scale*factor))
        self.fit_mode = False
        self._geometry()
        self._center(x,y)
        return "break"

    def focus_box(self, box, enlarge=True):
        self.selected = box
        if box and self.image is not None and enlarge:
            x,y,r,b = box
            self.scale = max(.03,min(2.5,self.canvas.winfo_width()*.83/max(1,r-x),
                                      self.canvas.winfo_height()*.55/max(1,b-y)))
            self.fit_mode = False
            self._geometry()
            self._center((x+r)/2,(y+b)/2)
        self.schedule()

    def _point(self, sx, sy):
        return ((self.canvas.canvasx(sx)-self.ox)/self.scale,
                (self.canvas.canvasy(sy)-self.oy)/self.scale)

    def _coords(self, box):
        x,y,r,b = box
        return (self.ox+x*self.scale,self.oy+y*self.scale,self.ox+r*self.scale,self.oy+b*self.scale)

    def _rect(self, box, color, width, tag):
        self.canvas.create_rectangle(*self._coords(box),outline=color,width=width,tags=tag)

    def _render(self):
        self.render_task = None
        if self.image is None:
            return
        c = self.canvas
        vw,vh = max(1,c.winfo_width()),max(1,c.winfo_height())
        w,h = self.image.size
        x,y = self._point(0,0)
        r,b = self._point(vw,vh)
        crop = (max(0,math.floor(x)),max(0,math.floor(y)),min(w,math.ceil(r)),min(h,math.ceil(b)))
        c.delete("paper")
        if crop[2] <= crop[0] or crop[3] <= crop[1]:
            return
        piece = self.image.crop(crop)
        size = (max(1,round(piece.width*self.scale)),max(1,round(piece.height*self.scale)))
        self.photo = ImageTk.PhotoImage(piece.resize(size,Image.Resampling.BILINEAR),master=c)
        c.create_image(*self._coords(crop)[:2],image=self.photo,anchor="nw",tags="paper")
        if self.boxes_visible.get():
            for item in self.lines:
                box = shown_box(item)
                if box and box[2]>=x and box[0]<=r and box[3]>=y and box[1]<=b:
                    self._rect(box,"#328476",1,"paper")
        if self.selected:
            self._rect(self.selected,"#c84b19",3,"paper")
        c.tag_raise("rubber")

    def _press(self,event):
        if self.image is None:
            return
        self.canvas.focus_set()
        x,y = self._point(event.x,event.y)
        if self.marking:
            self.corner = (x,y)
            return
        hits = []
        for i,item in enumerate(self.lines):
            box = shown_box(item)
            if box and box[0]<=x<=box[2] and box[1]<=y<=box[3]:
                hits.append(((box[2]-box[0])*(box[3]-box[1]),i))
        if hits:
            self.pick_line(min(hits)[1])

    def _drag(self,event):
        if self.corner:
            self.canvas.delete("rubber")
            self._rect((*self.corner,*self._point(event.x,event.y)),"#bb541a",2,"rubber")

    def _release(self,event):
        if not self.corner:
            return
        x,y = self.corner
        r,b = self._point(event.x,event.y)
        w,h = self.image.size
        box = [max(0,round(min(x,r))),max(0,round(min(y,b))),
               min(w,round(max(x,r))),min(h,round(max(y,b)))]
        self.cancel_mark()
        if box[2]-box[0]>=2 and box[3]-box[1]>=2:
            self.focus_box(box,False)
            self.mark_region(box)


def tree(parent, columns, height=8):
    wrapper = ttk.Frame(parent)
    wrapper.columnconfigure(0,weight=1)
    wrapper.rowconfigure(0,weight=1)
    view = ttk.Treeview(wrapper,columns=[c[0] for c in columns],show="headings",selectmode="browse",height=height)
    view.grid(row=0,column=0,sticky="nsew")
    for key,title,width in columns:
        view.heading(key,text=title)
        view.column(key,width=width,minwidth=35,stretch=True)
    bar = ttk.Scrollbar(wrapper,orient="vertical",command=view.yview)
    bar.grid(row=0,column=1,sticky="ns")
    view.configure(yscrollcommand=bar.set)
    return wrapper,view


class App:
    def __init__(self,root):
        self.root = root
        root.title("离线工艺单助手")
        width=min(1250,root.winfo_screenwidth()-45)
        height=min(790,root.winfo_screenheight()-90)
        root.geometry(f"{width}x{height}")
        root.minsize(min(880,width),min(610,height))
        self.sheet = None
        self.working = False
        self.messages = queue.Queue()
        self.fields = {}
        self.drafts = {}
        self.edit_key = None
        self.note_box = None
        self.path = None
        base = ttk.Frame(root,padding=12)
        base.pack(fill="both",expand=True)
        top = ttk.Frame(base)
        top.pack(fill="x",pady=(0,10))
        ttk.Label(top,text="工艺单复核",font=("Microsoft YaHei UI",16,"bold")).pack(side="left",padx=(0,18))
        self.open_button = ttk.Button(top,text="打开图片…",command=self.browse)
        self.open_button.pack(side="left",padx=3)
        self.sample_button = ttk.Button(top,text="打开真实示例",command=lambda:self.start(SAMPLE))
        self.sample_button.pack(side="left",padx=3)
        ttk.Label(top,text="识别引擎").pack(side="left",padx=(16,3))
        self.engine = tk.StringVar(value="RapidOCR")
        self.engine_menu = ttk.Combobox(top,textvariable=self.engine,values=list(ENGINES),width=13,state="readonly")
        self.engine_menu.pack(side="left")
        self.again = ttk.Button(top,text="重新识别",command=lambda:self.start(self.path) if self.path else None)
        self.again.pack(side="left",padx=5)
        self.progress = ttk.Progressbar(top,mode="indeterminate",length=80)
        self.progress.pack(side="right",padx=3)
        split = ttk.Panedwindow(base,orient="horizontal")
        split.pack(fill="both",expand=True)
        self.paper = PaperView(split,self.pick_line,self.mark_region)
        split.add(self.paper,weight=6)
        right = ttk.Frame(split,padding=(10,0,0,0))
        split.add(right,weight=5)
        self.tabs = ttk.Notebook(right)
        self.tabs.pack(fill="both",expand=True)
        self.review, self.raw, self.notes, self.terms = [ttk.Frame(self.tabs,padding=8) for _ in range(4)]
        for pane,name in zip((self.review,self.raw,self.notes,self.terms),("字段复核","OCR 原文","手写补录","术语库")):
            self.tabs.add(pane,text=name)
        self.make_fields()
        self.make_raw()
        self.make_notes()
        self.make_terms()
        exports = ttk.Frame(right)
        exports.pack(fill="x",pady=(8,0))
        ttk.Button(exports,text="导出审核 JSON",command=self.save_review).pack(side="left")
        ttk.Button(exports,text="导出 CXC…",command=self.save_cxc).pack(side="right")
        self.part = tk.StringVar(value="前片下摆")
        ttk.Combobox(exports,textvariable=self.part,values=list(PARTS),width=8,state="readonly").pack(side="right",padx=4)
        ttk.Label(right,text=MACHINE,foreground="#42675a").pack(anchor="e",pady=(3,0))
        self.status = tk.StringVar(value="打开一张工艺单，或使用随附的 TCXWW3033 M 码规格表示例。")
        ttk.Label(base,textvariable=self.status,anchor="w").pack(fill="x",pady=(8,0))
        self.refresh_terms()
        self.root.protocol("WM_DELETE_WINDOW",self.close)
        self.root.after(120,self.poll)

    def make_fields(self):
        self.summary = tk.StringVar(value="尚未载入工艺单")
        ttk.Label(self.review,textvariable=self.summary).pack(anchor="w",pady=(0,5))
        fr,self.field_view = tree(self.review,[("label","字段",142),("value","当前值",116),("state","复核",66)],9)
        fr.pack(fill="both",expand=True)
        self.field_view.bind("<<TreeviewSelect>>",lambda _e:self.show_field())
        self.entry_label = tk.StringVar(value="字段值")
        ttk.Label(self.review,textvariable=self.entry_label).pack(anchor="w",pady=(8,1))
        row = ttk.Frame(self.review)
        row.pack(fill="x")
        self.field_value = tk.StringVar()
        self.field_value.trace_add("write",self.remember_draft)
        self.value_entry = ttk.Entry(row,textvariable=self.field_value)
        self.value_entry.pack(fill="x",expand=True,side="left")
        self.value_entry.bind("<Return>",lambda _e:self.confirm())
        ttk.Button(row,text="保存并确认",command=self.confirm).pack(side="right",padx=(5,0))
        self.evidence = tk.Text(self.review,height=4,wrap="word",padx=5,pady=4,relief="flat",
                                bg="#f0f4ef",fg="#223d30",font=("Microsoft YaHei UI",9),state="disabled")
        self.evidence.pack(fill="x",pady=(5,1))
        self._text(self.evidence,"选中字段后，可查看原始 OCR 文字和对应图框。")

    def make_raw(self):
        ttk.Label(self.raw,text="选择识别行可定位原图。").pack(anchor="w",pady=(0,5))
        fr,self.raw_view = tree(self.raw,[("no","行",37),("text","识别文字",306),("score","置信度",57)])
        fr.pack(fill="both",expand=True)
        self.raw_view.bind("<<TreeviewSelect>>",lambda _e:self.show_line())
        self.raw_detail = tk.Text(self.raw,height=4,wrap="word",relief="flat",padx=4,pady=4,state="disabled")
        self.raw_detail.pack(fill="x",pady=4)
        self.raw_gloss = tk.StringVar()
        ttk.Label(self.raw,textvariable=self.raw_gloss,wraplength=360,foreground="#365c49").pack(anchor="w")
        ttk.Button(self.raw,text="用选中文字建立术语",command=self.line_term).pack(anchor="w")

    def make_notes(self):
        fr,self.note_view = tree(self.notes,[("text","已补录文字",220),("box","区域",120)])
        fr.pack(fill="both",expand=True)
        self.note_view.bind("<<TreeviewSelect>>",lambda _e:self.show_note())
        self.note_location = tk.StringVar(value="整页文字记录")
        row=ttk.Frame(self.notes); row.pack(fill="x",pady=(7,3))
        ttk.Button(row,text="框选原图区域",command=self.begin_mark).pack(side="left")
        ttk.Button(row,text="清除选框",command=lambda:self.mark_region(None)).pack(side="left",padx=3)
        ttk.Label(self.notes,textvariable=self.note_location).pack(anchor="w")
        self.note_entry = tk.Text(self.notes,height=4,wrap="word",relief="solid",borderwidth=1,font=("Microsoft YaHei UI",10))
        self.note_entry.pack(fill="x",pady=4)
        ttk.Button(self.notes,text="保存补录",command=self.add_note).pack(anchor="e")

    def make_terms(self):
        self.hit_count = tk.StringVar(value="本单命中 0 条")
        ttk.Label(self.terms,textvariable=self.hit_count).pack(anchor="w")
        fr,self.hit_view = tree(self.terms,[("raw","原词",92),("meaning","释义",90),("source","本单原文",146)],3)
        fr.pack(fill="x",pady=(2,8))
        self.hit_view.bind("<<TreeviewSelect>>",lambda _e:self.show_hit())
        ttk.Label(self.terms,text="已保存术语").pack(anchor="w")
        fr,self.term_view = tree(self.terms,[("raw","原词／误读",104),("meaning","人工释义",155),("scope","适用范围",95)])
        fr.pack(fill="both",expand=True)
        self.term_view.bind("<<TreeviewSelect>>",lambda _e:self.show_term())
        self.term_vars = [tk.StringVar(),tk.StringVar(),tk.StringVar(value="通用")]
        form = ttk.Frame(self.terms); form.pack(fill="x",pady=(6,0)); form.columnconfigure(1,weight=1)
        for i,(key,v) in enumerate(zip(("原词／误读","人工释义","适用范围"),self.term_vars)):
            ttk.Label(form,text=key).grid(row=i,column=0,sticky="w",padx=(0,5),pady=2)
            if i==2:
                self.scope=ttk.Combobox(form,textvariable=v,values=["通用"])
                self.scope.grid(row=i,column=1,sticky="ew",pady=2)
            else:
                ttk.Entry(form,textvariable=v).grid(row=i,column=1,sticky="ew",pady=2)
        ttk.Button(self.terms,text="保存术语",command=self.add_term).pack(anchor="e",pady=4)

    @staticmethod
    def _text(widget, value):
        widget.configure(state="normal"); widget.delete("1.0","end")
        widget.insert("1.0",value); widget.configure(state="disabled")

    @staticmethod
    def _clear(view):
        for item in view.get_children():
            view.delete(item)

    @staticmethod
    def _selected(view):
        ids=view.selection()
        return ids[0] if ids else None

    def info(self, text):
        self.status.set(text)

    def error(self, title, exc):
        self.info(str(exc))
        messagebox.showerror(title,str(exc),parent=self.root)

    def browse(self):
        path=filedialog.askopenfilename(parent=self.root,title="打开工艺单图片",filetypes=[
            ("工艺单图片","*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp"),("所有文件","*.*")])
        if path:
            self.start(path)

    def start(self,path):
        if self.working:
            return
        if not self.can_leave():
            return
        try:
            self.paper.load(path)
        except Exception as exc:
            self.error("无法打开图片",exc)
            return
        self.path=Path(path)
        self.sheet=None
        self.fields={}
        self.drafts.clear()
        self.edit_key=None
        self.note_box=None
        self.note_location.set("整页文字记录")
        self.note_entry.delete("1.0","end")
        self.entry_label.set("字段值"); self.field_value.set("")
        self.raw_gloss.set(""); self.refresh_hits()
        self._text(self.evidence,"正在识别…"); self._text(self.raw_detail,"")
        for view in (self.field_view,self.raw_view,self.note_view):
            self._clear(view)
        self._busy(True)
        self.summary.set("正在识别…")
        self.info(f"正在用 {self.engine.get()} 识别 {self.path.name}，可先查看原图。")
        self.root.title(f"{self.path.name}  ·  离线工艺单助手")
        def run(filename, engine):
            try: self.messages.put((True,workflow.load_sheet(filename,engine)))
            except Exception as exc: self.messages.put((False,str(exc)))
        threading.Thread(target=run,args=(str(self.path),ENGINES[self.engine.get()]),daemon=True).start()

    def _busy(self,state):
        self.working=state
        for btn in (self.open_button,self.sample_button,self.again):
            btn.state(["disabled"] if state else ["!disabled"])
        self.engine_menu.configure(state="disabled" if state else "readonly")
        if state: self.progress.start(12)
        else: self.progress.stop()

    def poll(self):
        try:
            ok,value=self.messages.get_nowait()
        except queue.Empty:
            pass
        else:
            self._busy(False)
            if ok: self.populate(value)
            else:
                self.summary.set("识别未完成")
                self._text(self.evidence,"可更换识别引擎，再按「重新识别」。")
                self.error("识别未完成",value)
        self.root.after(120,self.poll)

    def populate(self,sheet):
        self.sheet=sheet
        self.fields={f["key"]:f for f in sheet["fields"]}
        self.paper.lines=sheet["ocr"].get("lines",[])
        for f in self.fields.values():
            self.field_view.insert("","end",iid=f["key"],values=self.field_row(f))
        for i,line in enumerate(self.paper.lines):
            score=line.get("confidence")
            raw=line.get("raw_text") or line.get("text","")
            self.raw_view.insert("","end",iid=str(i),values=(i+1,raw,"—" if score is None else f"{score:.0%}"))
        self.refresh_notes()
        self.refresh_hits()
        self.scope.configure(values=["通用",*[f["label"] for f in self.fields.values()]])
        self.count()
        self.tabs.select(self.review)
        self.paper.schedule()
        if self.fields:
            first=next(iter(self.fields))
            self.field_view.selection_set(first)
        self.info(f"{self.path.name}   ·   {sheet['ocr'].get('engine',self.engine.get())}   ·   {len(self.paper.lines)} 行 OCR 原文")

    @staticmethod
    def field_row(f):
        return (f["label"],plain(f.get("value")), "已确认" if f.get("reviewed") else "待复核")

    def count(self):
        confirmed=sum(bool(f.get("reviewed")) for k,f in self.fields.items() if k not in self.drafts)
        pending=len(self.fields)-confirmed-len(self.drafts)
        summary=f"待复核 {pending} 项　·　已确认 {confirmed} 项"
        if self.drafts: summary+=f"　·　待保存 {len(self.drafts)} 项"
        self.summary.set(summary)

    def show_field(self):
        f=self.fields.get(self._selected(self.field_view))
        if not f: return
        self.edit_key=None
        self.entry_label.set(f["label"])
        self.field_value.set(self.drafts.get(f["key"],plain(f.get("value"))))
        self.edit_key=f["key"]
        suggestion=f.get("suggestion")
        values=[f"OCR 原文　{f.get('source') or '未定位到原文'}"]
        if f.get("note"): values.append(str(f["note"]))
        if suggestion:
            values.append(f"术语库建议　{suggestion}")
        self._text(self.evidence,"\n".join(values))
        self.paper.focus_box(f.get("box"))

    def remember_draft(self,*_):
        if not self.edit_key: return
        key=self.edit_key
        f=self.fields[key]
        value=self.field_value.get()
        if value==plain(f.get("value")):
            self.drafts.pop(key,None)
            self.field_view.item(key,values=self.field_row(f))
        else:
            self.drafts[key]=value
            self.field_view.item(key,values=(f["label"],value,"待保存"))
            self.info("可切换字段保留本次草稿，点「保存并确认」写入审核记录。")
        self.count()

    def has_unsaved(self):
        return bool(self.drafts or self.note_entry.get("1.0","end-1c").strip())

    def can_leave(self):
        return not self.has_unsaved() or messagebox.askyesno(
            "尚有未保存内容","有字段修改或手写补录尚未保存。放弃这些草稿并继续？",default="no",parent=self.root)

    def close(self):
        if self.can_leave(): self.root.destroy()

    def ready_for_export(self):
        if not self.sheet:
            self.info("请先打开并识别工艺单。")
            return False
        if self.has_unsaved():
            self.info("请先保存字段草稿和手写补录，再导出。")
            if self.drafts:
                self.tabs.select(self.review)
                key=next(iter(self.drafts))
                self.field_view.selection_set(key); self.field_view.see(key)
                self.value_entry.focus_set()
            else:
                self.tabs.select(self.notes); self.note_entry.focus_set()
            return False
        return True

    def confirm(self):
        f=self.fields.get(self._selected(self.field_view))
        if not f: return
        try: workflow.confirm_field(self.sheet,f["key"],self.field_value.get().strip())
        except Exception as exc: self.error("字段无法确认",exc); return
        self.drafts.pop(f["key"],None)
        self.fields={v["key"]:v for v in self.sheet["fields"]}
        self.field_view.item(f["key"],values=self.field_row(self.fields[f["key"]]))
        self.count(); self.show_field()
        self.info(f"已保存「{f['label']}」的人工核定值。")

    def pick_line(self,index):
        if not self.raw_view.exists(str(index)): return
        self.tabs.select(self.raw)
        self.raw_view.selection_set(str(index))
        self.raw_view.see(str(index))
        self.show_line()

    def show_line(self):
        idx=self._selected(self.raw_view)
        if idx is None or not self.sheet: return
        item=self.paper.lines[int(idx)]
        self._text(self.raw_detail,item.get("raw_text") or item.get("text",""))
        self.paper.focus_box(shown_box(item))
        values=[f"{t['raw']} → {t['meaning']}" for t in self.sheet.get("term_hits",[])
                if t.get("source")==item.get("text")]
        self.raw_gloss.set("术语库　"+"；".join(values) if values else "")

    def line_term(self):
        idx=self._selected(self.raw_view)
        if idx is None: return
        try: text=self.raw_detail.get("sel.first","sel.last")
        except tk.TclError: text=self.raw_detail.get("1.0","end-1c")
        self.term_vars[0].set(text)
        self.term_vars[1].set("")
        self.tabs.select(self.terms)

    def begin_mark(self):
        if not self.sheet: self.info("请先打开并识别工艺单。"); return
        self.paper.begin_mark()

    def mark_region(self,box):
        self.note_box=box
        self.note_location.set(f"正向原图区域　{box}" if box else "整页文字记录")
        self.paper.focus_box(box,False)
        self.tabs.select(self.notes)
        self.note_entry.focus_set()

    def refresh_notes(self):
        self._clear(self.note_view)
        for i,n in enumerate(self.sheet.get("annotations",[])):
            self.note_view.insert("","end",iid=str(i),values=(n["text"],n.get("box") or "整页"))

    def show_note(self):
        idx=self._selected(self.note_view)
        if idx is not None and self.sheet:
            self.paper.focus_box(self.sheet.get("annotations",[])[int(idx)].get("box"))

    def add_note(self):
        if not self.sheet: self.info("请先打开并识别工艺单。"); return
        text=self.note_entry.get("1.0","end-1c").strip()
        if not text: self.info("请输入需要保留的手写内容或说明。"); return
        try: workflow.annotate(self.sheet,text,self.note_box)
        except Exception as exc: self.error("补录保存失败",exc); return
        self.refresh_notes(); self.note_entry.delete("1.0","end")
        self.mark_region(None); self.info("补录已保存。")

    def refresh_terms(self):
        self._clear(self.term_view)
        try:
            for item in workflow.list_terms():
                self.term_view.insert("","end",values=item)
        except Exception as exc: self.info(f"读取术语库失败。{exc}")

    def refresh_hits(self):
        self._clear(self.hit_view)
        hits=self.sheet.get("term_hits",[]) if self.sheet else []
        self.hit_count.set(f"本单命中 {len(hits)} 条")
        for i,item in enumerate(hits):
            self.hit_view.insert("","end",iid=str(i),values=(item["raw"],item["meaning"],item["source"]))

    def show_hit(self):
        idx=self._selected(self.hit_view)
        if idx is not None and self.sheet:
            self.paper.focus_box(self.sheet["term_hits"][int(idx)].get("box"))

    def show_term(self):
        idx=self._selected(self.term_view)
        if idx:
            for v,text in zip(self.term_vars,self.term_view.item(idx,"values")): v.set(text)

    def add_term(self):
        raw,meaning,scope=(v.get().strip() for v in self.term_vars)
        if not raw or not meaning: self.info("请填写原词和人工释义。"); return
        try:
            workflow.add_term(raw,meaning,scope or "通用")
            if self.sheet: workflow.apply_terms(self.sheet)
        except Exception as exc: self.error("术语保存失败",exc); return
        self.refresh_terms(); self.refresh_hits()
        self.show_field(); self.show_line()
        self.info(f"已保存术语「{raw}」。")

    def save_review(self):
        if not self.ready_for_export(): return
        path=filedialog.asksaveasfilename(parent=self.root,title="导出工艺单审核记录",defaultextension=".json",
               filetypes=[("审核记录","*.json")],initialfile=f"{self.path.stem}_审核.json")
        if not path:return
        try: workflow.export_review(self.sheet,path)
        except Exception as exc: self.error("导出审核记录失败",exc); return
        self.info(f"已导出审核记录　{path}")

    def save_cxc(self):
        if not self.ready_for_export(): return
        label=self.part.get()
        part=PARTS[label]
        keys=("gauge",*workflow.PARTS[part])
        required=[self.fields[k] for k in keys]
        pending=[f for f in required if not f.get("reviewed")]
        if pending:
            self.tabs.select(self.review)
            key=pending[0]["key"]
            self.field_view.selection_set(key); self.field_view.see(key)
            self.info("请先复核以下字段："+"、".join(f["label"] for f in pending))
            return
        values="　".join(f"{f['label']} {f['value']}" for f in required)
        if not messagebox.askyesno("核对目标机台",f"导出部位：{label}\n\n已核纸单：{values}\n\n模板配置：{MACHINE}\n\n请核对现场机台的幅宽、系统数及起底方式。是否确认该机型与模板适配？",
                                   default="no",parent=self.root): return
        path=filedialog.asksaveasfilename(parent=self.root,title=f"导出{label}罗纹工艺单",defaultextension=".CXC",
               filetypes=[("恒强工艺单","*.cxc")],initialfile=f"{self.path.stem}_{label}.CXC")
        if not path: return
        try: workflow.export_cxc(self.sheet,part,path,machine_confirmed=True)
        except Exception as exc: self.error("无法导出 CXC",exc); return
        self.info(f"已导出{label}工艺单　{path}")


if __name__=="__main__":
    root=tk.Tk()
    App(root)
    root.mainloop()
