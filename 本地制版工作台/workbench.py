"""慈星本地试制工作台。浏览器负责复核，恒强在同一台 Windows 桌面执行制版。"""
import argparse
from functools import partial
import hashlib
import html
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import webbrowser
from urllib.request import ProxyHandler, build_opener

os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import gradio as gr
from PIL import Image, ImageDraw, ImageOps
import sheet_jobs as jobs
import shape_panel
import generic_panel

TITLE = "慈星 · 工艺单制版工作台"
UI_VERSION = "cixing-workbench-piece-export-v5"
HERE = Path(__file__).resolve().parent
SAMPLES = {
    "新款三片工艺单": Path(r"E:\cixingzb\681be8561bcaa34ef94b267423deb411.bmp"),
    "12 针三片样单": Path(r"E:\cixingzb\a258ed7290a38f8959e4950139363eee.png"),
    "7 针熊图样单": Path(r"E:\cixingzb\696b43a1d763d7d08370cb8160af49f7.jpg"),
}
MODES = [("仅生成 CXC", "cxc"), ("调用恒强生成 PDS", "pds"), ("生成 PDS 并编译 HCD", "compile")]
PARTS = [("前幅下摆", "front"), ("后幅下摆", "back"), ("袖口", "sleeve")]
FORMATS = [".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"]
CACHE = Path(tempfile.gettempdir()) / "cixing-workbench-examples"
CSS = """
.gradio-container {max-width:1450px!important; margin:auto!important}
#masthead {padding:12px 2px 14px;border-bottom:1px solid var(--border-color-primary);margin-bottom:12px}
#masthead h1 {font-size:clamp(24px,2.8vw,36px);line-height:1.22;letter-spacing:-.035em;
  font-family:"Microsoft YaHei UI","Microsoft YaHei",sans-serif;font-weight:650;margin:0}
#route {border-left:3px solid #318074;padding:7px 12px;margin-bottom:4px}
#paper {background:var(--background-fill-secondary);border-radius:8px}
#source-tools button {min-width:90px}
.gradio-container .prose h3 {font-size:18px;margin:2px 0 6px}
.gradio-container button {font-family:inherit}
#desk, #desk > div {max-width:100%}
@media(max-width:850px) {
  #desk {flex-direction:column!important; align-items:stretch}
  #desk > div {width:100%!important;min-width:0!important;flex-basis:auto!important}
  #paper {height:260px!important;min-height:0!important}
  #source-tools {flex-wrap:wrap}
}
"""

def sample_file(label):
    path = SAMPLES[label]
    if not path.is_file():
        raise gr.Error(f"样单未找到，可直接选择工艺单图片。{path}")
    return cache_image(path,label+path.suffix)


def cache_image(path,name):
    # 只将所选工作单的原图提供给浏览器，保留原始字节及 EXIF。
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    folder = CACHE / digest
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / Path(name).name
    if not target.is_file() or target.read_bytes() != path.read_bytes():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            with path.open("rb") as src:
                shutil.copyfileobj(src, handle)
        os.replace(handle.name, target)
    return str(target)


