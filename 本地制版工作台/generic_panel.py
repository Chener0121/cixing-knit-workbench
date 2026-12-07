"""按工作单复核和输出任意数量的部件。"""
from copy import deepcopy

import gradio as gr

import generic_draft
import piece_trace


STYLES=[("连续转数，左针位，右针位","runs"),("控制点的转号，左针位，右针位","points"),
        ("分领等多段针位（连续转数，左1，右1，左2，右2…）","intervals")]
FORM=("name","quantity","cast_on","turns","geometry_type","contour_text","f4_rib_turns","f4_rib_in_outline","f4_left_rows","f4_right_rows")


def build_panel():
    doc=gr.State(None)
    active=gr.State(None)
    marks=gr.State([])
    overview=gr.Textbox(label="本单部件与待核项",value="选图并开始识读，或继续上次复核。",interactive=False,lines=4,max_lines=12)
    selection=gr.CheckboxGroup([],label="本次导出的部件",interactive=True)
    gauge=gr.Radio([("7 针","7"),("12 针","12")],value=None,interactive=True,label="恒强 H3 · 52 英寸数字试制机型")
    mode=gr.Radio([("可编辑针格轮廓（PDS）","grid"),("带 F4 工艺表的单边试制（CXC 和 PDS）","f4")],
                  value="grid",interactive=True,label="输出内容")
    with gr.Accordion("查看或修改单片轮廓", open=False):
        with gr.Row():
            picker=gr.Dropdown([],value=None,label="正在复核的部件",interactive=True)
            add=gr.Button("新增部件",size="sm")
            reload_btn=gr.Button("重载本单部件",size="sm")
        info=gr.Textbox(label="原稿依据与轮廓假设",interactive=False,lines=3,max_lines=7)
        name=gr.Textbox(label="部件名称",interactive=True)
        with gr.Row():
            quantity=gr.Number(label="件数",value=None,precision=0,interactive=True)
            cast_on=gr.Number(label="本轮廓起针数",value=None,precision=0,interactive=True)
            turns=gr.Number(label="本轮廓总转数",value=None,precision=0,interactive=True)
        geometry_type=gr.Radio(STYLES,value="runs",interactive=True,label="轮廓数据格式")
        contour_text=gr.Textbox(label="逐段轮廓（每行一段，左右针位含端点）",interactive=True,lines=5,max_lines=12)
        gr.Markdown("连续段写“段转数,左针位,右针位”。分领后同转有两段，可写“3,0,19,40,59”，中间 20 至 39 针留空。控制点从第 1 转开始，段间逐转线性取整。")
        with gr.Accordion("F4 单边试制工艺",open=False):
            f4_rib_turns=gr.Number(label="试制起口 1×1 罗纹转数",value=None,interactive=True)
            f4_rib_in_outline=gr.Checkbox(label="本轮廓总转数已含上述罗纹",value=True,interactive=True)
            gr.Markdown("已含罗纹时，程序从起针端拆出相应的等宽转数。只有原纸单列大身转数、需要另加罗纹时才取消勾选。")
            gr.Markdown("左右身均留空时按已确认的轮廓拟合。手工填写时每行写“间隔转数,加减针数,次数”，加针为正、收针为负、平织填 0。")
            f4_left_rows=gr.Textbox(label="F4 左身动作",lines=3,interactive=True)
            f4_right_rows=gr.Textbox(label="F4 右身动作",lines=3,interactive=True)
        with gr.Accordion("从原图点选衣片外轮廓",open=False):
            gr.Markdown("先填起针数和总转数。依次点起针线左端、右端，沿右边、领窝、左边绕回。只点拐点，程序自动闭合并保留两肩之间的空针。纸图需按比例绘制。")
            with gr.Row():
                show=gr.Button("显示原图")
                undo=gr.Button("撤销上一点")
                clear=gr.Button("清除标点")
            trace=gr.Image(label="点选原稿上的衣片边界",interactive=False,type="pil",format="png",height=420,buttons=["fullscreen"])
            traced=gr.Button("按标点换算轮廓")
        save=gr.Button("保存修改并预览")
        image=gr.Image(label="针格轮廓预览（由下往上）",interactive=False,height=245,buttons=["fullscreen"])
    accept=gr.Checkbox(value=False,label="我已核对所选部件、机型及下列试制范围",interactive=True)
    scope=gr.Markdown("针格轮廓按每转两行出样，可在恒强画板编辑。原款组织、纱嘴及上机工艺需另行制版。")
    make=gr.Button("生成所选部件 PDS",variant="primary",interactive=True)
    status=gr.Textbox(label="部件出样结果",interactive=False,lines=2,max_lines=8)
    with gr.Row():
        archive=gr.File(label="下载部件 PDS 文件包",interactive=False)
        log=gr.File(label="部件生成记录",interactive=False)
    return locals()


def _entry(doc, key):
    return next((p for p in doc["pieces"] if p["id"]==key),None) if doc else None


