"""同一官方恒强实例中，逐片建新板、加载本次 CXC 并回读实际 PDS 织格。"""
from argparse import Namespace
from contextlib import contextmanager
from decimal import Decimal
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
import uuid


OFFICIAL_EXE = Path(r"E:\HENGQIANG\HQPDS16\HxPDS.exe")
# 菜单、机型向导和 F4 控件按这个 16 版构建实测；同机 x64 版控件不同。
OFFICIAL_SHA = "1e00fa52ac9060aeba3d215d297c5a5a9d3f3af1dfa2113d58397697fa669de1"
ORDER = ("前片", "后片", "袖片")


def identify_exe(path):
    exe = path.resolve(strict=True)
    with exe.open("rb") as f:
        signature = hashlib.file_digest(f,"sha256").hexdigest()
    if exe.name.casefold() != "hxpds.exe" or signature != OFFICIAL_SHA:
        raise ValueError(f"自动建板仅适配本机已核验的恒强 16 版程序，所选程序不一致：{exe}")
    return exe


def full_pieces(catalog, spec):
    selected=[]
    for name in ORDER:
        expected=spec["pieces"][name]["body_turns"]["value"]
        choices=[f for f in catalog if f["piece"]==name and f["body_schedule_turns"]==expected
                 and (f["neck_schedule_turns"]>0)==(name!="袖片")]
        if len(choices)!=1:
            raise ValueError(f"无法从本次 CXC 唯一确定{name}的完整身表及领表，已停止启动 CAD。")
        selected.append(choices[0])
    return selected


def pds_evidence(report, piece, spec):
    cfg=report["机器字段"]
    if (cfg["针床英寸"],cfg["针号"],cfg["系统数"])!=(52,12,3):
        raise ValueError(f"{piece['piece']}回读机型与 H3、12 针、52 英寸不符。")
    src=report["源织格"]
    profile=src["轮廓_画板起行末行及存储左列右列"]
    if not profile or src["非零格数"]<=0 or src["非零行"]==0 or report["功能线已记录行"]==0:
        raise ValueError(f"{piece['piece']}源花样针格或功能线为空。")
    # 起口与废纱可能占多个板行；用底部织格跨度比对纸单的实际开针。
    bottom=profile[0][0]
    early={right-left+1 for lo,hi,left,right in profile if lo < bottom+64}
    width=piece["start_needles"]
    required=max([width]+[s["needles"] for s in spec["stage_table_bottom_to_top"]])
    if width not in early or src["最大非零跨度"]<required:
        raise ValueError(f"{piece['piece']}针格跨度与开针／片宽不符。纸单开 {width} 针，"
                         f"起底附近的实存跨度 {sorted(early)}，最大 {src['最大非零跨度']}。")
    grid = {"source_rows":src["非零行"],"source_cells":src["非零格数"],
            "max_width":src["最大非零跨度"],"opening_width_present":width,
            "function_rows":report["功能线已记录行"],"compiled_pat_rows":report["已存PAT非零行"],
            "has_hcd":bool(report["同名HCD"]),"sha256":report["sha256"]}
    if report["内嵌CXC"].get("存在"):
        if piece["file"] not in report["内嵌CXC"].get("逐字节匹配的外部CXC",[]):
            raise ValueError(f"{piece['piece']}内嵌工艺单和本轮 CXC 不一致。")
    return grid


def unique_pid(pids, wanted=None):
    if len(pids)>1:
        raise ValueError(f"发现多个同路径恒强进程 {sorted(pids)}，请保留一个要使用的实例后重试。")
    current=next(iter(pids),None)
    if wanted is not None and current is not None and current!=wanted:
        raise ValueError("恒强进程已改变，已停止，避免把数据发给另一个实例。")
    return current


