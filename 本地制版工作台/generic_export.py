"""将本次确认的任意具名衣片导出为恒强可编辑源针格，并打包原稿和实际输入。"""

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unicodedata
from zipfile import ZipFile, ZIP_DEFLATED

import sheet_jobs as jobs


ROWS_PER_TURN = 2
UNMAPPED = [
    "F4 大身、领子及循环工艺表未生成。",
    "分开的占针区间按轮廓留空。分领换嘴、镂空组织与多段之间的实际织法须另行制版。",
    "原单指定的组织、罗纹、起底、落布、纱嘴、度目、牵拉及功能线未按实物工艺编制。",
    "未编译上机文件，未进行下机试织。",
]
F4_UNMAPPED = [
    "工艺限本次确认的普通 1×1 罗纹、单边大身与左右身收放针。",
    "分领、袖山局部编织、集中套落针、嵌花、珠地及原单另列的组织不在此工艺单中。",
    "实际起底硬件、纱嘴、密度、牵拉仍需制版师核实。本批未生成上机文件。",
]


def _gauge(raw):
    match = re.fullmatch(r"(7|12)(?:\.0+)?\s*(?:[gG]|针)?", str(raw).strip())
    return int(match[1]) if match else None


def _digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshot(job_id, revision, ids):
    from generic_draft import load,up_to_date

    draft = load(job_id)
    folder = jobs.job_directory(job_id)
    # load() 自己会加锁，先完成载入，再在一把短锁内取同一版的持久原稿。
    with jobs.locked(folder):
        stored = jobs.read_json(folder/"通用部件复核.json")
        sheet = jobs.read_json(folder/"识读与复核.json")
        if (draft.get("job_id") != job_id or stored.get("job_id") != job_id or sheet.get("job_id") != job_id
                or draft.get("image_sha256") != sheet.get("sha256") or stored.get("image_sha256") != sheet.get("sha256")):
            raise ValueError("通用草稿与当前工作单的原图不一致，请重新载入。")
        if isinstance(revision,bool) or draft.get("revision") != revision or stored.get("revision") != revision:
            raise ValueError("衣片轮廓已修改，请重新载入、核对并确认当前版本。")
        draft = stored
        shape_path = folder/"整片复核草稿.json"
        shape = jobs.read_json(shape_path) if shape_path.is_file() else None
        if not shape or shape.get("image_sha256") != sheet["sha256"] or shape.get("job_id") != job_id or not up_to_date(draft,shape,sheet):
            raise ValueError("基础确认或整片工艺已更新，请重新载入部件并核对。")
    by_id = {p["id"]:p for p in draft["pieces"]}
    if len(by_id)!=len(draft["pieces"]):
        raise ValueError("草稿内有重复衣片编号，请区分部位后再生成。")
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ValueError("所选衣片已不在当前草稿中，请重新选择。")
    return folder, sheet, draft, shape, [by_id[i] for i in ids]


def _copy_original(folder, sheet, dest):
    image = Path(sheet["source_path"]).resolve(strict=True)
    if image.parent != folder.resolve() or not image.is_file():
        raise ValueError("本单原图路径异常，请重新上传原稿。")
    suffix = image.suffix.lower() if re.fullmatch(r"\.[a-zA-Z0-9]{1,8}",image.suffix) else ".img"
    copied = dest/("工作单原图"+suffix)
    with image.open("rb") as src, copied.open("xb") as dst:
        shutil.copyfileobj(src,dst)
    if jobs.sha(copied) != sheet["sha256"]:
        copied.unlink()
        raise ValueError("本单原图指纹已变化，请重新识读。")
    return copied


def _expected_grid(rows, gauge):
    if not rows or len(rows)*ROWS_PER_TURN > 2048:
        raise ValueError("针界为空或超过画板高 2048 行；当前每转绘 2 行。")
    for index, span in enumerate(rows,1):
        if (not isinstance(span,(list,tuple)) or not span or len(span)%2 or any(type(v) is not int for v in span)):
            raise ValueError(f"第 {index} 转须提供成对的整数针界。")
        for column in range(0,len(span),2):
            if span[column]>span[column+1] or (column and span[column]<=span[column-1]+1):
                raise ValueError(f"第 {index} 转的各段须从左到右排列，两段之间须至少留一空针。")
    left = min(r[0] for r in rows)
    if max(r[-1] for r in rows)-left+1 > gauge*52:
        raise ValueError(f"该片的整体针界超出所选 {gauge} 针、52 英寸画板。")
    offset = 1-left
    digest = hashlib.sha256()
    for i,span in enumerate(rows):
        for repeat in range(ROWS_PER_TURN):
            for a,b in zip(span[::2],span[1::2]):
                digest.update(struct.pack("<III",i*ROWS_PER_TURN+repeat+1,a+offset,b+offset))
    return offset, digest.hexdigest()