def _form(doc, key, data):
    if not doc:
        raise ValueError("请先识读一张工艺单。")
    doc=deepcopy(doc)
    piece=_entry(doc,key)
    if piece:
        for field,value in zip(FORM,data):
            if field in ("quantity","cast_on","turns") and value is not None:
                value=int(value)
            if field in ("name","contour_text","f4_left_rows","f4_right_rows"):
                value=(value or "").strip()
            if field=="contour_text" and value!=(piece.get(field) or "").strip():
                piece.pop("traced_points",None)
                piece.pop("traced_size",None)
            piece[field]=value
    return doc


def _present(doc, active, chosen=None, message=""):
    from generic_pieces import review_piece
    pieces=doc["pieces"] if doc else []
    choices=[(p["name"] or "未命名部件",p["id"]) for p in pieces]
    summaries=[]
    ready=[]
    piece_preview=None
    for p in pieces:
        result=review_piece(p,max_needles=52*(doc.get("gauge") or 12))
        errors=result.get("errors",[])
        if result.get("turns",0) and result.get("spans") and len(result["spans"])>1024:
            errors=[*errors,"每转两行的针格板最多容纳 1024 转。"]
        if not errors and result.get("spans"):
            ready.append(p["id"])
            if p["id"]==active:
                piece_preview=piece_trace.swatch(result["spans"])
        explanation="；".join(dict.fromkeys(str(a) for a in [*errors,*p.get("assumptions",[]),*p.get("issues",[])] if a))
        counts=" · ".join(v for v in (f"{p['cast_on']} 针起" if p.get("cast_on") else "",f"{p['turns']} 转" if p.get("turns") else "") if v)
        state="有针格轮廓" if p["id"] in ready else "待复核"
        summaries.append(f"{p['name']}　{state}　{counts}"+("　"+explanation if explanation else ""))
    current=_entry(doc,active) or {}
    items=[*current.get("notes",[]),*current.get("assumptions",[]),*current.get("issues",[])]
    if current.get("traced_points"):
        items.insert(0,f"已按本单原图的 {len(current['traced_points'])} 个边界点换算。")
    items.extend(item["text"] for item in current.get("evidence",[]) if isinstance(item,dict) and item.get("text"))
    selected=ready if chosen is None else [key for key in chosen if _entry(doc,key)]
    g=doc.get("gauge") if doc else None
    if not summaries:
        summaries=["没有定位到具名衣片。可在「查看或修改单片轮廓」新增部件，按原纸补轮廓。"
                   if doc else "选图并开始识读，或继续上次复核。"]
    return (doc,active,[], "\n".join(summaries),gr.update(choices=choices,value=selected),
            gr.update(value=str(g) if g else None),gr.update(choices=choices,value=active),
            "\n".join(dict.fromkeys(items)), *[current.get(k, {"geometry_type":"runs","f4_rib_in_outline":True}.get(k)) for k in FORM],
            piece_preview,None,False,message,None,None)