def unique_root(roots, exe, pid, old_hwnd=None):
    matched=[r for r in roots if r[1]==pid and normalized(r[3])==normalized(exe)]
    if len(matched)>1:
        raise ValueError("同一恒强进程有多个可见主窗口，无法唯一定位目标。")
    if not matched:
        return None
    if old_hwnd is not None and matched[0][0]!=old_hwnd:
        raise ValueError("恒强主窗口句柄发生了变化，已停止本批。")
    return matched[0]


def normalized(path):
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def matching_pids(adapter, exe):
    target=normalized(exe)
    return {pid for pid in adapter.win32process.EnumProcesses()
            if pid and normalized(adapter.process_exe(pid))==target}


@contextmanager
def mutex(name):
    import win32event
    lock=win32event.CreateMutex(None, False, name)
    acquired=win32event.WaitForSingleObject(lock,0) in (0,128)
    try:
        if not acquired:
            raise ValueError("另一项恒强导出仍在使用这个实例，待其结束再运行。")
        yield
    finally:
        if acquired:
            win32event.ReleaseMutex(lock)
        lock.Close()


def open_official(adapter,exe,*,restart=False,document=None):
    before=matching_pids(adapter,exe)
    if restart and before:
        raise ValueError("恢复时已出现其它恒强实例，停止以免接管用户进程。")
    pid=unique_pid(before)
    launched=None
    if not pid:
        print(f"  正在启动已核验的恒强 16 版：{exe}",flush=True)
        # 恒强依赖安装目录内的界面语言和 DLL。使用其实际安装目录作为当前目录。
        args=[str(exe),str(document)] if document else [str(exe)]
        launched=subprocess.Popen(args, cwd=exe.parent)
        pid=launched.pid
    deadline=time.monotonic()+75
    handled_language_notice=False
    while time.monotonic()<deadline:
        ids=matching_pids(adapter,exe)
        if unique_pid(ids,pid)==pid:
            root=unique_root(adapter.roots(),exe,pid)
            if root:
                return root, bool(launched)
            # 这台 16 把版有时在冷启动时报告语言库缺失。确认此条消息后
            # 原生中文界面仍可正常进入。其它安装或授权消息不在这里处理。
            if launched and not handled_language_notice:
                for hint in adapter.dialogs(pid):
                    if adapter.gui.GetWindowText(hint)!="strHint":
                        continue
                    label=adapter.child_id(hint,65535)
                    button=adapter.child_id(hint,2)
                    if (label and adapter.control_text(label).strip()=="Open Db err![14]<Language.sdb>"
                            and button and adapter.control_text(button).strip() in ("确定","OK")):
                        print("  恒强提示语言库 Language.sdb 未加载，继续使用本机界面。",flush=True)
                        adapter.click(button)
                        handled_language_notice=True
        if launched and launched.poll() is not None:
            raise ValueError("刚启动的官方恒强已退出。请先检查安装、授权提示或同名其他版本。")
        if not launched and pid not in ids:
            raise ValueError("原恒强进程已退出，请重新运行。")
        time.sleep(.45)
    raise ValueError("未等到已核验程序的主窗口。请检查恒强的启动或授权提示；本轮 CXC 已保留。")


def ensure_available(adapter, hwnd, pid, just_started):
    dialogs=adapter.dialogs(pid)
    if not dialogs and adapter.gui.IsWindowEnabled(hwnd):
        return
    # 应用刚启动时可能直接进入机型向导。已打开的其它操作框留给用户。
    if just_started and len(dialogs)==1 and adapter.child_id(dialogs[0],3536):
        return
    raise ValueError("恒强有尚未完成的对话框，请先处理后再运行。"+adapter.describe(pid))


def write_json(path, value, replace=False):
    temp=path.with_name(path.name+".writing") if replace else path
    with temp.open("x",encoding="utf8") as f:
        json.dump(value,f,indent=2,ensure_ascii=False)
    if replace:
        os.replace(temp,path)


