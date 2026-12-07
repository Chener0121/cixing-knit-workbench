"""从离线 RapidOCR 原文解析三片同页规格单。支持显式人工复核，保留原始 OCR。"""
import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from statistics import median

from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
NAMES = {"前": "前片", "后": "后片", "袖": "袖片"}


def flat(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("後", "后").replace("針", "针")


def cx(row):
    a, _, b, _ = row["box"]
    return (a+b)/2


def cy(row):
    _, a, _, b = row["box"]
    return (a+b)/2


def infer(image_path):
    sys.path.insert(0, str(HERE.parent / "离线工艺单助手"))
    from rapid_backend import recognize
    return recognize(str(image_path))


def load_rows(ocr, review):
    rows = [{"text":r["text"], "box":r.get("upright_box",r["box"]), "origin":"OCR",
             "confidence":r.get("confidence")} for r in ocr["lines"]]
    additional = [(r, "局部OCR") for r in ocr.get("local_readings", []) if r.get("text")]
    additional.extend((r, "人工看图") for r in review.get("lines", []))
    for item, origin in additional:
        b = item["box"]
        # 仅替换实际重合度高的 OCR 原文，防止相邻行被覆盖。
        idx, largest = None, 0
        for i, row in enumerate(rows):
            a = row["box"]
            w = max(0,min(a[2],b[2])-max(a[0],b[0]))
            h = max(0,min(a[3],b[3])-max(a[1],b[1]))
            inter = w*h
            overlap = inter/((a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-inter)
            if overlap > largest:
                largest,idx = overlap,i
        new = dict(item,origin=origin,confidence=item.get("confidence"))
        if largest >= .62:
            new["original_ocr"] = rows[idx]["text"]
            rows[idx]=new
        else:
            rows.append(new)
    return rows


def value(row, result):
    return {"value":result, "evidence":row}


def labeled(rows, pattern, convert=int):
    found=[]
    for row in rows:
        m=re.search(pattern, flat(row["text"]), re.I)
        if m:
            found.append(value(row,convert(m[1])))
    if found and len({f["value"] for f in found}) == 1:
        return found[0]
    return {"value":None, "evidence":None, "candidates":found}


def actions(rows, border_widths):
    out=[]
    for row in sorted(rows,key=cy,reverse=True):
        raw=flat(row["text"])
        # 括号或线框常粘在组末，只有带“支边”文字时才剥离这个注。
        text=re.sub(r"[([]\d+支边.*$", "", raw)
        note=None
        if "支边" in text:
            suffixes=[w+"支边" for w in border_widths if re.search(r"\d"+w+r"支边",text)]
            if len(suffixes)!=1:
                continue
            text=text[:text.index(suffixes[0])]
            note="OCR 将次数与支边宽度连写；以本页带括号的支边标注拆分，须与本段针数平衡交叉核对。"
        m=re.match(r"^(\d{1,2})([+\-])(\d{1,2})\2(\d{1,2})(?!\d)",text)
        if m:
            out.append({"interval":int(m[1]),"sign":m[2],"needles_each_time":int(m[3]),
                        "repeats":int(m[4]),"raw":row,"parse_note":note})
    return out


def read_edge(rows):
    shape, turns = [], []
    for row in rows:
        # 不能抹去“1x1 33 转”中的分词空格，否则会拼成 1x133。
        text = unicodedata.normalize("NFKC", row["text"])
        m = re.search(r"脚\s*:\s*(\d+\s*[xX×*]\s*\d+)\s+([1-9]\d*)\s*转", text)
        if m:
            shape.append(value(row, re.sub(r"[xX*]", "×", flat(m[1]))))
            turns.append(value(row, int(m[2])))
    def single(values):
        return values[0] if values and len({v["value"] for v in values})==1 else {"value":None,"candidates":values}
    return single(shape), single(turns)


def stage_columns(rows, anchors, h):
    pairs=[]
    for row in rows:
        m=re.fullmatch(r"\s*(\d{1,3})\s+(\d{1,4})\s*",row["text"])
        if m:
            pairs.append(dict(turns=int(m[1]),needles=int(m[2]),reference=row))
    cols=[]
    for pair in sorted(pairs,key=lambda p:cx(p["reference"])):
        x=cx(pair["reference"])
        if cols and abs(x-median(cx(p["reference"]) for p in cols[-1]))<1.4*h:
            cols[-1].append(pair)
        else:
            cols.append([pair])
    result={k:[] for k in anchors}
    for col in cols:
        if len(col)<3:continue
        lower=sorted(col,key=lambda p:cy(p["reference"]),reverse=True)
        if any(cy(a["reference"])-cy(b["reference"])>2*h for a,b in zip(lower,lower[1:])):
            continue
        x=median(cx(p["reference"]) for p in col)
        by_distance=sorted(anchors,key=lambda k:abs(anchors[k]["box"][0]-x))
        k=by_distance[0]
        if (len(by_distance)>1 and abs(anchors[by_distance[1]]["box"][0]-x)
                -abs(anchors[k]["box"][0]-x)<2*h):continue
        if not result[k]:
            result[k]=lower
    return result


def check(label, start, steps, bind, sign, end, meaning):
    v0=start["value"]; target=end["value"]
    qty=bind["value"] if bind is not None else 0
    total=None if v0 is None or qty is None or not steps else v0+sign*2*(qty+sum(s["needles_each_time"]*s["repeats"] for s in steps))
    return {"name":label, "status":"一致" if total is not None and total==target else
            "不一致" if total is not None and target is not None else "缺少证据",
            "start":start, "each_side_bind":bind, "steps_per_side":steps, "predicted":total,
            "observed":end,"meaning":meaning}


def check_turns(steps, lane, height, stage, include_tail=False):
    """检验首动作在纸单平织转上发生这一解释，以独立阶段栏为对照。"""
    if not steps or not stage:
        return {"status":"缺少证据"}
    bottom, top = cy(steps[0]["raw"]), cy(steps[-1]["raw"])
    straight = [r for r in lane if re.fullmatch(r"\d+转", flat(r["text"]))]
    lead = sorted((r for r in straight if 0<cy(r)-bottom<=2*height),key=cy)
    tail = sorted((r for r in straight if 0<top-cy(r)<=1.7*height),key=cy,reverse=True) if include_tail else []
    if not lead or (include_tail and not tail):
        return {"status":"缺少平织转标注", "stage":stage}
    first = int(flat(lead[0]["text"])[:-1])
    last = int(flat(tail[0]["text"])[:-1]) if tail else 0
    expression=[first,steps[0]["interval"]*(steps[0]["repeats"]-1)]
    expression.extend(s["interval"]*s["repeats"] for s in steps[1:])
    expression.append(last)
    return {"status":"条件吻合" if sum(expression)==stage["turns"] else "不一致",
            "predicted":sum(expression),"components":expression,"stage":stage,
            "first_straight":lead[0],"last_straight":tail[0] if tail else None,
            "assumption":"第一组第一次动作发生在已标出的平织转；首组其余次数才按该组间隔计算。"}


def analyze(ocr, review, sha):
    rows=load_rows(ocr,review)
    border_widths={w for r in rows for w in re.findall(r"[([](\d+)支边",flat(r["text"]))}
    h=median(r["box"][3]-r["box"][1] for r in rows)
    anchors={}
    for r in rows:
        m=re.search(r"^(前|后|袖)(?:片|幅)?[:：]开\d+支",flat(r["text"]))
        if m and m[1] in anchors:
            raise ValueError("同一部位有多个开针锚点，请按尺码分开。")
        if m:anchors[m[1]]=r
    if set(anchors)!=set(NAMES):
        raise ValueError("未确认三片独立开针标签，不能按默认列序猜测。")
    cols=stage_columns(rows,anchors,h)
    doc={"source_sha256":sha,"pixel_size":[ocr["upright_width"],ocr["upright_height"]],
         "coordinates":"原图摆正显示，左上原点，box=[左,上,右,下]，顺序按织造由下向上。",
         "header":{"size":labeled(rows,r"尺码[:：]?([XSML]+)",str),"gauge":labeled(rows,r"针号[:：]?(\d+)针"),
                   "style":labeled(rows,r"生产编号[:：]([A-Z0-9-]+)",str),
                   "yarn":labeled(rows,r"^毛料[:：](.+)$",str),"collar_needles":labeled(rows,r"领贴[:：]开(\d+)支")},
         "pieces":{},"review_flags":[],
         "terms":{"p-q-r":"三个数分别是间隔、每次每侧针数和次数。须按所在部位区别收针、加针及停针。",
                  "两边各套针":"此处按两侧各移出相同数量计入针数平衡。实际翻、套动作须由工艺指定。",
                  "停针":"保留对应线圈，退出该段同时编织的针位。停针数量不能直接当作已经收掉的针数。",
                  "齐织":"直织相应转数；是否带上此前停针按该段流程核对。",
                  "支边／无边":"图注的收边方式。括号内支边宽度不重复计入每次收针数。",
                  "圆筒、结上梳、面1支包":"底部起口细节，在逐行证据中保留供恒强起底模块匹配。",
                  "转":"纸单工艺单位，编译行数还与机型系统数、针法、起底及停针相关。"}}
    parts=doc["pieces"]
    for k,anchor in anchors.items():
        x=anchor["box"][0]; ay=cy(anchor)
        lane=[r for r in rows if x-1.35*h<=r["box"][0]<=x+2.4*h and cy(r)<=ay+h]
        edge=[r for r in lane if ay-3*h<cy(r)<ay]
        structure, edge_turn = read_edge(edge)
        total=labeled(lane,r"(?:衫身|袖身)共(\d+)转")
        lower=cols[k]
        table=[value(s["reference"],s["needles"]) for s in lower]
        cast=labeled([anchor],r"开(\d+)支")
        bind=labeled(lane,r"两边各套针(\d+)支")
        near=[r for r in lane if cy(r)>=ay-15*h and cy(r)<=ay]
        boundary=labeled(near,r"(\d+)转夹边")
        outline=actions(near,border_widths)
        if not lower or cast["value"] is None or bind["value"] is None:
            raise ValueError(f"{NAMES[k]}的开针、套针或阶段栏不完整，无法检查。")
        part={"cast_on":cast,"edge_structure":structure,"edge_turns":edge_turn,"body_turns":total,
              "body_structure":labeled(lane,r"(?:衫身|袖身)[:：](单边|双面|平针)",str),
              "stage_table_bottom_to_top":lower,"checks":[]}
        used=[r for r in lane if ay-16*h<cy(r)<=ay+h and not re.fullmatch(r"\d+\s+\d+",r["text"])]
        part["chart_evidence_bottom_to_top"]=sorted(used,key=cy,reverse=True)
        checks=part["checks"]
        def at(i):return table[i] if i < len(table) else {"value":None,"evidence":None}
        if k=="袖":
            inc=[s for s in outline if s["sign"]=="+"]
            dec=[s for s in outline if s["sign"]=="-" and cy(s["raw"])<cy(bind["evidence"])]
            checks.append(check("袖身双侧加针",cast,inc,None,1,at(0),"首行阶段表列加针完成后的宽度。"))
            checks.append(dict(name="袖身直织段保留宽度",predicted=at(0)["value"],observed=at(1),
                               status="一致" if at(0)["value"]==at(1)["value"] else "不一致"))
            checks.append(check("袖山双侧收针",at(1),dec,bind,-1,at(len(table)-1),"到袖山顶宽度"))
            part["turn_checks"]={"袖身加针段":check_turns(inc,lane,h,lower[0]),
                                 "袖山段":check_turns(dec,lane,h,lower[-1],True)}
        else:
            checks.append(dict(name="开针对阶段栏",predicted=cast["value"],observed=at(0),
                               status="一致" if cast["value"]==at(0)["value"] else "不一致"))
            div=cy(boundary["evidence"]) if boundary["evidence"] else None
            dec=[s for s in outline if div is not None and div<cy(s["raw"])<cy(bind["evidence"]) and s["sign"]=="-"]
            checks.append(check("夹位双侧收针",cast,dec,bind,-1,at(1),"到夹位后的片宽"))
            part["turn_checks"]={"夹位收针段":check_turns(dec,lane,h,lower[1] if len(lower)>1 else None)}
            shoulder=[s for s in outline if div is not None and cy(s["raw"])<div and s["sign"]=="-"]
            # 双肩停针后，栏中由大变小的下一宽度对应中央标注。
            smaller=next((t for t in table[2:] if t["value"]<at(1)["value"]),{"value":None,"evidence":None})
            checks.append(check("双肩停针分配",at(1),shoulder,None,-1,smaller,
                                "片宽按双肩暂时停针及中央针数分摊；此算式表示分配。"))
            neck_base=labeled(lane,r"中(?:停|落)(\d+)支分边收领")
            # 领口注释在衣片正文右上方；用本列最近的“领：…转”定位。
            neck_rows=[r for r in rows if re.fullmatch(r"领[:：]\d+转",flat(r["text"]))
                       and x+2*h<r["box"][0]<x+10*h]
            neck=sorted(neck_rows,key=lambda r:abs(r["box"][0]-x))[:1]
            area=[]
            if neck:
                n=neck[0]
                area=[r for r in rows if n["box"][0]-h<=r["box"][0]<=n["box"][0]+2.3*h
                      and cy(n)-5.5*h<=cy(r)<=cy(n)+.5*h]
            neck_rules=[s for s in actions(area,border_widths) if s["sign"]=="-"]
            checks.append(check("领口中央向两侧分配",neck_base,neck_rules,None,1,smaller,
                                "中间针数加两侧收领／停针所占宽度，核对领口分配。"))
            part["neck_evidence"]=sorted(area,key=cy,reverse=True)
        turns=sum(s["turns"] for s in lower)
        part["stage_turn_sum"]={"sum":turns,"header":total["value"],
              "status":"一致" if turns==total["value"] else "不可直接相加",
              "note":"阶段栏逐行相加的独立检查。领部和肩部可能在同一转同时工作，不据此生成额外转数。"}
        parts[NAMES[k]]=part
    if doc["header"]["style"]["value"] is None:doc["review_flags"].append("生产编号未填，不能建立款号。")
    if doc["header"]["yarn"]["value"] is None:doc["review_flags"].append("毛料未注明，纱线、度目和分配仍需确认。")
    for name,p in parts.items():
        for c in p["checks"]:
            if c["status"]!="一致":doc["review_flags"].append(name+" "+c["name"]+"："+c["status"])
        if p["stage_turn_sum"]["status"]!="一致":doc["review_flags"].append(name+" 阶段转数有重叠或另行标注，不能简单相加。")
    misc=[r for r in rows if re.search(r"\d+[·。]\d+[·。]\d+|领位间纱",flat(r["text"]))]
    if misc:
        doc["neck_position_annotation"]=misc
        doc["review_flags"].append("后领位间纱旁另有数字标注，与中央针数的具体关系需人工确定。")
    for r in rows:
        m=re.search(r"(\d+(?:[vV]\d+)+)[,，]?间纱完", flat(r["text"]))
        if m:
            counts=list(map(int,re.split(r"[vV]",m[1])))
            doc["collar_spacing"]={"numbers":counts,"number_sum":sum(counts),"v_count":len(counts)-1,
                "cast_on":doc["header"]["collar_needles"],"raw":r,"status":"V记号的针位含义待核，未生成动作。"}
            doc["review_flags"].append("领贴间纱的数段和 V 记号可定位，V 的针法含义须由制版师确认。")
            break
    doc["review_flags"].append("夹边扭叉、套针、停针顺序及起底罗纹的恒强动作设置需单独核对。")
    return doc


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("image",type=Path);p.add_argument("--output-dir",required=True,type=Path)
    p.add_argument("--ocr",type=Path,help="复用本工具输出的同源 OCR 原始行")
    p.add_argument("--review",type=Path,help="选用能与原图 SHA-256 匹配的人工看图转录")
    a=p.parse_args();sha=hashlib.sha256(a.image.read_bytes()).hexdigest();a.output_dir.mkdir(parents=True,exist_ok=True)
    with Image.open(a.image) as im:size=list(ImageOps.exif_transpose(im).size)
    if a.ocr:
        ocr=json.loads(a.ocr.read_text(encoding="utf-8-sig"))
        if ocr.get("source_sha256")!=sha:raise ValueError("OCR 和原图指纹不同")
    else:
        ocr=infer(a.image);ocr["source_sha256"]=sha
        (a.output_dir/"OCR原始行.json").write_text(json.dumps(ocr,ensure_ascii=False,indent=1),encoding="utf8")
    review=json.loads(a.review.read_text(encoding="utf-8-sig")) if a.review else {}
    if review and (review.get("source_sha256")!=sha or review.get("size")!=size):raise ValueError("人工复核和原图不匹配")
    doc=analyze(ocr,review,sha)
    output=a.output_dir/"三片轮廓与针数.json"
    output.write_text(json.dumps(doc,ensure_ascii=False,indent=2),encoding="utf8")
    print(str(output));print([(k,[(c["name"],c["predicted"],c["status"]) for c in v["checks"]]) for k,v in doc["pieces"].items()])

if __name__=="__main__":main()