def connect(p,job,source,guard,signed_job,downloads):
    from generic_pieces import new_piece
    outputs=[p[k] for k in ("doc","active","marks","overview","selection","gauge","picker","info",*FORM,
                            "image","trace","accept","status","archive","log")]
    def empty():
        return _present(None,None)
    def load(job_id):
        doc=generic_draft.load(job_id)
        active=next((p["id"] for p in doc["pieces"] if p.get("contour_text")),None)
        if active is None and doc["pieces"]:
            active=doc["pieces"][0]["id"]
        return _present(doc,active)
    @guard
    def reload_page(job_id,path):
        signed_job(job_id,path)
        return load(job_id)
    p["reload_btn"].click(reload_page,[job,source],outputs,api_name=False)

    def save_inputs(job_id,path,doc,key,gauge,data):
        signed_job(job_id,path)
        return generic_draft.save(job_id,_form(doc,key,data),int(gauge) if gauge else None)
    shared=[job,source,p["doc"],p["active"],p["gauge"]]
    form=[p[k] for k in FORM]
    def show_scope(choice,doc,chosen,gauge,key,*data):
        message=("使用恒强 F4 的普通 1×1 起口、单边大身和左右独立加减针。每片请核对罗纹转数。"
                 "停针、间纱、提花等原款针法需另制。只有原生展开与输入相符的部件才交付 F4 PDS。"
                 if choice=="f4" else "针格轮廓按每转两行出样，可在恒强画板编辑。原款组织、纱嘴及上机工艺需另行制版。")
        checks=[]
        if choice=="f4" and gauge and doc:
            from generic_export import _f4_plan
            for piece in _form(doc,key,data)["pieces"]:
                if piece["id"] in (chosen or []):
                    try:
                        _f4_plan(piece,int(gauge))
                    except ValueError as exc:
                        checks.append(f"{piece['name']}　{exc}")
                    else:
                        checks.append(f"{piece['name']}　工艺输入已齐，可调用恒强试制。")
        return message,False,None,None,"\n".join(checks)
    p["mode"].input(show_scope,[*[p[k] for k in ("mode","doc","selection","gauge","active")],*form],
                    [p[k] for k in ("scope","accept","archive","log","status")],queue=False,api_name=False)
    @guard
    def switch(job_id,path,doc,key,gauge,target,chosen,*data):
        saved=save_inputs(job_id,path,doc,key,gauge,data)
        return _present(saved,target,chosen)
    p["picker"].input(switch,[*shared,p["picker"],p["selection"],*form],outputs,api_name=False)
    @guard
    def add(job_id,path,doc,key,gauge,chosen,*data):
        signed_job(job_id,path)
        doc=_form(doc,key,data)
        item=new_piece(f"新部件 {len(doc['pieces'])+1}")
        item["manual"]=True
        item["f4_rib_in_outline"]=True
        doc["pieces"].append(item)
        saved=generic_draft.save(job_id,doc,int(gauge) if gauge else None)
        return _present(saved,item["id"],chosen,"已新增部件，请填写针数、转数和轮廓。")
    p["add"].click(add,[*shared,p["selection"],*form],outputs,api_name=False)
    @guard
    def save(job_id,path,doc,key,gauge,chosen,*data):
        saved=save_inputs(job_id,path,doc,key,gauge,data)
        return _present(saved,key,chosen,"已保存本单部件。")
    p["save"].click(save,[*shared,p["selection"],*form],outputs,api_name="save_piece_outline")

    def sheet_image(job_id,path,points):
        signed_job(job_id,path)
        return piece_trace.paper_view(path,points)
    @guard
    def show(job_id,path,points):
        return sheet_image(job_id,path,points or [])
    p["show"].click(show,[job,source,p["marks"]],p["trace"],api_name=False)
    @guard
    def point(job_id,path,points,evt:gr.EventData):
        data=getattr(evt,"_data",None) or {}
        index=data.get("index")
        if not isinstance(index,(tuple,list)) or len(index)!=2:
            return gr.skip(),gr.skip(),gr.skip()
        points=[*(points or []),[int(index[0]),int(index[1])]]
        return points,sheet_image(job_id,path,points),False
    @guard
    def undo(job_id,path,points):
        points=(points or [])[:-1]
        return points,sheet_image(job_id,path,points),False
    @guard
    def clear(job_id,path):
        return [],sheet_image(job_id,path,[]),False
    trace_out=[p["marks"],p["trace"],p["accept"]]
    p["trace"].select(point,[job,source,p["marks"]],trace_out,api_name=False)
    p["undo"].click(undo,[job,source,p["marks"]],trace_out,api_name=False)
    p["clear"].click(clear,[job,source],trace_out,api_name=False)
    @guard
    def traced(job_id,path,doc,key,gauge,chosen,points,*data):
        signed_job(job_id,path)
        doc=_form(doc,key,data)
        piece=_entry(doc,key)
        if not piece:
            raise ValueError("先选择或新增一个部件。")
        geometry=piece_trace.trace_runs(points or [],piece.get("cast_on"),piece.get("turns"))
        piece.update(contour_text=geometry,geometry_type="intervals",traced_points=points,
                     traced_size=list(piece_trace.paper_view(path).size))
        saved=generic_draft.save(job_id,doc,int(gauge) if gauge else None)
        return _present(saved,key,chosen,"已按本片起针线与总转数换算，请核对预览。")
    p["traced"].click(traced,[*shared,p["selection"],p["marks"],*form],outputs,api_name=False)

    @guard
    def generate(job_id,path,doc,key,gauge,chosen,confirmed,mode,*data):
        if not doc: return doc,"请先选择图片并点击「开始识读」。",None,None
        if not chosen: return doc,"请勾选要生成的部件。缺少轮廓的部件可单独补录。",None,None
        if not gauge: return doc,"请核对针号并选择试制机型。",None,None
        if confirmed is not True: return doc,"请核对上方各片的轮廓和试制范围，再勾选确认。",None,None
        saved=save_inputs(job_id,path,doc,key,gauge,data)
        if mode=="f4":
            from generic_export import export_f4_pieces
            result=export_f4_pieces(job_id,saved["revision"],chosen,True)
        elif mode=="grid":
            from generic_export import export_pieces
            result=export_pieces(job_id,saved["revision"],chosen,True)
        else:
            raise ValueError("请选择输出内容。")
        archive,log,_=downloads(result)
        emitted=result["exported_pieces"]
        blocked=result["blocked_pieces"]
        lines=[f"本次选择 {len(chosen)} 种部件，已生成 {len(emitted)} 份 PDS。"]
        lines.extend(item["file"] for item in emitted)
        lines.extend(f"{item['name']} 待处理　{item['reason']}" for item in blocked)
        if emitted:
            lines.extend(["","本机位置",result["output_dir"]])
        else:
            archive=None
        status="\n".join(lines)
        return saved,status,archive,log
    p["make"].click(generate,[*shared,p["selection"],p["accept"],p["mode"],*form],
                    [p[k] for k in ("doc","status","archive","log")],api_name="generate_piece_pds",
                    concurrency_id="cad",concurrency_limit=1)
    for field in ("gauge","selection",*FORM):
        p[field].input(lambda:(False,None,None,""),outputs=[p[k] for k in ("accept","archive","log","status")],
                       queue=False,api_name=False)
    return load,empty,outputs