def compile_summary(compilation, verified):
    """保留报告原文；计数以恒强每条输出行计，同一行可落入多个分类。"""
    hcd=compilation["HCD"]
    saved_hcd=verified["同名HCD"]
    if (not saved_hcd or hcd["sha256"]!=saved_hcd["sha256"] or hcd["字节"]!=saved_hcd["字节"]
            or compilation["PDS_SHA256"]!=verified["sha256"] or verified["已存PAT非零行"]<=0):
        raise ValueError("本次原生报告与保存后的 PDS、PAT 或 HCD 回读不一致。")
    rows=compilation["完整编译报告"]
    if rows!=verified["已存编译信息"]:
        raise ValueError("编译返回的完整报告与最终 PDS 中保存的报告不同。")
    diagnostic=[line for line in rows if not re.match(r"^\s*路径\s*[:：]",line)]
    review=[line for line in compilation["待制版师复核"] if line in diagnostic]
    warnings=[line for line in diagnostic if re.search(r"警告|告警|\bwarning\b",line,re.I)]
    errors=[line for line in diagnostic if re.search(r"错误|失败|\berror\b",line,re.I)]
    return {"warning_lines":len(warnings),"error_lines":len(errors),
            "long_yarn_lines":sum("超长" in line for line in diagnostic),
            "carrier_not_home_lines":sum("未回" in line for line in diagnostic),
            "review_lines":review, "review_line_count":len(review),
            "carriage_rows":compilation["机头总行数"],"pattern_rows":compilation["花样总行数"],
            "width":compilation["花样宽度"],"time":compilation["编译时间"],
            "hcd_file":Path(hcd["路径"]).name,"hcd_bytes":hcd["字节"],"hcd_sha256":hcd["sha256"]}


class NativeExited(RuntimeError):
    """仅由当前原生操作失败且原进程句柄已触发时产生。"""


def native_call(process_handle, operation, *args):
    import win32event
    try:
        return operation(*args)
    except Exception as exc:
        if win32event.WaitForSingleObject(process_handle,0)==win32event.WAIT_OBJECT_0:
            raise NativeExited(str(exc)) from exc
        raise


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def file_sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def operating_bytes(path,reader):
    data=reader.contents(path.read_bytes())
    checks={}
    # 包含每一位图、所有索引色、每行存储列起点、实际针格及功能线，不用预览统计替代。
    for name in ("KNIT","INTARSIA","FUNC_LINE","JACQUARD","REGION","YARN","STITCH","ADDYARN","FBA","SORT","PAT"):
        width,height,rows=reader.grid(data,name)
        h=hashlib.sha256(struct.pack("<III",width,height,len(rows)))
        for y,(x,values) in sorted(rows.items()):
            h.update(struct.pack("<iii",y,x,len(values)));h.update(values)
        checks[name]=h.hexdigest()
    # MACHINE 至 PALETTE 前含机型、YSY、CXC、工艺及 COMPILE 选项。
    left=data.index(reader.tag("MACHINE"));right=data.index(reader.tag("PALETTE"),left)
    checks["machine_yarn_cxc_and_compile_options"]=hashlib.sha256(data[left:right]).hexdigest()
    return checks


def finalize_closed(out,target,entry,piece,piece_spec,reader,compiler):
    """仅在原始数据和运行控制、同名 HCD、完整编译日志均逐项一致时接受容器变动。"""
    prior=entry["sha256"]
    if file_sha(target)==prior:return
    if not entry.get("operating_sha256") or operating_bytes(target,reader)!=entry["operating_sha256"]:
        raise ValueError(f"{target.name} 整文件已改变，缺少逐层证据或操作数据发生变化，保留原件。")
    report=reader.inspect(target,out/"CXC");proof=pds_evidence(report,piece,piece_spec)
    if compiler:
        stored=read_json(target.parent/entry["compile_report"])
        current=compiler.verify(target)
        if (stored["PDS_SHA256"]!=prior or current["完整编译报告"]!=stored["完整编译报告"]
                or current["HCD"]!=stored["HCD"] or compile_summary(current,report)!=entry["compile_summary"]):
            raise ValueError("关板后内嵌编译报告、同名HCD或原记录指纹发生变化。")
        stored["关板前PDS_SHA256"]=prior
        stored["PDS_SHA256"]=proof["sha256"]
        write_json(target.parent/entry["compile_report"],stored,True)
    name=piece["piece"]
    write_json(target.parent/f"{name}_针格回读.json",report,True)
    entry.update(proof)
    entry["container_finalization"]={"before_sha256":prior,"after_sha256":proof["sha256"],
                                   "check":"十一层逐格数据及工艺设置相同；已编译件另核同名 HCD 及完整报告。"}