def preview(path, box=None):
    if not path:
        return None
    with Image.open(path) as picture:
        if picture.width * picture.height > 60_000_000:
            raise ValueError("图片超过 6000 万像素，请裁成单页再试。")
        page = ImageOps.exif_transpose(picture).convert("RGB")
    w, h = page.size
    page.thumbnail((1450, 1400))
    if box and len(box) == 4:
        scale_x, scale_y = page.width / w, page.height / h
        bounds = tuple(round(n * (scale_x if i % 2 == 0 else scale_y)) for i,n in enumerate(box))
        ImageDraw.Draw(page).rectangle(bounds, outline="#D5431D", width=max(3, page.width // 260))
    return page


def publish(path):
    """只发布这次操作返回的单个结果，不将任务存档目录开放给浏览器。"""
    if not path:
        return None
    source = Path(path).resolve(strict=True)
    if not source.is_relative_to(jobs.jobs_home()) or not source.is_file():
        raise ValueError("生成结果的位置异常。")
    with source.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    folder = CACHE / "results" / digest
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    if not target.is_file():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            with source.open("rb") as src:
                shutil.copyfileobj(src,handle)
        os.replace(handle.name,target)
    return str(target)


def signed_job(job_id, source):
    if not job_id or not source:
        raise ValueError("先选择图片并点击「开始识读」。")
    result = jobs.get_job(job_id)
    with open(source, "rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    if result["sha256"] != sha:
        raise ValueError("图片已经切换，请先识读当前图片。")
    return result


def display_result(result):
    fields = result["fields"]
    field_rows = [[f["label"],f.get("value") or "待补录","已确认" if f.get("reviewed") else "待核",
                   f.get("source") or "",f.get("suggestion") or f.get("note") or ""] for f in fields]
    choices = [(f["label"],f["key"]) for f in fields]
    ocr_rows = [[i, r["text"]] for i, r in enumerate(result["rows"], 1)]
    warnings = "\n".join("• "+str(line) for line in result["flags"])
    if result["compatible"]:
        route = "本款可生成三片试制文件。恒强使用 H3 三系统、12 针、52 英寸模板。扭叉、领口细节和实机上梳仍待核。"
    elif result.get("calibrated") and result.get("export_blockers"):
        route = result["compatible_reason"]
    elif result.get("document_kind") in ("partial","not_sheet","unknown"):
        route = (result.get("scope") or "") + " 请在「整片工艺复核」查看本单已定位的项目、原文和出样范围。"
    else:
        route = "新款请在「整片工艺复核」校对阶段和收放针，确认后生成三片 CXC 或 PDS。符合条件的 7 针矩形罗纹也可单独导出。"
    heading = f"**{html.escape(result['original_name'])}**　·　{len(ocr_rows)} 行原文　·　{len(fields)} 项基础资料"
    notes = "\n".join(str(n.get("text","")) for n in result.get("annotations", []))
    hits = "\n".join(f"{t['raw']} → {t['meaning']}　（{t.get('source','')}）" for t in result.get("term_hits",[]))
    return (result["job_id"], heading, field_rows, ocr_rows, gr.update(choices=choices,value=None),
            "", warnings or "当前没有附加工艺提示。", route, gr.update(interactive=result["compatible"]),
            publish(result["report_path"]), notes, hits or "当前图片暂无已匹配术语。")


def guarded(fn):
    from functools import wraps
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            raise gr.Error(str(exc)) from exc
    return wrapped


def reset_page(path):
    try:
        pic = preview(path)
        summary = "已选图，点击「开始识读」查看本页工艺。" if path else "请选择工艺单图片，或载入一张样单。"
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        pic, summary = None, f"这张图片无法预览。{exc}"
    return (None,summary,[],[],gr.update(choices=[],value=None),"","","请先识读当前图片。",
            gr.update(interactive=False),None,"","",pic,None,None,"","")


@guarded
def select_field(job, source, key):
    if not key or not job:
        return "", preview(source)
    result = signed_job(job, source)
    field = next(f for f in result["fields"] if f["key"] == key)
    return field.get("value") or "", preview(source,field.get("box"))


@guarded
def row_field(job, source, evt: gr.EventData):
    index=shape_panel.event_row(evt)
    if index is None or not job or not source:
        return gr.skip(),gr.skip(),gr.skip()
    data = signed_job(job, source)
    if not 0<=index<len(data["fields"]):
        return gr.skip(),gr.skip(),gr.skip()
    field=data["fields"][index]
    return field["key"],field.get("value") or "",preview(source,field.get("box"))


@guarded
def show_line(job, source, evt: gr.EventData):
    index=shape_panel.event_row(evt)
    if index is None or not job or not source:
        return gr.skip()
    data = signed_job(job, source)
    if not 0<=index<len(data["rows"]):
        return gr.skip()
    row = data["rows"][index]
    return preview(source, row.get("upright_box") or row.get("box"))


@guarded
def confirm(job, source, key, value):
    signed_job(job, source)
    if not key:
        raise ValueError("先从表格选择字段。")
    return display_result(jobs.review_field(job, key, value))


@guarded
def note(job, source, text):
    signed_job(job,source)
    return display_result(jobs.save_note(job,text))


@guarded
def term(job, source, raw, meaning, scope):
    signed_job(job,source)
    return display_result(jobs.save_term(job,raw,meaning,scope or "通用"))


def downloads(result):
    status = "生成完成" if result["ok"] else "本次生成已停止"
    names = [f["name"] for f in result.get("files",[]) if Path(f["path"]).suffix.lower() in {".cxc",".pds",".hcd"}]
    if not result["ok"] and names and all(n.lower().endswith(".cxc") for n in names):
        status="三片 CXC 已生成并可下载。恒强尚未完成 PDS。"
    if names:
        status += "\n" + "\n".join(names)
    if result.get("error"):
        status += "\n" + result["error"]
    if result.get("output_dir"):
        status += "\n\n本机位置\n" + result["output_dir"]
    return publish(result.get("zip_path")),publish(result.get("log_path")),status


@guarded
def save_editable_board(board,recipe):
    if not board or not recipe:
        raise ValueError("请同时选择重新展开后保存的 PDS 和此次在 F4 保存的 CXC。")
    import struct
    from pds_recipe import embed_recipe
    from 核验恒强PDS import inspect
    board,recipe=Path(board),Path(recipe)
    if board.suffix.lower()!=".pds" or recipe.suffix.lower()!=".cxc":
        raise ValueError("请按文件类型分别选择 PDS 和 CXC。")
    data=recipe.read_bytes()
    if len(data)<612 or struct.unpack_from("<i",data)[0]!=10:
        raise ValueError("CXC 格式不完整或版本不支持。")
    needles=struct.unpack_from("<i",data,4)[0]
    profile=inspect(board)["源织格"]["轮廓_画板起行末行及存储左列右列"]
    if not profile or not any(right-left+1==needles for first,last,left,right in profile if first<profile[0][0]+64):
        raise ValueError(f"CXC 的起始 {needles} 针与 PDS 起口附近的实际针格不合，请检查是否选择了此次重新展开的花样。")
    root=jobs.jobs_home()/"工艺回存"
    root.mkdir(parents=True,exist_ok=True)
    folder=Path(tempfile.mkdtemp(dir=root))
    dest=folder/(board.stem[:55]+"_可编辑工艺单.pds")
    try:
        info=embed_recipe(board,recipe,dest)
    except Exception:
        if not any(folder.iterdir()):
            folder.rmdir()
        raise
    return publish(dest),f"可编辑副本已保存。起始 {info['needles']} 针，罗纹 {info['rib_turns']:g} 转，内嵌的工艺与所选 CXC 一致。\n{dest}"

@guarded
def make_full(job, source, mode):
    data = signed_job(job, source)
    if not data["compatible"]:
        raise ValueError(data.get("compatible_reason") or "当前图片尚无整件生成规则。")
    return downloads(jobs.export_job(job,mode))


@guarded
def make_rib(job, source, part, machine):
    signed_job(job,source)
    return downloads(jobs.export_rib(job,part,machine))


def build():
    theme=gr.themes.Default(primary_hue="teal", neutral_hue="slate",
        font=["Microsoft YaHei UI","Microsoft YaHei","sans-serif"],
        font_mono=["Consolas","monospace"], radius_size="md")
    visuals = dict(css=CSS,theme=theme)
    with gr.Blocks(title=TITLE,analytics_enabled=False) as ui:
        job=gr.State(None)
        link_job=gr.Textbox(visible=False)
        gr.HTML("<header id='masthead'><h1>工艺单制版工作台</h1></header>",elem_id=UI_VERSION)
        with gr.Row(equal_height=False,elem_id="desk"):
            with gr.Column(scale=5,min_width=330):
                gr.Markdown("### 工艺原图")
                source=gr.File(label="选择或拖入一张工艺单",type="filepath",file_types=FORMATS)
                with gr.Row(elem_id="source-tools"):
                    upload=gr.UploadButton("选择自己的工艺单",file_types=FORMATS,type="filepath",size="sm")
                    begin=gr.Button("开始识读",variant="primary")
                    resume=gr.Button("继续这张图的上次复核",size="sm")
                with gr.Accordion("载入示例工艺单",open=False):
                    snew=gr.Button("载入新款 BMP",size="sm")
                    s12=gr.Button("载入 12 针样单",size="sm")
                    s7=gr.Button("载入 7 针样单",size="sm")
                orig=gr.Image(label="原图定位",interactive=False,format="png",height=430,
                              buttons=["fullscreen"],elem_id="paper")
            with gr.Column(scale=7,min_width=375):
                summary=gr.Markdown("请选择工艺单图片。",elem_id="route")
                with gr.Tabs(selected="generate") as tabs:
                    shape=shape_panel.build_panel()
                    with gr.Tab("字段复核"):
                        grid=gr.Dataframe(headers=["字段","候选值","状态","原文","提示"],interactive=False,datatype="str",label="选择一行定位到原图",max_height=310)
                        with gr.Row():
                            key=gr.Dropdown(label="核对字段",choices=[],interactive=True,scale=4)
                            value=gr.Textbox(label="确认值",scale=3)
                        save=gr.Button("保存字段复核",size="sm")
                        flags=gr.Textbox(label="待核事项",interactive=False,lines=3,max_lines=6)
                    with gr.Tab("OCR 原文"):
                        lines=gr.Dataframe(headers=["行","识读原文"],datatype=["number","str"],interactive=False,
                                           label="选择一行查看识读位置",max_height=440)
                    with gr.Tab("生成文件",id="generate"):
                        general=generic_panel.build_panel()
                        goto_shape=gr.Button("查看原单工艺和 F4 出样条件",size="sm")
                        goto_shape.click(lambda:gr.update(selected="shape"),outputs=tabs,api_name=False,queue=False)
                        with gr.Accordion("已校准样单及 7 针罗纹试片",open=False):
                            route=gr.Textbox(label="样单工艺适用条件",value="请先识读当前图片。",interactive=False,lines=2)
                            mode=gr.Radio(label="已校准三片输出",choices=MODES,value="pds")
                            send=gr.Button("生成已校准三片文件",interactive=False)
                            with gr.Accordion("7 针 · 单独生成罗纹试片",open=False):
                                gr.Markdown("在「字段复核」确认机号、对应部位开针、罗纹组织和罗纹转数。输出为矩形试片 CXC。")
                                part=gr.Dropdown(label="部位",choices=PARTS,value="front")
                                machine=gr.Checkbox(label="已核对 H3 三系统、7 针、52 英寸、无起底板")
                                rib=gr.Button("生成罗纹试片 CXC")
                            output=gr.Textbox(label="生成结果",interactive=False,lines=3,max_lines=8)
                            with gr.Row():
                                archive=gr.File(label="下载本次文件包",interactive=False)
                                log=gr.File(label="运行日志",interactive=False)
                    with gr.Tab("批注与术语"):
                        note_in=gr.Textbox(label="本单批注",placeholder="记录需要工艺师确认的读数或动作")
                        add_note=gr.Button("保存本单批注",size="sm")
                        notes=gr.Textbox(label="已有批注",interactive=False,lines=2)
                        with gr.Row():
                            word=gr.Textbox(label="原词")
                            scope=gr.Textbox(label="适用范围",value="通用")
                        meaning=gr.Textbox(label="已确认的工艺含义")
                        add_term=gr.Button("记入本地术语库",size="sm")
                        hits=gr.Textbox(label="本单命中的术语",interactive=False,lines=2)
                    with gr.Tab("保存可编辑 PDS"):
                        gr.Markdown("在恒强 F4 改数后，先点左下「保存」另存 CXC，再点「确定」重新展开，在主窗口另存 PDS。在此选择同一衣片、同一次修改的两个文件。")
                        board_file=gr.File(label="重新展开后另存的 PDS",file_types=[".pds"],type="filepath")
                        recipe_file=gr.File(label="此次在 F4 保存的 CXC",file_types=[".cxc"],type="filepath")
                        repair=gr.Button("保存可编辑 PDS 副本",variant="primary")
                        editable=gr.File(label="下载可编辑 PDS",interactive=False)
                        repair_status=gr.Textbox(label="工艺回存结果",interactive=False,lines=3)
                        repair.click(save_editable_board,[board_file,recipe_file],[editable,repair_status],api_name="save_editable_pds",concurrency_limit=1)
                        for uploaded in (board_file,recipe_file):
                            uploaded.change(lambda:(None,""),outputs=[editable,repair_status],api_name=False,queue=False)
                report=gr.File(label="下载本单识读与复核记录",interactive=False)
                feedback=gr.Markdown("")
        common=[job,summary,grid,lines,key,value,flags,route,send,report,notes,hits]
        load_shape,clear_shape,shape_outputs=shape_panel.connect(
            shape,[],None,job,source,guarded,signed_job,downloads,publish)
        load_pieces,clear_pieces,piece_outputs=generic_panel.connect(general,job,source,guarded,signed_job,downloads)
        page_outputs=[*common,orig,archive,log,output,feedback,*shape_outputs,*piece_outputs]
        file_outputs=[source,*page_outputs]
        # File.change 也会被代码赋值触发。仅用户操作可以清空单据，报告和工艺表一次返回。
        transition=dict(concurrency_id="sheet_page",concurrency_limit=1)

        def open_page(result,path):
            return (*display_result(result),preview(path),None,None,"","",*load_shape(result["job_id"],path),*load_pieces(result["job_id"]))

        @guarded
        def restore_link(query_job,request:gr.Request):
            job_id=query_job or (dict(request.query_params).get("job") if request else None)
            if not job_id:
                return (gr.skip(),)*len(file_outputs)
            result=jobs.get_job(job_id)
            path=cache_image(Path(result["source_path"]),result["original_name"])
            return path,*open_page(result,path)

        @guarded
        def recognize(path):
            if not path:
                raise ValueError("请先加入一张工艺单。")
            return open_page(jobs.analyze_image(path),path)

        @guarded
        def resume_sheet(path,job_id):
            if not path:
                raise ValueError("请先选择要继续复核的原图。")
            return open_page(jobs.resume_image(path,job_id),path)

        @guarded
        def choose_file(path,job_id):
            if not path or (job_id and jobs.get_job(job_id)["sha256"]==jobs.sha(Path(path))):
                return (gr.skip(),)*len(page_outputs)
            return *reset_page(path),*clear_shape(),*clear_pieces()

        def choose_upload(path,job_id):
            return path or gr.skip(),*choose_file(path,job_id)

        def choose_sample(label,job_id):
            return choose_upload(sample_file(label),job_id)

        ui.load(restore_link,inputs=link_job,outputs=file_outputs,api_name=False,
                js="() => [new URLSearchParams(window.location.search).get('job') || '']",**transition)
        source.upload(choose_file,[source,job],page_outputs,api_name=False,**transition)
        gr.on([source.clear,source.delete],lambda:(*reset_page(None),*clear_shape(),*clear_pieces()),
              outputs=page_outputs,api_name=False,**transition)
        upload.upload(choose_upload,[upload,job],file_outputs,api_name=False,**transition)
        for button,label in [(snew,"新款三片工艺单"),(s12,"12 针三片样单"),(s7,"7 针熊图样单")]:
            button.click(partial(choose_sample,label),inputs=job,outputs=file_outputs,api_name=False,**transition)
        begin.click(recognize,source,page_outputs,api_name="recognize",**transition)
        resume.click(resume_sheet,[source,job],page_outputs,api_name="resume_sheet",**transition)
        key.input(select_field,[job,source,key],[value,orig],api_name=False)
        grid.select(row_field,[job,source],[key,value,orig],api_name=False)
        lines.select(show_line,[job,source],orig,api_name=False)
        save.click(confirm,[job,source,key,value],common,api_name="confirm_field").success(lambda:("已保存字段复核。",None,None,""),outputs=[feedback,archive,log,output],api_name=False)
        add_note.click(note,[job,source,note_in],common,api_name=False).success(lambda:("","批注已保存。"),outputs=[note_in,feedback],api_name=False)
        add_term.click(term,[job,source,word,meaning,scope],common,api_name=False).success(lambda:("","","术语已保存。"),outputs=[word,meaning,feedback],api_name=False)
        send.click(make_full,[job,source,mode],[archive,log,output],api_name="generate",concurrency_id="cad",concurrency_limit=1)
        rib.click(make_rib,[job,source,part,machine],[archive,log,output],api_name="rib")
    return ui,visuals


def local_server(port):
    local = build_opener(ProxyHandler({}))
    try:
        with local.open(f"http://127.0.0.1:{port}/config",timeout=1) as res:
            config=json.load(res)
            return config.get("title")==TITLE and any(
                component.get("props",{}).get("elem_id")==UI_VERSION
                for component in config.get("components",[])
            )
    except (OSError, ValueError):
        return False


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-browser",action="store_true")
    opts=parser.parse_args()
    ports=range(7867,7877)
    for port in ports:
        if local_server(port):
            url=f"http://127.0.0.1:{port}/"
            print(url,flush=True)
            if not opts.no_browser:
                webbrowser.open(url)
            return
    for port in ports:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1",port))
                break
            except OSError:
                pass
    else:
        raise SystemExit("本机 7867 至 7876 端口均已占用。")
    ui,options=build()
    print(f"本地工作台 http://127.0.0.1:{port}/",flush=True)
    ui.queue().launch(server_name="127.0.0.1",server_port=port,share=False,
                      inbrowser=not opts.no_browser,ssr_mode=False,max_file_size="50mb",footer_links=[],run_history=False,
                      allowed_paths=[str(CACHE)],**options)


if __name__=="__main__":
    main()

