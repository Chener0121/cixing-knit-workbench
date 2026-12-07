"""从 12 针三片规格图生成一份独立的本地复核与 CXC 输出目录。"""
import argparse
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import uuid


HERE = Path(__file__).resolve().parent
EXAMPLE = Path(r"E:\cixingzb\a258ed7290a38f8959e4950139363eee.png")
TEMPLATE = HERE / "CXC" / "H3_12G_原生309针33转.CXC"
EXPECTED_TEMPLATE = "67d8e01f717a12dcf104ec3b63241d28eb8e2d869ffcda9d3201792847fa2eee"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, data, replace=False):
    if replace:
        temp = path.with_name(path.name + ".更新中")
        with temp.open("x", encoding="utf8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
        os.replace(temp, path)
    else:
        with path.open("x", encoding="utf8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)


def fresh_output(requested):
    run = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out = (requested or HERE / "运行结果" / run).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    if not out.is_dir() or any(out.iterdir()):
        raise ValueError(f"输出目录须为空，已有内容请另选新目录：{out}")
    return out


def choose_review(requested, ignore, source_sha, size):
    if ignore:
        return {}, None
    path = requested or HERE / "人工看图复核.json"
    if not path.is_file():
        if requested:
            raise ValueError(f"找不到指定复核文件：{path}")
        return {}, None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("source_sha256") != source_sha or data.get("size") != size:
        if requested:
            raise ValueError("指定人工复核与原图指纹或摆正尺寸不一致，已保存本次 OCR。")
        return {}, None
    return data, path.resolve()


def assess(spec):
    pieces = spec["pieces"]
    failures = []
    if spec["header"]["gauge"]["value"] != 12:
        failures.append("原图未明确确认为 12 针。")
    for name, part in pieces.items():
        props = ["cast_on", "edge_structure", "edge_turns", "body_turns", "body_structure"]
        vals = [part[k]["value"] for k in props]
        if any(v is None for v in vals):
            failures.append(f"{name}有未识读的开针、组织或转数。")
        if vals[1:3] != ["1×1",33] or vals[4] != "单边":
            failures.append(f"{name}的脚口或大身组织与本次原生 12G 模板不匹配。")
        checks = part["checks"]
        ok = sum(c["status"]=="一致" for c in checks)
        print(f"  {name}　开 {vals[0]} 针，脚 {vals[1]}、{vals[2]} 转，身 {vals[3]} 转；针数 {ok}/{len(checks)} 项吻合。")
        for c in checks:
            if c["status"] != "一致":
                failures.append(f"{name} {c['name']}：算得 {c['predicted']}，阶段栏 {c['observed']['value']}。")
        for name2,c in part["turn_checks"].items():
            if c["status"] != "条件吻合":
                failures.append(f"{name} {name2}：转数未与阶段栏吻合。")
    return failures


def child(*args):
    run = subprocess.run([sys.executable, "-B", "-X", "utf8", *map(str,args)], check=False)
    if run.returncode:
        raise ValueError(f"{Path(args[0]).name} 未完成，退出码 {run.returncode}。")


def verify_cxc(folder, pieces, template):
    products=[]
    for path in sorted(folder.glob("*.CXC")):
        name = next((key for key in pieces if path.stem.startswith(key)),None)
        if not name:
            raise ValueError("生成目录内出现无法与三片对应的 CXC：" + path.name)
        raw=path.read_bytes()
        if len(raw)!=template.stat().st_size:
            raise ValueError("生成文件和此版本原生 CXC 的长度不符：" + path.name)
        needles=struct.unpack_from("<i",raw,4)[0]
        turns=struct.unpack_from("<f",raw,24)[0]
        spec=pieces[name]
        if needles!=spec["cast_on"]["value"] or not math.isclose(turns,spec["edge_turns"]["value"]):
            raise ValueError("回读起始针数或脚口转数与纸单不符：" + path.name)
        body=[struct.unpack_from("<d4i",raw,612+128*i) for i in range(20)]
        neck=[struct.unpack_from("<d4i",raw,5732+128*i) for i in range(12)]
        body_turns=sum(t*n for t,_,n,_,_ in body)
        neck_turns=sum(t*n for t,_,n,_,_ in neck)
        end_width=needles+2*sum(w*n for _,w,n,_,_ in body)
        stages=spec["stage_table_bottom_to_top"]
        if neck_turns or name=="袖片":
            expected_turns=spec["body_turns"]["value"]
            expected_width=stages[-1]["needles"]
        else:
            count=3 if name=="前片" else 4
            expected_turns=sum(s["turns"] for s in stages[:count])
            expected_width=stages[count-1]["needles"]
        if body_turns!=expected_turns or end_width!=expected_width or (neck_turns and neck_turns!=stages[-1]["turns"]):
            raise ValueError("CXC 的动作累计转数或分配针数与本阶段纸单不符：" + path.name)
        products.append({"file":path.name,"piece":name,"start_needles":needles,"edge_turns":int(turns),
                         "body_schedule_turns":body_turns,"neck_schedule_turns":neck_turns,
                         "end_allocated_needles":end_width,
                         "bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()})
    if {p["piece"] for p in products}!=set(pieces):
        raise ValueError("三片 CXC 输出不完整。")
    hashes={p["sha256"] for p in products}
    if len(hashes)!=len(products) or EXPECTED_TEMPLATE in hashes:
        raise ValueError("CXC 中有重复内容或未经加工的模板。")
    return products


def run(a,out,record):
    from read_piece_shapes import infer, analyze
    img=a.image.expanduser().resolve(strict=True)
    if not img.is_file():
        raise ValueError("输入应为图像文件。")
    source_sha=digest(img)
    record.update(stage="识读原图",image=str(img),image_sha256=source_sha)
    print(f"[1/4] 本机 RapidOCR 正在读取 {img.name}\n  SHA-256 {source_sha}",flush=True)
    ocr=infer(img)
    if digest(img)!=source_sha:
        raise ValueError("OCR 运行时输入图像发生改变，请重新运行。")
    ocr["source_sha256"]=source_sha
    save(out/"OCR原始行.json",ocr)
    print(f"  {len(ocr['lines'])} 行原文已保存。",flush=True)
    from local_rows import extract
    local = extract(img, ocr)
    ocr["local_readings"] = local
    save(out/"局部OCR对照.json", local)
    record["local_rows_accepted"] = sum(bool(row["text"]) for row in local)
    machine_spec = None
    if not a.review:
        try:
            machine_spec = analyze(ocr, {}, source_sha)
        except ValueError:
            if a.no_review:
                raise
    verified_parts = list(machine_spec["pieces"].values()) if machine_spec else []
    use_machine = len(verified_parts)==3 and all(
        p["cast_on"]["value"] and p["edge_structure"]["value"]=="1×1" and p["edge_turns"]["value"]==33
        and p["body_turns"]["value"] and p["body_structure"]["value"]=="单边"
        and all(c["status"]=="一致" for c in p["checks"])
        and all(c["status"]=="条件吻合" for c in p["turn_checks"].values())
        for p in verified_parts)
    review,location=choose_review(a.review, a.no_review or use_machine, source_sha,
                                  [ocr["upright_width"],ocr["upright_height"]])
    record.update(stage="解析与针数复核",review_source=str(location) if location else None,
                  manual_lines=len(review.get("lines",[])),ocr_lines=len(ocr["lines"]))
    if location:
        save(out/"本次采用的人工看图复核.json",review)
        print(f"[2/4] 采用原图指纹一致的 {record['manual_lines']} 行人工看图复核，逐条保留来源。")
    else:
        print(f"[2/4] 全页 OCR 加上 {record['local_rows_accepted']} 条局部识读，未读取人工转录。")
    spec = machine_spec if machine_spec and not location else analyze(ocr,review,source_sha)
    if use_machine and local:
        spec["review_flags"].append("后领位旁的数字标注及后肩齐织行的首字需看原图复核；局部公式通过针数核验仅用于已映射的工艺。")
    spec_file=out/"三片轮廓与针数.json"
    save(spec_file,spec)
    failures=assess(spec)
    record["review_flags"]=spec["review_flags"]
    if failures:
        record["failed_checks"]=failures
        raise ValueError("以下检查需要对照原图。\n  "+"\n  ".join(failures))
    print("[3/4] 使用原生 12G 模板逐片写入本次参数和动作。",flush=True)
    record["stage"]="生成原生 CXC"
    if not TEMPLATE.is_file() or digest(TEMPLATE)!=EXPECTED_TEMPLATE:
        raise ValueError("原生 H3 12G 模板缺失或指纹不匹配。")
    generator=HERE/"生成恒强CXC.py"
    if not generator.is_file():
        raise ValueError(f"缺少同目录的生成器：{generator.name}")
    cxc_dir=out/"CXC"
    cxc_dir.mkdir()
    child(generator,"--spec",spec_file,"--template",TEMPLATE,"--out",cxc_dir)
    record["stage"]="回读 CXC"
    files=verify_cxc(cxc_dir,spec["pieces"],TEMPLATE)
    record["cxc"]=files
    print("[4/4] 已回读开针、脚口、身表与领表，动作累计转数和阶段针数已核对。")
    for item in files:
        print(f"  {item['file']}　身表 {item['body_schedule_turns']:g} 转，"
              f"领表 {item['neck_schedule_turns']:g} 转，阶段分配 {item['end_allocated_needles']} 针。")
    if a.pds:
        from cad_batch import export_three
        record["stage"]="恒强逐片建板、编译与回读" if a.compile else "恒强逐片建板与针格回读"
        try:
            record["pds_batch"]=export_three(out,files,spec,a.cad_exe,compile_pieces=a.compile)
        finally:
            progress=out/"PDS"/"三片导出进度.json"
            if "pds_batch" not in record and progress.is_file():
                record["pds_batch"]=json.loads(progress.read_text(encoding="utf8"))
    elif a.cad_cxc:
        if Path(a.cad_cxc).name!=a.cad_cxc:
            raise ValueError("--cad-cxc 仅接受本次生成目录内的文件名。")
        chosen=next((f for f in files if f["file"]==a.cad_cxc),None)
        if not chosen:
            raise ValueError("未找到所选 CXC，请从上方的本次清单核对文件名。")
        record["stage"]="恒强原生另存"
        adapter=HERE/"恒强自动化.py"
        dest=out/(Path(chosen["file"]).stem+".pds")
        arguments=["--window-title",a.cad_title,"--cxc",cxc_dir/chosen["file"],"--needles",chosen["start_needles"],
                   "--turns",chosen["edge_turns"],"--output",dest]
        if a.cad_hwnd:
            arguments.extend(["--hwnd",a.cad_hwnd])
        child(adapter,*arguments)
        if not dest.is_file():
            raise ValueError("恒强适配器返回后未找到目标 PDS。")
        record["pds"]={"file":dest.name,"sha256":digest(dest)}
    record["stage"]="完成"


def resume_cad(out):
    from cad_batch import export_three, mutex, read_json
    out=out.expanduser().resolve(strict=True)
    receipt=out/"运行记录.json"
    progress=out/"PDS"/"三片导出进度.json"
    if not out.is_dir() or not receipt.is_file() or not progress.is_file():
        raise ValueError("需要本工具已有的独占输出目录及运行、CAD 两份清单。")
    key=hashlib.sha256(os.path.normcase(str(out)).encode("utf8")).hexdigest()[:24]
    with mutex("Local\\Cixing_Resume_"+key):
        record=read_json(receipt);prior=read_json(progress)
        spec=read_json(out/"三片轮廓与针数.json")
        if (not record.get("finished") or not record.get("error") or record.get("pds_batch")!=prior
                or prior.get("status")!="中止" or record.get("image_sha256")!=spec.get("source_sha256")
                or digest(Path(record["image"]))!=record["image_sha256"]):
            raise ValueError("来源、两份进度清单或失败状态不符，未修改原目录。")
        for parent in (out/"PDS",out/"CXC"):
            if parent.resolve().parent!=out or any(f.is_symlink() or getattr(f,"is_junction",lambda:False)() for f in parent.iterdir()):
                raise ValueError("原批次中存在重定向路径，未恢复。")
        products=verify_cxc(out/"CXC",spec["pieces"],TEMPLATE)
        if products!=record["cxc"]:
            raise ValueError("已存 CXC 清单与实际工艺文件或其指纹不一致。")
        history={"previous_finished":record["finished"],"previous_error":record["error"]}
        try:
            batch=export_three(out,products,spec,Path(prior["executable"]),bool(prior.get("compile_requested")),resume=True)
        except Exception as exc:
            current=read_json(progress)
            if current!=prior:
                record.setdefault("resume_history",[]).append(history)
                record.update(pds_batch=current,error=str(exc),finished=datetime.now().astimezone().isoformat(timespec="seconds"))
                save(receipt,record,replace=True)
            raise
        record.setdefault("resume_history",[]).append(history)
        record.update(stage="完成",pds_batch=batch,finished=datetime.now().astimezone().isoformat(timespec="seconds"))
        record.pop("error",None)
        save(receipt,record,replace=True)
        print(f"原批次已恢复并完成：{receipt}")


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("image",type=Path,nargs="?",default=EXAMPLE,help="规格单图，默认选工作区的 12 针 M 码样单")
    ap.add_argument("--output",type=Path,help="空或尚未创建的目录，默认为本目录下的“运行结果/时间-编号”")
    group=ap.add_mutually_exclusive_group()
    group.add_argument("--review",type=Path,help="显式指定绑定当前图的人工看图复核 JSON")
    group.add_argument("--no-review",action="store_true",help="纯 OCR 诊断，核对不通过时保留证据并停止")
    ap.add_argument("--cad-cxc",help="可选，需交给恒强另存的本次 CXC 完整文件名")
    ap.add_argument("--cad-title",help="恒强 --inspect 输出的完整 12G 未命名画板标题")
    ap.add_argument("--cad-hwnd",help="可选，同名恒强窗口的十六进制句柄")
    ap.add_argument("--pds",action="store_true",help="使用核验过的官方恒强逐片新建画板，生成前、后、袖三个 PDS")
    ap.add_argument("--compile",action="store_true",help="配合 --pds，在每片另存后立即编译，保存同名 HCD 和原生报告")
    ap.add_argument("--resume-cad",type=Path,help="仅对本工具因目标进程退出的失败批次，在同一目录重验成功件并恢复一次")
    ap.add_argument("--cad-exe",type=Path,help="若已核验的恒强 16 版程序搬到其他目录，可显式指定其路径")
    a=ap.parse_args()
    if a.resume_cad:
        if any((a.pds,a.compile,a.output,a.review,a.no_review,a.cad_cxc,a.cad_title,a.cad_hwnd,a.cad_exe)) or a.image!=EXAMPLE:
            ap.error("--resume-cad 使用原批次的参数，请只提供原批次目录。")
        try:
            resume_cad(a.resume_cad)
            return 0
        except (OSError,ValueError,RuntimeError,ImportError,KeyError) as exc:
            print(f"续跑停止：{exc}",file=sys.stderr)
            return 1
    if a.pds and any((a.cad_cxc,a.cad_title,a.cad_hwnd)):
        ap.error("--pds 已自动选三片与窗口，无需单片参数。")
    if a.cad_exe and not a.pds:
        ap.error("--cad-exe 用于三片 PDS 模式。")
    if a.compile and not a.pds:
        ap.error("--compile 需配合 --pds。")
    if bool(a.cad_cxc)!=bool(a.cad_title) or (a.cad_hwnd and not a.cad_cxc):
        ap.error("--cad-cxc 和 --cad-title 需要同时给出，--cad-hwnd 仅用于该步骤。")
    try:
        out=fresh_output(a.output)
        receipt=out/"运行记录.json"
        record={"stage":"启动","started":datetime.now().astimezone().isoformat(timespec="seconds")}
        save(receipt,record)
    except (OSError,ValueError) as ex:
        print(f"未启动：{ex}",file=sys.stderr)
        return 1
    print(f"本次输出：{out}",flush=True)
    code=0
    try:
        run(a,out,record)
    except (OSError,ValueError,RuntimeError,ImportError,KeyError) as ex:
        record["error"]=str(ex);code=1
        print(f"停在“{record['stage']}”：{ex}",file=sys.stderr,flush=True)
    record["finished"]=datetime.now().astimezone().isoformat(timespec="seconds")
    save(receipt,record,replace=True)
    print(f"运行记录：{receipt}",flush=True)
    return code


if __name__=="__main__":
    sys.stdout.reconfigure(line_buffering=True)
    sys.exit(main())