def piece_path(out,spec,name):
    size=spec["header"]["size"]["value"]
    if not isinstance(size,str) or not re.fullmatch(r"[A-Za-z0-9_-]+",size):
        raise ValueError("原始批次尺码异常。")
    return out/"PDS"/(size+"_12针_"+name+("_肩领试制" if name!="袖片" else "")+".pds")


def retain_editable_recipe(out, entry, piece, spec, reader, compiler):
    """在本批新画板已经关闭后保存 F4，随后重新核对针格及已编译的同名 HCD。"""
    shared=str(Path(__file__).resolve().parent.parent/"本地制版工作台")
    if shared not in sys.path:
        sys.path.append(shared)
    from pds_recipe import ensure_closed_export
    name=piece["piece"]
    target=piece_path(out,spec,name)
    cxc=out/"CXC"/piece["file"]
    if file_sha(cxc)!=piece["sha256"] or file_sha(target)!=entry["sha256"]:
        raise ValueError(f"{name} 工艺源或花样已发生变化。")
    ensure_closed_export(target,cxc)
    report=reader.inspect(target,out/"CXC")
    if not report["内嵌CXC"]["存在"]:
        raise ValueError(f"{name} PDS 缺少可回读的 F4 工艺单。")
    proof=pds_evidence(report,piece,spec["pieces"][name])
    if compiler:
        path=target.parent/entry["compile_report"]
        old=read_json(path)
        current=compiler.verify(target)
        if current["HCD"]!=old["HCD"] or compile_summary(current,report)!=entry["compile_summary"] or current["完整编译报告"]!=old["完整编译报告"]:
            raise ValueError(f"{name} 写入 F4 后编译结果与原批次不一致。")
        old.update(PDS_SHA256=proof["sha256"])
        write_json(path,old,True)
    write_json(target.parent/f"{name}_针格回读.json",report,True)
    entry.update(proof,editable_cxc_bytes=report["内嵌CXC"]["字节"],operating_sha256=operating_bytes(target,reader))

def verify_saved(out,batch,spec,selected,reader,compiler):
    done=set()
    for entry in batch["saved"]:
        piece=next((p for p in selected if p["file"]==entry.get("cxc")),None)
        if not piece or piece["piece"] in done:
            raise ValueError("本轮已完成件清单有未知部位或重复条目。")
        name=piece["piece"];target=piece_path(out,spec,name)
        if entry["file"]!=target.name:
            raise ValueError("已保存文件名与本批计划不符。")
        if compiler and entry.get("compile_status")!="已编译并核验":
            if name!=batch["current_piece"]:
                raise ValueError("发现不属于中断位置的未完成件。")
            continue
        if file_sha(target)!=entry["sha256"]:
            finalize_closed(out,target,entry,piece,spec["pieces"][name],reader,compiler)
        view=reader.inspect(target,out/"CXC")
        pds_evidence(view,piece,spec["pieces"][name])
        if compiler:
            actual=compiler.verify(target)
            stored=read_json(target.parent/f"{name}_编译报告.json")
            totals=compile_summary(actual,view)
            if (entry["compile_report"]!=f"{name}_编译报告.json"
                    or stored["完整编译报告"]!=actual["完整编译报告"] or stored["PDS_SHA256"]!=entry["sha256"]
                    or stored["HCD"]!=actual["HCD"] or totals!=entry["compile_summary"]):
                raise ValueError(f"{name} 的 HCD、原生报告或编译摘要与已完成记录不符。")
        done.add(name)
        print(f"  {name} 原件指纹及已记录结果已复核，跳过重制。",flush=True)
    return done


