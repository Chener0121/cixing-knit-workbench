"""整片工艺复核页。原文可定位，确认值在导出时直接提交给工艺生成器。"""
import gradio as gr
from PIL import Image,ImageOps

import shape_flow as flow
import sheet_jobs as jobs


FABRIC_CHOICES = [
    ("按已支持的原单工艺出样", "standard"),
    ("素组织三片轮廓试制（普通1×1起口、单边大身）", "outline"),
]
CONFIRM = "我已核对原稿、数值和试制机型，同意按所选方式生成三片"
CONFIRM_OUTLINE = "我已核对数值和试制机型，同意用普通1×1起口、单边大身生成三片轮廓"


def scope_controls(draft):
    from shape_cxc import profile_for_gauge

    available = []
    if draft.get("document_kind") == "three_piece" and not draft.get("generation_blockers"):
        available.append(FABRIC_CHOICES[0])
    if flow.can_try_outline(draft):
        available.append(FABRIC_CHOICES[1])
    selected = available[0][1] if available else None
    profile = draft.get("profile") or profile_for_gauge(draft["values"].get("gauge_text"), allow_composite=False)
    if not selected:
        reason = "；".join(draft.get("generation_blockers", []))
        hint = "本单可在「生成文件」按实际部件出针格 PDS。此处的整套 F4 工艺尚未覆盖本款。" + (" 原因：" + reason if reason else "")
    else:
        scope = "本单支持素组织轮廓。原款珠地、单扒收和停针针法需另制。" if selected == "outline" else ""
        machine = "请核对已选的恒强试制机型。" if profile else "请在「恒强试制机型」选择与衣身相符的档位。"
        hint = scope + machine + "核对表格后勾选确认，即可生成三片。"
    return available, selected, profile, hint


def event_row(evt):
    data=getattr(evt,"_data",None)
    index=data.get("index") if isinstance(data,dict) else None
    if isinstance(index,(tuple,list)):
        index=index[0] if index else None
    return index if type(index) is int and index>=0 else None


