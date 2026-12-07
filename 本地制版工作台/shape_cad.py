"""用经确认的恒强数字试制档将已审核的身片 CXC 原生展开为 PDS。"""
import argparse
from argparse import Namespace
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

HERE=Path(__file__).resolve().parent
CAD=HERE.parent/"12针新样单"
if str(CAD) not in sys.path:
    sys.path.insert(0,str(CAD))

PROFILE="h3_7g52_trial"
LABEL="恒强 H3 · 7 针/寸 · 52 英寸 · 三系统无起底板（数字试制）"
PROFILES={PROFILE:(7,LABEL),"h3_12g52_trial":(12,"恒强 H3 · 12 针/寸 · 52 英寸 · 三系统无起底板（数字试制）")}
PARTS={"front":"前片","back":"后片","sleeve":"袖片"}


def profile_choices():
    return [(label,key) for key,(_,label) in PROFILES.items()]


def prepare(pieces,gauge=7):
    items=[]
    for entry in pieces:
        part=entry["part"]
        if part not in PARTS or any(item["part"]==part for item in items):
            raise ValueError("部位应为前片、后片或袖片，每个部位在一批中只能出现一次。")
        path=Path(entry["cxc_path"]).resolve(strict=True)
        raw=path.read_bytes()
        if path.suffix.lower()!=".cxc" or len(raw)!=15726:
            raise ValueError(f"{path.name} 与本机 F4 模板长度或扩展名不符。")
        needles=Decimal(str(entry["needles"]))
        turns=Decimal(str(entry["turns"]))
        if (not needles.is_finite() or needles!=int(needles) or not 1<=needles<=52*gauge or
                not turns.is_finite() or turns<=0):
            raise ValueError(f"{PARTS[part]}的开针或罗纹转数无法用于所选档位。")
        if struct.unpack_from("<I",raw,4)[0]!=needles or struct.unpack_from("<f",raw,24)[0]!=float(turns):
            raise ValueError(f"{PARTS[part]}的 CXC 与已审核的开针、罗纹转数不符。")
        body_count=struct.unpack_from("<i",raw,356)[0]
        if not 1<=body_count<=20:
            raise ValueError("未找到本机模板支持的左身动作表。")
        rows=[struct.unpack_from("<d4i",raw,612+128*i) for i in range(body_count)]
        body_turns=sum(r[0]*r[2] for r in rows)
        if not math.isfinite(body_turns) or body_turns<=0:
            raise ValueError(f"{PARTS[part]}的 CXC 没有有效的大身动作。")
        items.append({"part":part,"path":path,"sha256":hashlib.sha256(raw).hexdigest(),
                      "needles":int(needles),"turns":turns,"body_turns":body_turns,
                      "fabric_mode":entry.get("fabric_mode","standard"),"machine_profile":entry.get("machine_profile")})
    if not items:
        raise ValueError("未选择任何已有 CXC 的身片。")
    return items


def native_grids(path):
    """对原生展开后的全部源针格和功能线逐行取指纹，忽略 OLE 容器时间戳。"""
    from 核验恒强PDS import contents,grid
    stream=contents(path.read_bytes())
    result={}
    for name in ("KNIT","FUNC_LINE"):
        width,height,rows=grid(stream,name)
        digest=hashlib.sha256(struct.pack("<III",width,height,len(rows)))
        for y,(x,row) in sorted(rows.items()):
            digest.update(struct.pack("<iiI",y,x,len(row)))
            digest.update(row)
        result[name]=digest.hexdigest()
    return result