def recover_file(out,batch,spec,selected,reader,compiler):
    """只有发生进程退出的当前件才可以隔离，已完成件和其它目录始终只读。"""
    done=verify_saved(out,batch,spec,selected,reader,compiler)
    current=batch["current_piece"]
    if current in done:
        return done,None
    piece=next((p for p in selected if p["piece"]==current),None)
    if not piece:
        raise ValueError("续跑清单未记录出错位置。")
    target=piece_path(out,spec,current)
    entry=next((e for e in batch["saved"] if e["file"]==target.name),None)
    if not target.exists():
        if entry or target.with_suffix(".HCD").exists():
            raise ValueError("当前件已有存档或 HCD 但 PDS 缺失，须人工核对。")
        return done,None
    # 实际能读取全部字节，随后才判断文件格式。共享锁/权限错误绝不改名。
    payload=target.read_bytes()
    try:
        view=reader.inspect(target,out/"CXC")
    except (OSError, ValueError, struct.error) as exc:
        if (isinstance(exc,PermissionError) or getattr(exc,"winerror",None) in (5,32,33) or entry
                or target.with_suffix(".HCD").exists()):
            raise ValueError("当前件不可读或牵涉已记录结果，保留原件。") from exc
        if not batch.get("target_absent_before"):
            raise ValueError("无法确认损坏文件由本轮创建。") from exc
        if file_sha(target)!=hashlib.sha256(payload).hexdigest():
            raise ValueError("无效 PDS 在检查期间发生变化。")
        artifact=target.with_name(target.stem+".中断残片-"+uuid.uuid4().hex[:10]+".bin")
        target.rename(artifact)
        batch.setdefault("diagnostic_files",[]).append({"name":artifact.name,"bytes":len(payload),
                                  "sha256":hashlib.sha256(payload).hexdigest(),"reason":str(exc)})
        return done,None
    # 是有效 PDS 则只读复核。虚假机型、其它款内容或图形不符均不得隔离。
    proof=pds_evidence(view,piece,spec["pieces"][current])
    gridfile=target.parent/f"{current}_针格回读.json"
    if entry and entry["sha256"]!=proof["sha256"] and not target.with_suffix(".HCD").is_file():
        raise ValueError("部分成功件的现存 PDS 与已存指纹不一致。")
    if entry is None:
        entry={"file":target.name,"cxc":piece["file"],**proof}; batch["saved"].append(entry)
    if not gridfile.exists():write_json(gridfile,view)
    if not compiler:
        entry.update(proof);done.add(current);return done,None
    if target.with_suffix(".HCD").is_file():
        actual=compiler.verify(target);summary=compile_summary(actual,view)
        rep=target.parent/f"{current}_编译报告.json"
        if rep.exists():
            prior=read_json(rep)
            if prior["完整编译报告"]!=actual["完整编译报告"] or prior["HCD"]!=actual["HCD"]:
                raise ValueError("中断时留存的编译报告与本机保存数据不符。")
        else:
            write_json(rep,actual)
        write_json(gridfile,view,True)
        entry.update(proof,compile_status="已编译并核验",compile_report=rep.name,compile_summary=summary)
        done.add(current);return done,None
    # 中断时 PDS 已完整：冷启动直接向官方程序传入这个文件，只补编译。
    return done,target