def _checked_piece(piece, gauge):
    from generic_pieces import review_piece
    raw_gauge=piece.get("gauge")
    if raw_gauge not in (None,"") and _gauge(raw_gauge)!=gauge:
        raise ValueError(f"该部件机号「{raw_gauge}」与本次 {gauge} 针画板不一致，请单独核对机号。")
    checked = review_piece(piece,accept=True,max_needles=52*gauge)
    if checked.get("confirmed") is not True or checked.get("errors"):
        raise ValueError("；".join(map(str,checked.get("errors") or ["轮廓没有通过本次确认校验。"])))
    return checked


def _filename(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")[:60] or "衣片"


def _piece_output(index, piece, gauge, out_dir):
    from native_outline import write_outline_pds
    checked = _checked_piece(piece,gauge)
    rows = checked["spans"]
    off, expected = _expected_grid(rows,gauge)
    name = str(piece["name"]).strip()
    safe = _filename(name)
    target = out_dir/f"{index:02d}_{safe}_可编辑轮廓.pds"
    # 每份只在单独的暂存目录中写，校验后才成为可下载的部件。
    with TemporaryDirectory(prefix="格-",dir=out_dir.parent.parent) as staging:
        path = Path(staging)/"outline.pds"
        actual = write_outline_pds(rows,path,gauge,rows_per_turn=ROWS_PER_TURN)
        if (not path.is_file() or actual.get("editable_grid") is not True or
                actual.get("has_embedded_cxc") is not False or actual.get("non_target_cells") != 0 or
                actual.get("gauge") != gauge or actual.get("turns") != len(rows) or
                actual.get("board_rows") != len(rows)*ROWS_PER_TURN or actual.get("x_offset") != off or
                actual.get("row_bounds_sha256") != expected or actual.get("sha256") != jobs.sha(path)):
            raise ValueError("PDS 回读与本次确认的逐转针界、机号或源格范围不一致。")
        os.rename(path,target)
    verification={k:v for k,v in actual.items() if k!="path"}
    return {"id":piece["id"],"name":name,"file":"PDS/"+target.name,"quantity":checked.get("quantity"),
            "cast_on":checked.get("cast_on"),"rows_bottom_up":rows,"rows_per_turn":ROWS_PER_TURN,
            "origin_left":checked.get("origin_left"),"assumptions":checked.get("assumptions",[]),
            "piece_notes":checked.get("notes",[]),"issues_to_review":checked.get("issues",[]),
            "verification":verification,"omitted_processes":UNMAPPED}


def _action_text(raw, side):
    if raw is None or raw=="":
        return []
    if isinstance(raw,str):
        rows = [r.strip() for r in re.split(r"[;\n]",unicodedata.normalize("NFKC",raw)) if r.strip()]
        rows = [r.split(",") for r in rows]
    elif isinstance(raw,(list,tuple)):
        rows = list(raw)
    else:
        raise ValueError(side+"身工艺格式错误。每行动作应填间隔转数、加减针数、重复次数。")
    if len(rows)>20:
        raise ValueError(side+"身超过本机 F4 的 20 行容量。")
    actions=[]
    for i, r in enumerate(rows,1):
        if (not isinstance(r,(list,tuple)) or len(r)!=3 or
                any(not re.fullmatch(r"[+-]?\d+",str(v).strip()) for v in r)):
            raise ValueError(f"{side}身第 {i} 行应为三个整数，用逗号分隔。")
        actions.append([int(v) for v in r])
    return actions


def _input_integer(value,label):
    text=unicodedata.normalize("NFKC",str(value)).strip()
    if not re.fullmatch(r"\d+(?:\.0+)?",text):
        raise ValueError(label+"须为整数。")
    return int(text.partition(".")[0])


def _f4_plan(piece, gauge):
    from native_piece_f4 import fit_piece,validate_piece
    quantity=piece.get("quantity")
    if quantity not in (None,"") and _input_integer(quantity,"部件数量")<1:
        raise ValueError("部件数量须大于零。")
    local_gauge=piece.get("gauge")
    if local_gauge not in (None,"") and _gauge(local_gauge)!=gauge:
        raise ValueError(f"该部件机号「{local_gauge}」与所选 {gauge} 针试制档不一致。")
    rib=piece.get("f4_rib_turns")
    if rib is None or not str(rib).strip():
        raise ValueError("请为本部件填写并核对普通 1×1 罗纹转数。")
    rib=_input_integer(rib,"普通 1×1 罗纹转数")
    if rib<1:
        raise ValueError("普通 1×1 罗纹须至少 1 转。")
    included=piece.get("f4_rib_in_outline",False)
    if type(included) is not bool:
        raise ValueError("请明确选择本片轮廓总转数是否包含罗纹。")
    left=_action_text(piece.get("f4_left_rows"),"左")
    right=_action_text(piece.get("f4_right_rows"),"右")
    if bool(left)!=bool(right):
        raise ValueError("左右身手填工艺要同时填写；两边均留空时才从轮廓拟合。")
    spans=None
    if str(piece.get("contour_text") or "").strip() or not left:
        checked=_checked_piece(piece,gauge)
        spans=checked["spans"]
        for i,span in enumerate(spans,1):
            if len(span)!=2:
                raise ValueError(f"第 {i} 转为分开占针。普通单边 F4 没有分领／镂空工艺；可导出多段针格轮廓。")
        input_turns=len(spans);cast=checked["cast_on"]
    elif not piece.get("cast_on") or not piece.get("turns"):
        raise ValueError("没有轮廓时，请同时确认起针数、大身总转数及左右工艺。")
    else:
        input_turns=_input_integer(piece["turns"],"输入总转数")
        cast=_input_integer(piece["cast_on"],"起针")
    body_turns=input_turns-rib if included else input_turns
    if body_turns<1:
        raise ValueError(f"输入 {input_turns} 转，罗纹 {rib} 转，须留至少 1 转单边大身。")
    if included and spans:
        first=spans[0]
        for i,span in enumerate(spans[1:rib+1],2):
            if span!=first:
                raise ValueError(f"第 {i} 转针界与起口不同。前 {rib} 转和大身首转须为等宽且不移位的起针区。")
        spans=spans[rib:]
    if left:
        data={"name":piece["name"],"cast_on":cast,"rib_turns":rib,"turns":body_turns,
              "left_rows":left,"right_rows":right}
        if spans:
            data["spans"]=spans
        plan=validate_piece(data,gauge)
        method="本部件手填左右身动作"
    else:
        plan=fit_piece(piece["name"],spans,rib,gauge)
        method="从已确认的逐转轮廓精确拟合"
    plan.update(f4_rib_in_outline=included,input_turns=input_turns,body_turns=body_turns,total_turns=body_turns+rib)
    return plan,method


def _native_worker(request_path):
    """在独立的 STA 线程中执行恒强原生步骤；桌面互斥由原生适配器统一管理。"""
    import pythoncom
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        from native_piece_f4 import write_piece_cxc,expand_piece
        request=jobs.read_json(request_path)
        folder=request_path.parent
        cxc=folder/"trial.CXC";pds=folder/"trial.pds"
        plan=request["plan"];gauge=request["gauge"]
        write_piece_cxc(plan,cxc,gauge)
        result=expand_piece(plan,cxc,pds,gauge)
        jobs.save_json(folder/"native.json",result)
    finally:
        pythoncom.CoUninitialize()


def _f4_output(index,piece,gauge,out_dir):
    from pds_recipe import embedded_recipe
    plan,method=_f4_plan(piece,gauge)
    name=str(piece["name"]).strip()
    stem=f"{index:02d}_{_filename(name)}"
    prefix="F4/"+stem+"/"
    # 原生程序处理短暂存路径，PDS 和 CXC 均核验完成后才一起发布到本批目录。
    with TemporaryDirectory(prefix="cxf4-") as scratch, TemporaryDirectory(dir=out_dir.parent.parent) as holder:
        temp=Path(scratch);request=temp/"run.json"
        jobs.save_json(request,{"plan":plan,"gauge":gauge})
        command=[str(jobs.RUNNER if jobs.RUNNER.is_file() else sys.executable),"-B","-X","utf8",
                 str(Path(__file__).resolve()),"--native-f4",str(request)]
        proc=subprocess.run(command,cwd=jobs.HERE,capture_output=True,encoding="utf-8",errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW)
        if proc.returncode:
            raise ValueError((proc.stderr or proc.stdout or "恒强原生展开未完成。").strip()[-4500:])
        report=jobs.read_json(temp/"native.json");pds=temp/"trial.pds";cxc=temp/"trial.CXC"
        raw=cxc.read_bytes()
        ph=jobs.sha(pds);ch=hashlib.sha256(raw).hexdigest()
        if (not raw or embedded_recipe(pds)!=raw or report.get("sha256")!=ph or report.get("cxc_sha256")!=ch
                or report.get("embedded_recipe_verified") is not True or report.get("body_grid_verified") is not True
                or report.get("native_f4_reopened") is not True or report.get("gauge")!=gauge
                or report.get("cast_on")!=plan["cast_on"] or report.get("rib_turns")!=plan["rib_turns"]
                or report.get("turns")!=plan["turns"] or report.get("left_rows")!=plan["left_rows"]
                or report.get("right_rows")!=plan["right_rows"]):
            raise ValueError("本片的 F4 关板读回、身片针格、左右动作或内嵌 CXC 与本次输入不符。")
        verified=Path(holder)/"verified";verified.mkdir()
        shutil.copyfile(pds,verified/(stem+".pds"));shutil.copyfile(cxc,verified/(stem+".CXC"))
        report["path"]=prefix+stem+".pds"
        readback=verified/"F4关板重读.json"
        jobs.save_json(readback,{"method":method,"actual_plan":plan,"native":report})
        rh=jobs.sha(readback)
        os.rename(verified,out_dir/stem)
    return {"id":piece["id"],"name":name,"file":prefix+stem+".pds","cxc_file":prefix+stem+".CXC",
            "readback_file":prefix+"F4关板重读.json","verification":report,"cxc_sha256":ch,"readback_sha256":rh,
            "rows_bottom_up":plan["spans"],"method":method,"cast_on":plan["cast_on"],"rib_turns":plan["rib_turns"],
            "f4_rib_in_outline":plan["f4_rib_in_outline"],"input_turns":plan["input_turns"],
            "body_turns":plan["body_turns"],"total_turns":plan["total_turns"],
            "left_rows":plan["left_rows"],"right_rows":plan["right_rows"],"quantity":piece.get("quantity"),
            "issues_to_review":piece.get("issues",[]),"assumptions":piece.get("assumptions",[]),
            "omitted_processes":F4_UNMAPPED}


def _package(batch, result_dir, meta, record, log, fingerprints):
    names = ["本次实际复核参数.json","已生成部件和待制工艺.json",*fingerprints]
    files = [{"name":name,"path":str(result_dir/name),"bytes":(result_dir/name).stat().st_size}
             for name in names]
    archive = batch/"导出结果.zip"
    temporary = batch/"导出结果.part"
    try:
        with ZipFile(temporary,"x",compression=ZIP_DEFLATED) as z:
            for item in files:
                z.write(item["path"],item["name"])
            z.write(log,log.name)
        with ZipFile(temporary) as z:
            if z.testzip() is not None:
                raise ValueError("下载包的内部校验失败。")
            for name,expected in fingerprints.items():
                with z.open(name) as entry:
                    if _digest(entry)!=expected:
                        raise ValueError(f"下载包内「{name}」的指纹与校验记录不符。")
        os.rename(temporary,archive)
    finally:
        temporary.unlink(missing_ok=True)
    blocked=record["blocked_pieces"]
    result={**meta,"ok":bool(record["exported_pieces"]),"error":"；".join(p["name"]+"："+p["reason"] for p in blocked),
            "all_selected_completed":not blocked,"exported_pieces":record["exported_pieces"],"blocked_pieces":blocked,
            "files":files,"zip_path":str(archive),"log_path":str(log),"output_dir":str(result_dir)}
    jobs.save_json(batch/"导出记录.json",result)
    return result


def _export(job_id, revision, selected_ids, confirmed, f4):
    """当前版本需要显式确认和非空选片。返回下载包、逐件核验结果及未导出的原因。"""
    if confirmed is not True:
        raise ValueError("请核对本次所选部件和试制机号，勾选确认后再导出。")
    if not isinstance(selected_ids,(list,tuple)) or not selected_ids:
        raise ValueError("请选择至少一个已核对轮廓的部件。")
    if any(not isinstance(i,str) or not i.strip() for i in selected_ids) or len(set(selected_ids))!=len(selected_ids):
        raise ValueError("所选衣片编号缺失或重复，请重新选择。")
    folder,sheet,draft,shape,pieces = _snapshot(job_id,revision,selected_ids)
    gauge = _gauge(draft.get("gauge"))
    if not gauge:
        raise ValueError("请先在通用部件草稿明确选择受支持的 7 针或 12 针试制画板。")
    batch,meta=jobs.make_batch(folder,"generic_f4_pds" if f4 else "generic_editable_pds")
    directory=batch/"结果";directory.mkdir()
    pds=directory/("F4" if f4 else "PDS");pds.mkdir()
    orig=_copy_original(folder,sheet,directory)
    parameters={"job_id":job_id,"image_sha256":sheet["sha256"],"original_name":sheet["original_name"],
                "revision":revision,"source_revision":draft.get("source_revision"),"selected_ids":list(selected_ids),
                "model_version":draft.get("model_version"),"basic_review_signature":draft.get("base_signature"),
                "confirmed_at":datetime.now(timezone.utc).isoformat(),"gauge":gauge,
                "mode":"native_f4" if f4 else "editable_needle_grid",
                "pieces":draft["pieces"],"base_fields":sheet.get("fields",[])}
    if not f4:
        parameters["rows_per_turn"]=ROWS_PER_TURN
    if shape:
        parameters["shape_values"]=shape.get("values",{})
        parameters["shape_history"]=shape.get("history",[])
    jobs.save_json(directory/"本次实际复核参数.json",parameters)
    scope=("恒强原生 F4 数字试制。每片均记录输入总转是否已含普通 1×1 罗纹、大身转数和实际总转。"
           if f4 else "恒强可编辑针格轮廓底稿。每转两画板行，使用同一相对针号的左右闭区间。")
    record={"kind":parameters["mode"],"scope":scope,
            "gauge":gauge,"unmapped_processes":F4_UNMAPPED if f4 else UNMAPPED,
            "sheet_constraints":shape.get("generation_blockers",[]) if shape else [],
            "exported_pieces":[],"blocked_pieces":[],
            "unselected_pieces":[{"id":p["id"],"name":p["name"]} for p in draft["pieces"] if p["id"] not in selected_ids]}
    fingerprints={orig.name:sheet["sha256"]}
    if not f4:
        record["rows_per_turn"]=ROWS_PER_TURN
    for index,piece in enumerate(pieces,1):
        try:
            item=(_f4_output if f4 else _piece_output)(index,piece,gauge,pds)
        except (ValueError,OSError,RuntimeError,ImportError,ArithmeticError) as exc:
            record["blocked_pieces"].append({"id":piece["id"],"name":str(piece.get("name","衣片")),"reason":str(exc)})
        else:
            record["exported_pieces"].append(item)
            fingerprints[item["file"]]=item["verification"]["sha256"]
            if f4:
                fingerprints[item["cxc_file"]]=item["cxc_sha256"]
                fingerprints[item["readback_file"]]=item["readback_sha256"]
    jobs.save_json(directory/"已生成部件和待制工艺.json",record)
    lines=[f"草稿版本 {revision}，已选 {len(pieces)} 件，已生成 {len(record['exported_pieces'])} 件。",
           record["scope"],*record["unmapped_processes"]]
    for p in record["exported_pieces"]:
        turns=(f"输入 {p['input_turns']} 转（{'已含罗纹' if p['f4_rib_in_outline'] else '罗纹另加'}），"
               f"罗纹 {p['rib_turns']} 转、大身 {p['body_turns']} 转、合计 {p['total_turns']} 转" if f4
               else f"{len(p['rows_bottom_up'])} 转")
        lines.append(f"{p['name']}　{p['file']}　{turns}")
    lines.extend(f"{p['name']} 暂未生成　{p['reason']}" for p in record["blocked_pieces"])
    log=batch/"运行日志.txt";log.write_text("\n".join(lines)+"\n",encoding="utf-8")
    return _package(batch,directory,meta,record,log,fingerprints)


def export_pieces(job_id,revision,selected_ids,confirmed):
    return _export(job_id,revision,selected_ids,confirmed,False)


def export_f4_pieces(job_id,revision,selected_ids,confirmed):
    return _export(job_id,revision,selected_ids,confirmed,True)


if __name__=="__main__":
    if len(sys.argv)!=3 or sys.argv[1]!="--native-f4":
        raise SystemExit("用法：generic_export.py --native-f4 本批请求.json")
    try:
        _native_worker(Path(sys.argv[2]).resolve(strict=True))
    except Exception as exc:
        raise SystemExit(str(exc))