def generate_pds(pieces,output_dir,profile_key,confirmed=False):
    """pieces 项含 part、cxc_path、needles 和 turns；输出目录由调用方按批次分配。"""
    if profile_key not in PROFILES or confirmed is not True:
        raise ValueError("请先对照纸单和现场机型，选择并确认数字试制档。")
    import 恒强自动化 as adapter
    from 核验恒强PDS import inspect
    import cad_batch
    from pds_recipe import embedded_recipe, ensure_closed_export

    gauge,label=PROFILES[profile_key]
    entries=prepare(pieces,gauge)
    if any(e["machine_profile"] not in (None,profile_key) for e in entries):
        raise ValueError("导入的 CXC 清单与确认的机型不一致。")
    out=Path(output_dir).resolve()
    out.mkdir(parents=True,exist_ok=True)
    receipt=out/"原生试制记录.json"
    def output(entry):
        suffix="_素组织轮廓_数字试制.pds" if entry["fabric_mode"]=="outline" else "_数字试制.pds"
        return out/(PARTS[entry["part"]]+suffix)
    if any(output(entry).exists() for entry in entries):
        raise FileExistsError("试制输出目录已有同名衣片，请使用新的批次目录。")
    result={"profile_key":profile_key,"profile_label":label,"completed":False,"files":[],
            "scope":"数字试制源花样；无起底板。现场针距、上梳及实际下机效果待核。"}
    if any(entry["fabric_mode"]=="outline" for entry in entries):
        result["scope"]="素组织三片轮廓数字试制；珠地、单扒收等原单组织及上机工艺待制版师实现。"
    cad_batch.write_json(receipt,result)
    try:
        adapter.physical_coordinates()
        exe=cad_batch.identify_exe(cad_batch.OFFICIAL_EXE)
        with cad_batch.mutex(r"Local\Cixing_HQ16_ThreePieces_"+cad_batch.OFFICIAL_SHA[:16]):
            (main,pid,_,_),started=cad_batch.open_official(adapter,exe)
            with cad_batch.mutex(fr"Local\HQPDS_CXC_Export_{pid}"):
                for index,entry in enumerate(entries):
                    current=cad_batch.unique_root(adapter.roots(),exe,pid,main)
                    if not current:
                        raise RuntimeError("原恒强窗口已经关闭。")
                    cad_batch.ensure_available(adapter,main,pid,started and index==0)
                    target=output(entry)
                    if hashlib.sha256(entry["path"].read_bytes()).hexdigest()!=entry["sha256"]:
                        raise ValueError("CXC 在审核后发生变化。")
                    adapter.save_native(Namespace(cxc=entry["path"],output=target,window_title=current[2],
                        hwnd=main,new_canvas=True,gauge=gauge,needles=entry["needles"],turns=entry["turns"]))
                    check=inspect(target)
                    source=check["源织格"]
                    if check["机器字段"]!={"针床英寸":52,"针号":gauge,"系统数":3}:
                        raise ValueError("PDS 回读机型与试制档不一致。")
                    profile=source["轮廓_画板起行末行及存储左列右列"]
                    if not profile or not check["功能线已记录行"] or not source["非零格数"]:
                        raise ValueError("PDS 源花样或功能线为空。")
                    widths={right-left+1 for start,end,left,right in profile if start<profile[0][0]+64}
                    if entry["needles"] not in widths:
                        raise ValueError("PDS 起口附近织格未回读到纸单开针宽度。")
                    before=native_grids(target)
                    adapter.close_exported_board(main,pid,target)
                    recipe=ensure_closed_export(target,entry["path"])
                    packed=embedded_recipe(target)
                    if (not packed or hashlib.sha256(packed).hexdigest()!=entry["sha256"]
                            or packed!=entry["path"].read_bytes()):
                        raise ValueError("已关闭的 PDS 内嵌工艺与本批已审核 CXC 不一致。")
                    final=inspect(target)
                    if final["机器字段"]!=check["机器字段"] or native_grids(target)!=before:
                        raise ValueError("关闭画板后机器字段、源针格或功能线发生变化。")
                    if final["内嵌CXC"].get("sha256")!=entry["sha256"] or final["sha256"]!=recipe["pds_sha256"]:
                        raise ValueError("最终 PDS 或内嵌工艺的指纹与落盘校验结果不一致。")
                    result["files"].append({"part":entry["part"],"name":target.name,"path":str(target),
                        "fabric_mode":entry["fabric_mode"],
                        "bytes":final["文件字节"],"sha256":final["sha256"],"cxc_sha256":entry["sha256"],
                        "embedded_recipe_bytes":len(packed),"embedded_recipe_sha256":entry["sha256"],
                        "embedded_recipe_verified":True,
                        "knit_sha256":before["KNIT"],"function_sha256":before["FUNC_LINE"],"closed_verified":True,
                        "needles":entry["needles"],"turns":float(entry["turns"]),"body_turns":entry["body_turns"],
                        "source_rows":source["非零行"],"source_cells":source["非零格数"],
                        "max_span":source["最大非零跨度"],"machine":check["机器字段"]})
                    cad_batch.write_json(receipt,result,True)
        result["completed"]=True
    except Exception as exc:
        result["error"]=str(exc)
        raise
    finally:
        cad_batch.write_json(receipt,result,True)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",type=Path,required=True,help="本次已审核的各片 CXC 产品 JSON 列表")
    parser.add_argument("--out",type=Path,required=True,help="此批次的独立 PDS 目录")
    parser.add_argument("--profile",choices=list(PROFILES),required=True,help="用户选择的原生数字试制档")
    parser.add_argument("--confirmed",action="store_true",help="用户已明确接受此档的数字试制条件")
    args=parser.parse_args()
    if not args.confirmed:
        parser.error("需要用户明确选择数字试制机型并勾选确认。")
    import pythoncom
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        pieces=json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        if not isinstance(pieces,list):
            raise ValueError("manifest 应为产品列表。")
        result=generate_pds(pieces,args.out,args.profile,args.confirmed)
        print(json.dumps(result,ensure_ascii=False))
    except (KeyError,TypeError,ValueError,OSError,RuntimeError,ArithmeticError,pythoncom.com_error) as exc:
        parser.exit(1,f"试制停止：{exc}\n")
    finally:
        pythoncom.CoUninitialize()


if __name__=="__main__":
    main()