def session(out,batch,spec,selected,exe,adapter,reader,compiler,done,document,restart):
    import win32api
    import win32con
    import win32event
    rootdir=out/"PDS"; progress=rootdir/"三片导出进度.json"
    (hwnd,pid,_,_),launched=open_official(adapter,exe,restart=restart,document=document)
    batch.update(pid=pid,hwnd=hex(hwnd),launched=launched)
    batch.setdefault("sessions",[]).append({"pid":pid,"hwnd":hex(hwnd),"launched":launched})
    with mutex(fr"Local\HQPDS_CXC_Export_{pid}"):
        handle=win32api.OpenProcess(win32con.SYNCHRONIZE,False,pid)
        try:
            for i,piece in enumerate(p for p in selected if p["piece"] not in done):
                name=piece["piece"];target=piece_path(out,spec,name)
                batch.update(status="正在导出",current_piece=name,target_absent_before=not target.exists())
                write_json(progress,batch,True)
                if win32event.WaitForSingleObject(handle,0)!=win32event.WAIT_TIMEOUT:
                    raise ValueError("开始下一片前原恒强进程已结束，本次没有正在运行的原生导出。")
                if unique_pid(matching_pids(adapter,exe),pid)!=pid:
                    raise ValueError("无法重新确认原恒强进程。")
                current=unique_root(adapter.roots(),exe,pid,hwnd)
                if not current:raise ValueError("无法重新确认原恒强主窗口。")
                ensure_available(adapter,hwnd,pid,launched and i==0)
                if file_sha(out/"CXC"/piece["file"])!=piece["sha256"]:raise ValueError("本次CXC已被修改。")
                entry=next((e for e in batch["saved"] if e["file"]==target.name),None)
                if target!=document:
                    if entry or target.exists() or target.with_suffix(".HCD").exists():
                        raise FileExistsError(f"目标已存在，拒绝覆盖：{target}")
                    print(f"[恒强] 新建画板并生成{name}。",flush=True)
                    options=Namespace(window_title=current[2],hwnd=hwnd,new_canvas=True,cxc=out/"CXC"/piece["file"],
                                      output=target,needles=piece["start_needles"],turns=Decimal(piece["edge_turns"]))
                    native_call(handle,adapter.save_native,options)
                    report=reader.inspect(target,out/"CXC")
                    proof=pds_evidence(report,piece,spec["pieces"][name])
                    write_json(rootdir/f"{name}_针格回读.json",report)
                    entry={"file":target.name,"cxc":piece["file"],**proof};batch["saved"].append(entry)
                    write_json(progress,batch,True)
                    print(f"  已回读 {proof['source_rows']} 行、{proof['source_cells']:,} 个非零织格。",flush=True)
                elif not entry or not compiler:
                    raise ValueError("中断文件补编译条件不符。")
                elif target==document:
                    adapter.wait_for(lambda:compiler.board_matches(hwnd,target),"本轮完整 PDS 已重新打开",pid,30)
                if compiler:
                    batch["status"]="正在原生编译";entry["compile_status"]="等待核验"
                    write_json(progress,batch,True)
                    actual=native_call(handle,compiler.compile_active,target.resolve(strict=True),hwnd)
                    rep=rootdir/f"{name}_编译报告.json"
                    write_json(rep,actual)
                    final=reader.inspect(target,out/"CXC");summary=compile_summary(actual,final)
                    proof=pds_evidence(final,piece,spec["pieces"][name])
                    write_json(rootdir/f"{name}_针格回读.json",final,True)
                    entry.update(proof,compile_status="已编译并核验",compile_report=rep.name,compile_summary=summary)
                    write_json(progress,batch,True)
                    print(f"  {summary['hcd_file']} {summary['hcd_bytes']:,} 字节，警告 {summary['warning_lines']} 行。",flush=True)
                entry["operating_sha256"]=operating_bytes(target,reader)
                write_json(progress,batch,True)
                native_call(handle,adapter.close_exported_board,hwnd,pid,target)
                finalize_closed(out,target,entry,piece,spec["pieces"][name],reader,compiler)
                write_json(progress,batch,True)
        finally:
            handle.Close()


