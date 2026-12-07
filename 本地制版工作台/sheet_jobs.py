"""本地制版工作台的工艺单识读、人工复核和分批导出。"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
ASSISTANT = HERE.parent / "离线工艺单助手"
CAD = HERE.parent / "12针新样单"
for folder in (ASSISTANT, CAD):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import workflow
from rapid_backend import recognize
from fields import extract_fields
from basic_read import READER_VERSION as BASIC_READER_VERSION, reconcile

CALIBRATED_SHA = "9728374ced64b405d64c7546fe6d25819a2cbbc414e862bf2504aecf92bdaee3"
RUNNER = Path(r"E:\python\python.exe")
MAPPED_KEYS = {"size","gauge","front_needles","back_needles","sleeve_needles",
               "hem_turns","cuff_turns","hem_structure","cuff_structure",
               "body_turns","back_body_turns","sleeve_turns","neck_spec"}


def jobs_home():
    return Path(os.environ.get("CIXING_WORKBENCH_JOBS") or
                Path(os.environ["LOCALAPPDATA"]) / "CiXingKnitOCR" / "workbench-jobs").resolve()


def job_directory(job_id):
    if not isinstance(job_id,str) or not re.fullmatch(r"[a-f0-9]{32}",job_id):
        raise ValueError("工作单编号无效。")
    folder=jobs_home()/job_id
    if not folder.is_dir() or folder.resolve().parent!=jobs_home():
        raise ValueError("未找到这个工作单。")
    return folder


def save_json(path, data):
    temp=path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()


@contextmanager
def locked(folder):
    """用系统文件锁串行化同一任务的复核；不同任务使用独立锁。"""
    with (folder/"复核.lock").open("a+b") as f:
        if f.seek(0,2)==0:
            f.write(b"L")
            f.flush()
        f.seek(0)
        deadline=time.monotonic()+25
        while True:
            try:
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic()>=deadline:
                    raise RuntimeError("此工作单正由另一个窗口复核。")
                time.sleep(.06)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)


def current(folder, *, publish_readback=False):
    sheet=read_json(folder/"识读与复核.json")
    upgraded=sheet.get("basic_reader_version")!=BASIC_READER_VERSION
    if upgraded:
        reconcile(sheet)
    # 用户词库为本机共享；确认与批注按工作单编号隔离。
    workflow.apply_terms(sheet)
    if upgraded and publish_readback:
        path=folder/"基础字段重读.json"
        sheet["report_path"]=str(path)
        save_json(path,sheet)
    return sheet


def normalized_value(key,value):
    text=re.sub(r"\s+","",unicodedata.normalize("NFKC",str(value or "")).casefold())
    if key in ("hem_structure","cuff_structure"):
        text=text.replace("x","×").replace("*","×").replace("罗纹","").replace("罗紋","").replace("羅紋","")
    elif key=="size":
        text=re.sub(r"[码碼]$","",text)
    elif key=="gauge" or key.endswith(("_needles","_turns")):
        units="(?:针|針|g)" if key=="gauge" else "(?:针|針|支)" if key.endswith("_needles") else "(?:转|轉)"
        match=re.fullmatch(r"(\d+)(?:\.0+)?"+units+"?",text)
        if match: text=str(int(match[1]))
    return text


def export_state(sheet):
    if sheet["sha256"]!=CALIBRATED_SHA:
        return ["快捷出样适用于已校准的 12 针 M 码原图。其他同结构套衫请在「整片工艺复核」按确认值出样。"]
    blockers=[]
    for field in sheet["fields"]:
        key=field["key"]
        if key in MAPPED_KEYS and field["reviewed"] and normalized_value(key,field["value"])!=normalized_value(key,field["detected"]):
            blockers.append(f"{field['label']} 已确认为「{field['value']}」，整片生成器读取的原图值是「{field['detected'] or '未识读'}」。请核对该字段。")
    return blockers


def public(sheet):
    result={k:v for k,v in sheet.items() if k!="ocr"}
    result["rows"]=[{**row,"box":row.get("upright_box") or row.get("box")} for row in sheet["ocr"]["lines"]]
    result["flags"]=list(sheet["template_flags"])
    result["flags"].extend(f"{f['label']}：{f.get('note') or '未识读到值，请对照原图'}"
                           for f in sheet["fields"] if not f["reviewed"] and (not f["value"] or f.get("note")))
    blockers=export_state(sheet)
    result.update(calibrated=sheet["sha256"]==CALIBRATED_SHA,compatible=not blockers,
                  export_blockers=blockers,compatible_reason="；".join(blockers))
    if result["calibrated"]:
        result["flags"].extend(blockers)
    return result


def analyze_image(image_input_path):
    source=Path(image_input_path).resolve(strict=True)
    if not source.is_file():
        raise ValueError("请选择本机工艺单图片。")
    ident=uuid.uuid4().hex
    folder=jobs_home()/ident
    folder.mkdir(parents=True)
    # 保存上传文件原始字节，保留 JPEG 元数据与原始指纹。
    ext=source.suffix.lower()
    image=folder/("原图"+(ext if re.fullmatch(r"\.[a-z0-9]{1,9}",ext) else ".img"))
    with source.open("rb") as src, image.open("xb") as dest:
        shutil.copyfileobj(src,dest)
    digest=sha(image)
    ocr=recognize(str(image))
    save_json(folder/"OCR原始行.json",ocr)
    fields=extract_fields(ocr)
    for field in fields:
        field.update(reviewed=False,detected=field["value"])
    known=digest==CALIBRATED_SHA
    flags=[]
    if known:
        from local_rows import extract
        from read_piece_shapes import analyze
        local=extract(image,ocr)
        ocr["local_readings"]=local
        spec=analyze(ocr,{},digest)
        save_json(folder/"局部识读与三片轮廓.json",{"local_readings":local,"spec":spec})
        flags.extend(spec["review_flags"])
        indexed={f["key"]:f for f in fields}
        for name,node in {"size":spec["header"]["size"],"gauge":spec["header"]["gauge"],
                          "front_needles":spec["pieces"]["前片"]["cast_on"],
                          "back_needles":spec["pieces"]["后片"]["cast_on"],
                          "sleeve_needles":spec["pieces"]["袖片"]["cast_on"],
                          "body_turns":spec["pieces"]["前片"]["body_turns"],
                          "sleeve_turns":spec["pieces"]["袖片"]["body_turns"],
                          "hem_structure":spec["pieces"]["前片"]["edge_structure"],
                          "hem_turns":spec["pieces"]["前片"]["edge_turns"],
                          "cuff_structure":spec["pieces"]["袖片"]["edge_structure"],
                          "cuff_turns":spec["pieces"]["袖片"]["edge_turns"]}.items():
            evidence=node.get("evidence")
            if evidence and node["value"] is not None:
                text=str(node["value"])
                indexed[name].update(value=text,detected=text,source=evidence["text"],
                                     box=evidence["box"],confidence=evidence.get("confidence"),note="")
    else:
        flags.append("圆领单边套衫可在「整片工艺复核」确认三片阶段和动作后出样；单独的 7 针罗纹试片也可在生成页导出。")
    sheet={"job_id":ident,"created_at":datetime.now(timezone.utc).isoformat(),"original_name":source.name,
           "source_path":str(image),"path":str(image),"sha256":digest,"digest":digest,
           "engine":ocr.get("engine","RapidOCR"),"width":ocr["upright_width"],"height":ocr["upright_height"],
           "ocr":ocr,"fields":fields,"compatible":known,"annotations":[],"template_flags":flags,
           "report_path":str(folder/"识读与复核.json"),"ocr_path":str(folder/"OCR原始行.json")}
    reconcile(sheet)
    workflow.apply_terms(sheet)
    save_json(folder/"识读与复核.json",sheet)
    return public(sheet)


def get_job(job_id):
    folder=job_directory(job_id)
    with locked(folder):
        return public(current(folder,publish_readback=True))


def resume_image(path,preferred_id=None):
    digest=sha(Path(path))
    if preferred_id:
        chosen=get_job(preferred_id)
        if chosen["sha256"]==digest:
            return chosen
    folder=jobs_home()
    def last_review(item):
        draft=item.parent/"整片复核草稿.json"
        return (draft if draft.is_file() else item).stat().st_mtime
    matching=[]
    for item in sorted(folder.glob("*/识读与复核.json"),key=last_review,reverse=True):
        saved=read_json(item)
        if saved["sha256"]==digest:
            if saved["original_name"].casefold()==Path(path).name.casefold():
                return get_job(saved["job_id"])
            matching.append(saved["job_id"])
    if len(matching)==1:
        return get_job(matching[0])
    if matching:
        raise ValueError("同一张图已有多个不同名称的工作单。请选用原文件名继续复核，或点击「开始识读」新建。")
    raise ValueError("本机还没有这张图的识读记录，请点击「开始识读」。")

def update_review(job_id, action):
    folder=job_directory(job_id)
    with locked(folder):
        sheet=current(folder)
        # 原工作流用 digest 做 SQLite 复核主键，此处为每次上传设置独立命名空间。
        review={**sheet,"digest":"workbench/"+job_id+"/"+sheet["sha256"]}
        action(review)
        workflow.apply_terms(sheet)
        save_json(folder/"识读与复核.json",sheet)
        return public(sheet)


def review_field(job_id,field_key,value):
    def apply(sheet):
        if not any(f["key"]==field_key for f in sheet["fields"]):
            raise ValueError("未找到要复核的字段。")
        workflow.confirm_field(sheet,field_key,str(value) if value is not None else "")
    return update_review(job_id,apply)


def save_note(job_id,text,box=None):
    return update_review(job_id,lambda s:workflow.annotate(s,text,box))


def save_term(job_id,raw,meaning,scope="通用"):
    return update_review(job_id,lambda _:workflow.add_term(raw,meaning,scope))


def make_batch(folder, mode):
    # 恒强 16 版会截短主窗口中的长文件路径。任务已有独立 UUID，
    # 同一任务的批次使用较短的名称，并以独占创建处理碰撞。
    exports=folder/"导出"
    exports.mkdir(exist_ok=True)
    while True:
        ident=uuid.uuid4().hex[:12]
        batch=exports/ident
        try:
            batch.mkdir()
        except FileExistsError:
            continue
        return batch,{"job_id":folder.name,"batch_id":ident,"mode":mode}


def finish_batch(batch, meta, ok, error="", result_dir=None, *, completed_cxc=False):
    result_dir=result_dir or batch/"结果"
    log=batch/"运行日志.txt"
    files=[]
    for path in sorted(result_dir.rglob("*")):
        publish_cxc=completed_cxc and path.parent==result_dir/"CXC" and path.suffix.lower()==".cxc"
        if path.is_file() and (ok or publish_cxc or path.suffix.lower() in (".json",".txt",".log")):
            files.append({"name":path.relative_to(result_dir).as_posix(),"path":str(path),"bytes":path.stat().st_size})
    archive=batch/"导出结果.zip"
    with ZipFile(archive,"x",compression=ZIP_DEFLATED) as z:
        for item in files:
            z.write(item["path"],item["name"])
        z.write(log,log.name)
    result={**meta,"ok":ok,"error":error,"files":files,"zip_path":str(archive),"log_path":str(log),
            "output_dir":str(result_dir)}
    save_json(batch/"导出记录.json",result)
    return result


def export_job(job_id,mode):
    if mode not in ("cxc","pds","compile"):
        raise ValueError("导出类型须为 cxc、pds 或 compile。")
    folder=job_directory(job_id)
    sheet=current(folder)
    image=Path(sheet["source_path"])
    blockers=export_state(sheet)
    if blockers:
        raise ValueError(" ".join(blockers))
    if sha(image)!=CALIBRATED_SHA:
        raise ValueError("已保存原图的指纹发生变化，整片导出已停止。")
    batch,meta=make_batch(folder,mode)
    # 老版恒强编译窗口的路径栏只能显示有限字符。用短的持久目录保存原生文件，
    # 本次任务仍完整记录该路径，下载包中的报告和 PDS 对应同一批次。
    output_home=HERE/"出样"
    output_home.mkdir(exist_ok=True)
    target=Path(tempfile.mkdtemp(prefix="",dir=output_home))
    args=[str(RUNNER if RUNNER.is_file() else sys.executable),"-B","-X","utf8",
          str(CAD/"run_sheet.py"),str(image),"--no-review","--output",str(target)]
    if mode in ("pds","compile"):
        args.append("--pds")
    if mode=="compile":
        args.append("--compile")
    log=batch/"运行日志.txt"
    error=""
    with log.open("x",encoding="utf-8") as dest:
        try:
            result=subprocess.run(args,stdout=dest,stderr=subprocess.STDOUT,cwd=CAD,
                                  creationflags=subprocess.CREATE_NO_WINDOW,check=False)
            if result.returncode:
                error=f"制版程序退出码 {result.returncode}。"
        except OSError as exc:
            error=str(exc)
            dest.write(error+"\n")
    receipt=target/"运行记录.json"
    record=read_json(receipt) if receipt.is_file() else {}
    if error or record.get("stage")!="完成" or record.get("image_sha256")!=sheet["sha256"]:
        return finish_batch(batch,meta,False,record.get("error") or error or "未找到完整匹配的制版运行记录。",target)
    return finish_batch(batch,meta,True,result_dir=target)


def export_rib(job_id,part,machine_confirmed):
    folder=job_directory(job_id)
    if part not in workflow.PARTS:
        raise ValueError("试片部位须为 front、back 或 sleeve。")
    sheet=current(folder)
    if sha(Path(sheet["source_path"]))!=sheet["sha256"]:
        raise ValueError("当前保存的原图字节与工作单指纹不符。")
    batch,meta=make_batch(folder,"rib")
    out=batch/"结果"
    out.mkdir()
    name={"front":"前片","back":"后片","sleeve":"袖片"}[part]
    error=""
    try:
        saved=workflow.export_cxc(sheet,part,out/f"{name}_7针矩形罗纹试片.CXC",machine_confirmed is True)
        details=f"已按人工确认字段生成 {saved}。H3、三系统、7 针、52 英寸、无起底板、1×1 矩形罗纹试片。"
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        error=details=str(exc)
    (batch/"运行日志.txt").write_text(details+"\n",encoding="utf-8")
    return finish_batch(batch,{**meta,"part":part},not error,error)