def crop_evidence(source, evidence):
    rects=[e.get("box") or e.get("upright_box") for e in evidence if isinstance(e,dict)]
    rects=[r for r in rects if isinstance(r,(tuple,list)) and len(r)==4]
    if not rects:
        return None
    with Image.open(source) as original:
        page=ImageOps.exif_transpose(original).convert("RGB")
    # 分行拼接依据，长距离相隔的数字与动作也能在单个面板看清。
    crops=[]
    for r in rects[:12]:
        x,y,xx,yy=map(int,r)
        if not 0<=x<xx<=page.width or not 0<=y<yy<=page.height:
            continue
        pad=max(4,(yy-y)//5)
        bit=page.crop((max(0,x-pad),max(0,y-pad),min(page.width,xx+pad),min(page.height,yy+pad)))
        zoom=min(2.5,1000/bit.width,140/bit.height)
        bit=bit.resize((max(1,round(bit.width*zoom)),max(1,round(bit.height*zoom))),Image.Resampling.LANCZOS)
        crops.append(bit)
    if not crops:
        return None
    out=Image.new("RGB",(max(c.width for c in crops)+16,sum(c.height+6 for c in crops)+10),"white")
    y=5
    for bit in crops:
        out.paste(bit,(8,y));y+=bit.height+6
    return out


def build_panel():
    from shape_cad import profile_choices
    with gr.Tab("整片工艺复核",id="shape"):
        gr.Markdown("点一行可查看原稿局部，双击「确认值」可修改。识读完成后，这里会列出本单的衣片、数值及可生成的工艺。")
        load=gr.Button("载入本单工艺",size="sm")
        status=gr.Textbox(value="先选图并点击「开始识读」。",label="本张工艺单的识读与出样条件",interactive=False,lines=5,max_lines=12)
        table=gr.Dataframe(headers=["工艺项目","确认值","识读原文","核对提示"],datatype="str",type="array",
                           label="整片工艺表",interactive=True,static_columns=[0,2,3],
                           max_height=450,column_widths=["21%","30%","30%","19%"],wrap=True,buttons=["fullscreen"])
        evidence=gr.Image(label="所选工艺的原稿局部",interactive=False,height=160,buttons=["fullscreen"])
        with gr.Accordion("针数、阶段和动作怎样填写",open=False):
            gr.Markdown("阶段按**从下往上**填写，每段为「转/针」，段间用分号。动作按编织顺序填写，每段为「间隔转数,每侧针数,次数,边针数」，各段也用分号。按所在项目区分收针与加针。请结合原稿括号中的有边、无边、套针及停针标注核实。")
        fabric=gr.Radio(FABRIC_CHOICES,value=None,label="本单可用的出样方式",visible=False,interactive=True)
        machine=gr.Dropdown(choices=profile_choices(),value=None,label="恒强试制机型",interactive=True)
        check=gr.Button("保存草稿并核算")
        review_file=gr.File(label="本单整片复核记录（含原文与更正）",interactive=False)
        scope_note=gr.Markdown("**数字试制范围**　按确认的针数和转数展开三片轮廓。无起底板模板的起口、1/2 支扭叉、领位间纱挑孔及分两行收等细节仍需在 CAD 中复核。独立领贴另行制版。")
        hint=gr.Markdown("先选图并点击「开始识读」。")
        accept=gr.Checkbox(label=CONFIRM,value=False,interactive=True)
        mode=gr.Radio([("只生成三片 CXC","cxc"),("生成三片 CXC 并调用恒强出 PDS","pds")],value="pds",label="整片试制输出",interactive=True)
        make=gr.Button("按确认值生成三片",variant="primary",interactive=False)
        export_status=gr.Textbox(label="试制结果",interactive=False,lines=2,max_lines=8)
        with gr.Row():
            archive=gr.File(label="本批次文件包",interactive=False)
            log=gr.File(label="本批次日志",interactive=False)
        rev=gr.State(None)
    return locals()


def connect(p, read_events, reset_event, job, source, guard, signed_job, downloads, publish):
    def report(d):
        flags=[]
        values=d["values"]
        count=sum(bool(v) for v in values.values())
        flags.append(f"「{d['original_name']}」　{d.get('layout') or '工艺单'}　·　{count} 项已有值")
        summary=[]
        for k,label in (("gauge_text","衣身针号"),("front_cast_on","前片起针"),("back_cast_on","后片起针"),("sleeve_cast_on","袖片起针")):
            if values.get(k):
                summary.append(label+" "+values[k])
        if summary:
            flags.append("　".join(summary))
        if d.get("layout")=="前后片横织及独立贴条":
            from shape_horizontal import review_counts
            flags.extend(review_counts(values))
        if d.get("document_kind")=="partial":
            bands = [f"{field['label']} {values[field['key']]} 针" for field in d["fields"]
                     if field["key"] not in ("front_cast_on","back_cast_on","sleeve_cast_on")
                     and field["label"].endswith("起针") and values.get(field["key"])]
            if bands:
                flags.append("　".join(dict.fromkeys(bands)))
        if d.get("scope"):
            flags.append(str(d["scope"]))
        uncertain = [field["label"] for field in d["fields"] if field.get("status") in ("待核","待核对","冲突")
                     and field.get("evidence")]
        if uncertain:
            flags.append("建议先点这些项目对照原图："+"、".join(dict.fromkeys(uncertain[:8])))
        if d.get("generation_blockers"):
            if flow.can_try_outline(d):
                flags.append("可选「素组织三片轮廓试制」核对版型。该方式按确认值写入开针、阶段和收放针数，采用普通1×1起口与单边大身。")
            flags.append("原单组织的整片出样仍缺以下工艺支持，识读记录可继续更正、下载。")
            flags.extend("• "+str(x) for x in d["generation_blockers"])
        else:
            flags.append("请核对原稿、选择试制机型，再保存草稿并核算。")
        flags.extend(str(s) for s in d.get("missing_reasons",[]))
        flags.extend(str(s) for s in d.get("flags",[]))
        annotation=values.get("back_neck_annotation","")
        stages=values.get("back_stages","")
        if annotation and "/" in stages:
            middle=stages.rsplit("/",1)[1]
            flags.append(f"后领间纱旁为「{annotation}」，肩领阶段栏末行是 {middle} 针。请对原稿核对；本次轮廓使用阶段栏和收领动作，间纱标记随批保存。")
        return "\n".join(dict.fromkeys(flags))
    def review_path(job_id):
        return publish(jobs.job_directory(job_id)/"整片复核草稿.json")
    @guard
    def load(job_id,path):
        signed_job(job_id,path)
        d=flow.load_draft(job_id)
        choices,selected,profile,hint=scope_controls(d)
        can_export=bool(choices)
        return (d["revision"],flow.form_rows(d),gr.update(value=profile if can_export else d.get("profile"),visible=can_export),
                gr.update(label=CONFIRM_OUTLINE if selected=="outline" else CONFIRM,value=False,visible=can_export),
                report(d),None,"",None,None,gr.update(interactive=bool(choices),visible=bool(choices)),review_path(job_id),
                gr.update(choices=choices,value=selected,visible=can_export),hint,
                gr.update(visible=can_export),gr.update(visible=can_export),
                gr.update(value="保存草稿并核算" if can_export else "保存本单复核"))
    @guard
    def check(job_id,path,rev,rows,profile,fabric_mode="standard"):
        signed_job(job_id,path)
        if rev is None:
            raise ValueError("请先点击「载入本单工艺」。")
        d,errors=flow.check_snapshot(job_id,rev,rows,profile,fabric_mode=fabric_mode or "standard")
        if d.get("document_kind")!="three_piece":
            message="已保存本张原图的工艺复核记录。"
        else:
            message="已保存草稿。"+("\n"+"\n".join("• "+e for e in errors) if errors else " 针数和转数核算通过，可确认后出样。")
        return d["revision"],False,message+"\n"+report(d),None,None,"",review_path(job_id)
    @guard
    def export(job_id,path,rev,rows,profile,accept,mode,fabric_mode="standard"):
        signed_job(job_id,path)
        if rev is None:
            raise ValueError("请先点击「载入本单工艺」。")
        if not accept:
            return None,None,"尚未生成。请核对表格数值和机型，勾选生成按钮上方的确认框，再点「按确认值生成三片」。",rev,review_path(job_id)
        d,errors=flow.check_snapshot(job_id,rev,rows,profile,fabric_mode=fabric_mode)
        if errors:
            return None,None,"本单尚未出样。草稿已保存。\n"+"\n".join("• "+e for e in errors),d["revision"],review_path(job_id)
        result,d=flow.export_reviewed(job_id,d["revision"],rows,profile,accept,mode,fabric_mode=fabric_mode)
        return *downloads(result),d["revision"],review_path(job_id)
    @guard
    def select(job_id,path,evt:gr.EventData):
        i=event_row(evt)
        if i is None:
            return gr.skip()
        signed_job(job_id,path)
        d=flow.load_draft(job_id)
        fields=flow.form_fields(d)
        if i>=len(fields):
            return gr.skip()
        return crop_evidence(path,fields[i].get("evidence",[]))
    def reset():
        return (None,[],gr.update(value=None,visible=True),gr.update(value=False,label=CONFIRM,visible=True),"请先识读当前图片。",None,"",None,None,
                gr.update(interactive=False,visible=True),None,gr.update(visible=False,value=None),"请先识读当前图片。",
                gr.update(visible=True),gr.update(visible=True),gr.update(value="保存草稿并核算"))
    outputs=[p[k] for k in ("rev","table","machine","accept","status","evidence","export_status","archive","log","make","review_file","fabric","hint","scope_note","mode","check")]
    p["load"].click(load,[job,source],outputs,api_name="load_shape")
    for event in read_events:
        event.success(load,[job,source],outputs,api_name=False,concurrency_limit=1)
    if reset_event is not None:
        reset_event.success(reset,outputs=outputs,api_name=False)
    p["table"].select(select,[job,source],p["evidence"],api_name=False)
    for obj in (p["table"],p["machine"]):
        obj.input(lambda:(False,None,None,""),outputs=[p[k] for k in ("accept","archive","log","export_status")],api_name=False,queue=False)
    def change_mode(choice):
        return gr.update(value=False,label=CONFIRM_OUTLINE if choice=="outline" else CONFIRM),None,None,""
    p["fabric"].input(change_mode,p["fabric"],[p[k] for k in ("accept","archive","log","export_status")],
                      api_name=False,queue=False)
    common=[job,source,p["rev"],p["table"],p["machine"]]
    p["check"].click(check,[*common,p["fabric"]],[p[k] for k in ("rev","accept","status","archive","log","export_status","review_file")],api_name="check_shape")
    p["make"].click(export,[*common,p["accept"],p["mode"],p["fabric"]],[p[k] for k in ("archive","log","export_status","rev","review_file")],
                    api_name="generate_reviewed_shape",concurrency_id="cad",concurrency_limit=1)
    return load,reset,outputs