def export_three(out, products, spec, exe_path=None, compile_pieces=False, resume=False):
    adapter=importlib.import_module("恒强自动化");reader=importlib.import_module("核验恒强PDS")
    compiler=importlib.import_module("编译试制花样") if compile_pieces else None
    selected=full_pieces(products,spec);rootdir=out/"PDS";progress=rootdir/"三片导出进度.json"
    exe=identify_exe(exe_path or OFFICIAL_EXE)
    # 锁覆盖读取、原件验证、重启与最终清单提交；不能同时续跑与新导出。
    with mutex(r"Local\Cixing_HQ16_ThreePieces_"+OFFICIAL_SHA[:16]):
        if resume:
            batch=read_json(progress)
            if (batch.get("status")!="中止" or batch.get("selected")!=[p["file"] for p in selected]
                    or batch.get("exe_sha256")!=OFFICIAL_SHA or normalized(batch["executable"])!=normalized(exe)
                    or bool(batch.get("compile_requested"))!=compile_pieces
                    or not batch.get("recoverable_exit")
                    or batch.get("restarts",0)>=1):
                raise ValueError("批次未记录可恢复的进程退出，或已经用完一次恢复。")
            if matching_pids(adapter,exe):
                raise ValueError("已有恒强进程，原失败批次保持不动；请勿在其它实例上恢复。")
        else:
            rootdir.mkdir()
            batch={"status":"准备恒强","selected":[p["file"] for p in selected],"saved":[],
                   "executable":str(exe),"exe_sha256":OFFICIAL_SHA}
            if compiler:batch["compile_requested"]=True
            write_json(progress,batch)
        restart=resume;done=set();document=None
        try:
            while True:
                if restart:
                    if matching_pids(adapter,exe):
                        raise ValueError("存在恒强用户进程，不在其它实例上自动恢复。")
                    done,document=recover_file(out,batch,spec,selected,reader,compiler)
                    batch.setdefault("recovery_history",[]).append({"pid":batch.get("pid"),"piece":batch["current_piece"],
                        "reason":batch.get("error"),"verified":sorted(done),"reopen":document.name if document else None})
                    batch["restarts"]=1;batch["recoverable_exit"]=False
                    write_json(progress,batch,True)
                if len(done)==len(selected):break
                try:
                    session(out,batch,spec,selected,exe,adapter,reader,compiler,done,document,restart)
                    break
                except NativeExited as exc:
                    batch.update(recoverable_exit=True,error=str(exc))
                    write_json(progress,batch,True)
                    if batch.get("restarts",0)>=1:raise
                    restart=True
            for entry in batch["saved"]:
                piece=next(p for p in selected if p["file"]==entry["cxc"])
                retain_editable_recipe(out,entry,piece,spec,reader,compiler)
                write_json(progress,batch,True)
            batch.update(status="三片已保存并回读",current_piece=None)
            batch.pop("error",None);batch["recoverable_exit"]=False
            if compiler:
                summaries=[entry["compile_summary"] for entry in batch["saved"]]
                batch["status"]="三片已编译并核验"
                batch["compile_totals"]={k:sum(s[k] for s in summaries) for k in
                    ("warning_lines","error_lines","long_yarn_lines","carrier_not_home_lines","review_line_count")}
            write_json(progress,batch,True)
            return batch
        except Exception as exc:
            for entry in batch["saved"]:
                if entry.get("compile_status")=="等待核验":
                    entry.update(compile_status="未完成",compile_error=str(exc))
            if not batch.get("recoverable_exit"):
                batch["recoverable_exit"]=False
            batch.update(status="中止",error=str(exc))
            write_json(progress,batch,True)
            raise RuntimeError(f"{exc}  已完成项目与当前片可查 {progress}") from exc
