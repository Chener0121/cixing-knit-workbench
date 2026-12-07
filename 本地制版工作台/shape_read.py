"""按原始纸单的文字和分区取可编辑候选。所有 box 均为摆正原图像素。"""
from pathlib import Path
from statistics import mean
import re
import sys
import tempfile
import unicodedata

from PIL import Image, ImageOps


PART_LABEL = {"back":"后片", "front":"前片", "sleeve":"袖片"}
# 坐标以摆正画布宽高为1，横坐标用文本起点，纵坐标用该行中心。
BODY_X = {"back":(.276,.370), "front":(.535,.612), "sleeve":(.777,.875)}
STAGES = {"back":(.207,.277,.444,.590), "front":(.480,.538,.458,.605),
          "sleeve":(.830,.900,.346,.420)}
NECK_X = {"back":(.385,.452), "front":(.620,.710)}
GROUP_REGIONS = {
    "back":{"arm_rows":(.284,.336,.689,.754),"shoulder_rows":(.284,.330,.599,.644),
            "neck_rows":(.399,.452,.423,.465)},
    "front":{"arm_rows":(.548,.594,.689,.754),"shoulder_rows":(.548,.594,.577,.626),
             "neck_rows":(.628,.704,.448,.540)},
    "sleeve":{"increase_rows":(.792,.852,.759,.787),"cap_rows":(.793,.854,.602,.695)},
}
GROUP_LABELS = {"arm_rows":"夹位收针", "shoulder_rows":"肩部停针", "neck_rows":"收领",
                "increase_rows":"袖身加针", "cap_rows":"袖山收针"}
ACTION_HINT = "由下向上。每段填“间隔,每侧针数,次数,边宽”，针数均为正；多段用英文分号分开。"
STAGE_HINT = "由下向上，每段填“转/针”，多段用英文分号分开；领部与肩部可能重叠。"


def normal(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("×","x")


def infer(path):
    here = Path(__file__).resolve().parent
    helper = here.parent / "离线工艺单助手"
    if str(helper) not in sys.path:
        sys.path.insert(0, str(helper))
    from rapid_backend import recognize
    return recognize(str(path))


def evidence(row):
    return {key:row.get(key) for key in ("text","box","confidence","origin")}


def crop_evidence(path, box, width, height):
    """对印刷机号单行另行两倍识读，同时保留相对位置，回算原图坐标。"""
    with Image.open(path) as image:
        img = ImageOps.exif_transpose(image).convert("RGB")
        bounds = tuple(round(v * (width if i % 2 == 0 else height)) for i,v in enumerate(box))
        x0,y0,x1,y1 = bounds
        crop = img.crop(bounds)
        scale = min(5., 940 / max(1, crop.width))
        target = (max(1, round(crop.width*scale)), max(1, round(crop.height*scale)))
        enlarged = crop.resize(target, Image.Resampling.LANCZOS)
    with tempfile.TemporaryDirectory(prefix="cixing-shape-ocr-") as tmp:
        out = Path(tmp)/"line.png"
        enlarged.save(out)
        result = infer(out)
    rows = []
    for row in result["lines"]:
        a,b,c,d = row.get("upright_box") or row["box"]
        rect = [round(x0+a*(x1-x0)/target[0]),round(y0+b*(y1-y0)/target[1]),
                round(x0+c*(x1-x0)/target[0]),round(y0+d*(y1-y0)/target[1])]
        rows.append({"text":row["text"],"box":rect,"confidence":row.get("confidence"),"origin":"原图局部OCR"})
    return rows


class Page:
    def __init__(self, ocr):
        self.w=ocr.get("upright_width") or ocr["width"]
        self.h=ocr.get("upright_height") or ocr["height"]
        self.rows=[{"text":row["text"],"box":list(row.get("upright_box") or row["box"]),
                    "confidence":row.get("confidence"),"origin":"整页OCR"} for row in ocr["lines"]]

    def zone(self,x0,x1,y0,y1):
        return [r for r in self.rows if x0 <= r["box"][0]/self.w < x1 and
                y0 <= (r["box"][1]+r["box"][3])/(2*self.h) < y1]

    def body(self,part,y0,y1):
        return self.zone(*BODY_X[part],y0,y1)


class Result:
    def __init__(self):
        self.fields=[]
        self.by_key={}
        self.flags=[]
        self.pieces={p:{"actions":[],"stages":[]} for p in PART_LABEL}

    def add(self,key,label,val,rows=(),hint="",status=None):
        if val is None or val=="":
            val=None
        f={"key":key,"label":label,"value":None if val is None else str(val),"evidence":[evidence(r) for r in rows],
           "status":status or ("缺失" if val is None else "候选"),"note":hint}
        self.fields.append(f); self.by_key[key]=f
        return f

    def read(self,key,label,rows,pattern,hint="",status=None):
        matches=[(m[1],r) for r in rows if (m:=re.search(pattern,normal(r["text"])))]
        variants=set(val for val,r in matches)
        val=matches[0][0] if len(variants)==1 else None
        if len(variants)>1:
            hint=(hint+" 同区域候选冲突："+"、".join(sorted(variants))).strip()
        return self.add(key,label,val,[r for v,r in matches],hint,status if val is not None else None)

    def issue(self,key,text):
        f=self.by_key.get(key)
        if f:
            f["status"]="待核" if f["value"] is not None else "缺失"
            f["note"]=(f["note"]+" "+text).strip()
        self.flags.append(text)


def parse_stages(page,out,part):
    zone=page.zone(*STAGES[part])
    # 有的行两列在同一框，有的分别识别。只合并同一高度的纯数字框。
    rows=[]
    for r in zone:
        t=unicodedata.normalize("NFKC",r["text"]).strip()
        if re.fullmatch(r"\d+(?:\s+\d+)?",t):
            y=(r["box"][1]+r["box"][3])/2
            rows.append((y,r,[int(n) for n in t.split()]))
    bands=[]
    for y,r,values in sorted(rows,key=lambda x:x[0]):
        if not bands or abs(mean(q[0] for q in bands[-1])-y)>page.h*.008:
            bands.append([])
        bands[-1].append((y,r,values))
    records=[]; invalid=False
    for band in reversed(bands):
        band.sort(key=lambda d:d[1]["box"][0])
        tokens=[n for y,r,values in band for n in values]
        if len(tokens)!=2:
            invalid=True;continue
        records.append({"turns":tokens[0],"needles":tokens[1],"evidence":[evidence(r) for y,r,v in band]})
    out.pieces[part]["stages"]=records
    # 不指定纸单数字；版式上前后阶段栏6行，袖子3行；缺一行时保留其它原文供补录。
    expected=3 if part=="sleeve" else 6
    status="待核" if invalid or len(records)!=expected else None
    field=out.add(part+"_stages",PART_LABEL[part]+"阶段（转/针）",
                  ";".join(f"{r['turns']}/{r['needles']}" for r in records) or None,
                  [s for r in records for s in r["evidence"]],STAGE_HINT,status)
    if status: out.issue(field["key"],PART_LABEL[part]+"阶段栏缺格或行数与版式不符，需对原图。")
    return records


def reread_action_rows(path,page):
    """对符号破损的收放针行单独放大复读；保留原始拼写供人工复核。"""
    for r in list(page.rows):
        compact=normal(r["text"])
        if not re.match(r"^\d+[-+]\d+[a-zA-Z~]{1,3}\d+",compact):
            continue
        x0,y0,x1,y1=r["box"]
        box=(max(0,(x0-6)/page.w),max(0,(y0-5)/page.h),
             min(1,(x1+6)/page.w),min(1,(y1+5)/page.h))
        original=re.match(r"^(\d+)([+-])(\d+)[A-Za-z~]{1,3}(\d+)",compact)
        for v in crop_evidence(path,box,page.w,page.h):
            text=normal(v["text"])
            match=re.match(r"^(\d+)([+-])(\d+)([-+A-Za-z~]{1,3})(\d+)",text)
            if not match or (match[1],match[2],match[3],match[5])!=original.groups():continue
            r["local_reading"]=evidence(v)
            if match[4]==match[2]:
                r["parser_text"]=v["text"]
            else:
                # 两个实际像素识读独立给出同样三组数字；损坏的第二个符号保留为人工待核。
                r["tentative_numbers"]=[int(match[1]),match[2],int(match[3]),int(match[5])]
            break



def read_group(page,out,part,group):
    x0,x1,y0,y1=GROUP_REGIONS[part][group]
    section=page.zone(x0,x1,y0,y1)
    nearby=page.zone(x0,min(1,x1+.13),y0,y1)
    # 只继承同一段旁边以括号标出的边宽。袖顶单列“无边”覆写括号里的4支边。
    edge_marks=[(int(m[1]),r) for r in nearby if (m:=re.search(r"[\(\[]?(\d+)支边",normal(r["text"])))]
    edge_set={v for v,r in edge_marks}
    noedge=[r for r in nearby if "无边" in normal(r["text"])]
    default=0 if group in ("shoulder_rows","increase_rows") or (group=="neck_rows" and
                  (bool(noedge) or any("停针" in r["text"] for r in nearby))) else None
    if len(edge_set)==1:default=edge_marks[0][0]
    sign_expected="+" if group=="increase_rows" else "-"
    actions=[]; unread=[]
    for r in sorted(section,key=lambda q:q["box"][1],reverse=True):
        text=normal(r.get("parser_text",r["text"]));m=re.match(r"^(\d+)([-+])(\d+)\2(\d+)(?!\d)",text)
        tentative=r.get("tentative_numbers")
        if m:
            interval,sign,needles,repeats=int(m[1]),m[2],int(m[3]),int(m[4])
        elif tentative:
            interval,sign,needles,repeats=tentative
        else:
            if re.match(r"^[+-]?\d.*[+-]\d",text):unread.append(r)
            continue
        edge=0 if "无边" in text else default
        ev=[r]
        if r.get("local_reading"):ev.append(r["local_reading"])
        if edge and edge_marks and not re.search(r"\d+支边",text): ev.append(edge_marks[0][1])
        status="候选" if sign==sign_expected and edge is not None and not tentative else "待核"
        actions.append({"group":group,"interval":interval,"delta":needles*(1 if sign=="+" else -1),
                        "repeats":repeats,"edge":edge,"status":status,"evidence":[evidence(a) for a in ev]})
    out.pieces[part]["actions"].extend(actions)
    def token(a):
        edge="?" if a["edge"] is None else a["edge"]
        return f"{a['interval']},{abs(a['delta'])},{a['repeats']},{edge}"
    status="待核" if actions and (unread or any(a["status"]!="候选" for a in actions)) else None
    f=out.add(part+"_"+group,PART_LABEL[part]+GROUP_LABELS[group],";".join(map(token,actions)) or None,
              [r for a in actions for r in a["evidence"]]+unread+[r for v,r in edge_marks]+noedge,ACTION_HINT,status)
    if unread or any(a["status"]!="候选" for a in actions):
        out.issue(f["key"],f["label"]+"存在未完整识别的段或边宽。")


def extract_piece(page,out,part):
    lab=PART_LABEL[part]
    def read(suffix,label,rows,pattern,hint=""):
        return out.read(part+"_"+suffix,lab+label,rows,pattern,hint)
    allrows=page.body(part,.338,.934)
    pref={"back":"后","front":"前","sleeve":"袖"}[part]
    read("cast_on","起针",allrows,pref+r"(?:片|幅)?[:：]开(\d+)支")
    rib=read("rib_structure","罗纹组织",allrows,r"脚:([0-9]+[xX][0-9]+)")
    if rib["value"]:rib["value"]=re.sub("[xX]","×",rib["value"])
    read("rib_turns","罗纹转数",allrows,r"脚:.*?(\d+)转$")
    read("rib_slant","斜针原文",allrows,r"脚:.*?(斜\d+支)")
    read("body_turns","身总转数",allrows,r"(?:衫身|袖身)共(\d+)转")
    read("body_structure","大身组织",allrows,r"(?:衫身|袖身):(.+)")
    read("start_instruction","上梳和过渡",allrows,r"(.+上梳.+转)")
    read("bind_off","两侧各套针数",allrows,r"两边各套针(\d+)支")
    stages=parse_stages(page,out,part)
    for group in GROUP_REGIONS[part]:read_group(page,out,part,group)
    lone=r"^(\d+)转$"
    if part=="sleeve":
        for suffix,label,lo,hi in [("increase_first","首次加针前转数",.780,.812),
                ("before_cap","袖山前直织转数",.735,.764),("cap_first","首次袖山收针前转数",.687,.719),
                ("cap_finish","袖顶直织转数",.579,.605)]:
            read(suffix,label,page.body(part,lo,hi),lone)
        read("top_mark","袖顶记号",allrows,r"(中挑孔)")
        return
    front=part=="front"
    read("arm_first","首次夹位收针前转数",page.body(part,.743,.779),lone)
    read("shoulder_first","停肩前直织转数",page.body(part,.622 if front else .643,.650 if front else .673),lone)
    read("shoulder_finish","停肩后齐织转数",page.body(part,.548,.577),r"齐织(\d+)转")
    neckrows=page.zone(*NECK_X[part],.39,.568)
    read("neck_first","领口首次转数",neckrows,r"领[:：](\d+)转")
    read("neck_finish","领口末段齐织转数",neckrows,lone if front else r"齐织(\d+)转")
    read("center","中央开领针数",allrows,r"(?:中停|中落)(\d+)支")
    read("shoulder_left","左肩总针数",allrows,r"^(\d+)支\(\d+支\)\d+支")
    read("shoulder_right","右肩总针数",allrows,r"^\d+支\(\d+支\)(\d+)支")
    if len(stages)==6:
        neckstage=stages[-1];mid=stages[2]
    else:
        neckstage=None;mid=None
    out.add(part+"_middle_turns",lab+"夹位上方阶段转数",mid["turns"] if mid else None,
            mid["evidence"] if mid else [],"阶段栏由下向上第3段；夹边扭叉针格需单独确认。")
    out.add(part+"_neck_turns",lab+"领深总转数",neckstage["turns"] if neckstage else None,
            neckstage["evidence"] if neckstage else [],"阶段栏最上一行，领与肩横向分配在大身顶部重叠。")
    a=out.by_key[part+"_body_turns"];n=out.by_key[part+"_neck_turns"]
    direct=read("split_cue","纸单开领提示",allrows,r"((?:第\d+次停膊|[0-9]+转)(?:中停|中落)\d+支分边收领)")
    if front:
        read("neck_middle_offset","夹位后至中落的转数",allrows,r"(\d+)转中落\d+支分边收领")
        note=read("neck_split_stitch","首段收领做法",neckrows,r"(无边分两行收)")
        if note["value"]:note["status"]="待核";note["note"]="纸面注明的针法，具体分两行动作需工艺师核定。"
    else:
        read("neck_shoulder_index","开领在第几次停肩",allrows,r"第(\d+)次停膊中停\d+支分边收领")
    split=int(a["value"])-int(n["value"]) if a["value"] and n["value"] and direct["value"] else None
    out.add(part+"_neck_split_at",lab+"开领时的大身累计转数",split,
            a["evidence"]+n["evidence"]+direct["evidence"],"由大身总转数减纸面领深得到；与原图开领提示对照。")
    s=read("twist","夹边扭叉原文",allrows,r"(\d+转夹边[0-9/]+支扭叉)")
    if s["value"]:s["status"]="待核";s["note"]="识读到纸面说明，扭叉的实际前后床针格需工艺师确认。"


def extras(page,out,headerrows):
    o=out.read("gauge_text","前后幅袖针号原文",headerrows,r"针号:([^()针]+)针", "保留纸面印字。复合机号由工艺师核定设备。")
    if o["value"] and not o["value"].isdigit():o["status"]="待核";out.flags.append("前后幅袖所印机号含多个数字和点号，需确认实际生产设备。")
    out.read("style","款式编号",page.zone(.30,.69,.01,.08),r"款式编号:([A-Z0-9_-]+)")
    out.read("size","尺码",page.zone(0,.14,.035,.09),r"尺码([A-Z0-9]+)")
    out.read("body_density_text","单边平方原文",page.zone(.104,.24,.166,.204),r"平方:(.+)")
    out.read("rib_density_text","罗纹平方原文",page.zone(.104,.24,.247,.289),r"平方:(.+)")
    collar=page.zone(.26,.47,.09,.32)
    out.read("collar_gauge","领贴针号",collar,r"领贴(\d+)针")
    out.read("collar_cast_on","领贴起针",collar,r"领贴:开(\d+)支")
    collar_rib=out.read("collar_rib_structure","领贴罗纹组织",collar,r"^(\d+[xX]\d+)$")
    if collar_rib["value"]:collar_rib["value"]=re.sub("[xX]","×",collar_rib["value"])
    out.read("collar_rib_turns","领贴罗纹转数",collar,r"^(\d+)转$")
    out.read("collar_spacing","领贴间纱的V标记",collar,r"^(\d+(?:[vV]\d+)+)[,，]")
    out.read("back_neck_annotation","后领间纱旁的独立标注",page.zone(.38,.47,.35,.39),
             r"^(\d+[。·.]\d+[。·.]\d+)$","照录纸面；与肩领中央针数的关系待核。","待核")


def validate_candidates(out):
    """各段算式从动作候选独立算一次，保留与纸面阶段栏的差异。"""
    def value(name):
        f=out.by_key[name]["value"]
        return int(f) if f is not None and str(f).isdigit() else None
    def compare(key,computed,observed,term):
        if computed is None or observed is None:return
        if computed!=observed:
            out.issue(key,f"{out.by_key[key]['label']}：{term}由动作算得{computed}，阶段／标注为{observed}。")
    for part,detail in out.pieces.items():
        stages=detail["stages"]
        actions=detail["actions"]
        def fld(key):return value(part+"_"+key)
        def group(kind):return [r for r in actions if r["group"]==kind]
        def delta(rows):return sum(r["delta"]*r["repeats"] for r in rows)
        def elapsed(rows,first,finish=0):
            if not rows or first is None or finish is None:return None
            return first-rows[0]["interval"]+finish+sum(r["interval"]*r["repeats"] for r in rows)
        def width(start,bind,rows):
            return start-2*bind+2*delta(rows) if rows and start is not None and bind is not None else None
        if part=="sleeve" and len(stages)==3:
            inc=group("increase_rows");cap=group("cap_rows")
            compare(part+"_increase_rows",width(fld("cast_on"),0,inc),stages[0]["needles"],"加完宽度")
            compare(part+"_increase_rows",elapsed(inc,fld("increase_first")),stages[0]["turns"],"袖身加针段转数")
            compare(part+"_cap_rows",width(stages[1]["needles"],fld("bind_off"),cap),stages[2]["needles"],"袖顶针数")
            compare(part+"_cap_rows",elapsed(cap,fld("cap_first"),fld("cap_finish")),stages[2]["turns"],"袖山转数")
            compare(part+"_body_turns",sum(s["turns"] for s in stages),fld("body_turns"),"全袖身转数")
        elif part!="sleeve" and len(stages)==6:
            arm=group("arm_rows");shoulder=group("shoulder_rows");neck=group("neck_rows")
            compare(part+"_arm_rows",width(fld("cast_on"),fld("bind_off"),arm),stages[1]["needles"],"至夹位片宽")
            compare(part+"_arm_rows",elapsed(arm,fld("arm_first")),stages[1]["turns"],"夹位收针转数")
            compare(part+"_shoulder_rows",width(stages[3]["needles"],0,shoulder),stages[4]["needles"],"肩停针后的中央分配")
            for side in ("left","right"):
                compare(part+"_shoulder_rows",abs(delta(shoulder)) if shoulder else None,fld("shoulder_"+side),"各肩分配")
            c=fld("center")
            compare(part+"_neck_rows",c-2*delta(neck) if c is not None and neck else None,
                    stages[-1]["needles"],"领口分配")
            compare(part+"_neck_rows",elapsed(neck,fld("neck_first"),fld("neck_finish")),stages[-1]["turns"],"领部转数")
            compare(part+"_body_turns",sum(s["turns"] for s in stages[:-1]),fld("body_turns"),"除重叠领部的总转数")
            if part=="front":
                cue=fld("neck_middle_offset")
                split=sum(s["turns"] for s in stages[:2])+cue if cue is not None else None
            else:
                index=fld("neck_shoulder_index")
                intervals=[a["interval"] for a in shoulder for _ in range(a["repeats"])]
                split=(sum(s["turns"] for s in stages[:4])+sum(intervals[1:index])
                       if index is not None and 1<=index<=len(intervals) else None)
            compare(part+"_neck_split_at",split,fld("neck_split_at"),"按开领提示核计的累计转数")
    missing=[f["label"] for f in out.fields if f["value"] is None]
    if missing:out.flags.append("未读全的字段："+"、".join(missing)+"。")
    for key in ("front_neck_split_stitch","back_neck_annotation","back_twist","front_twist"):
        f=out.by_key[key]
        if f["value"]:
            out.flags.append(f"{f['label']}「{f['value']}」：{f['note']}")


def extract_shape(image_path, ocr=None):
    """返回扁平 fields 和逐片 actions/stages。普通照片可手工补录缺失字段。"""
    if ocr is None: ocr=infer(image_path)
    p=Page(ocr); out=Result()
    anchors=0
    for part,prefix in (("back","后"),("front","前"),("sleeve","袖")):
        anchors+=any(re.search(prefix+r"(?:片|幅)?[:：]开\d+支",normal(r["text"])) for r in p.body(part,.845,.94))
    signature=any("智能下数纸" in normal(r["text"]) for r in p.zone(.83,.99,.948,.995))
    slant=any(re.search(r"脚:.*斜\d+支",normal(r["text"])) for r in p.rows)
    applicable=anchors>=2 and (signature or slant)
    source=p
    source.image_path=image_path
    # 先建立统一的可编辑字段，再用部位文字锚点读取不同结构的纸单。
    if not applicable:
        p=Page(ocr)
        p.rows=[]
    machine=p.zone(.095,.236,.085,.128)
    if applicable and image_path:
        try:
            machine+=crop_evidence(image_path,(.105,.092,.244,.121),p.w,p.h)
            reread_action_rows(image_path,p)
        except (OSError,RuntimeError,ValueError) as exc:
            out.flags.append("局部复读未完成："+str(exc))
    extras(p,out,machine)
    for part in PART_LABEL:extract_piece(p,out,part)
    from shape_variants import populate, opening, flat
    blockers=[];review_notes=[]
    found,_=opening(source)
    if applicable:
        validate_candidates(out)
        kind,layout,scope="three_piece","三片下数纸","整前、整后、袖身及独立领贴。"
        missing=[f["label"]+"缺少可确认的图上读数。" for f in out.fields if f["value"] is None]
    else:
        # 空的旧版表只用来登记可编辑列，旧版分区的缺行提示不适用于其他纸型。
        out.flags.clear()
        kind,layout,scope,review_notes=populate(source,out)
        missing=[]
        if kind in ("three_piece","partial") and not out.by_key["gauge_text"]["value"]:
            missing.append("没有取得整件机号的唯一读数，可按机号栏和机型补录。")
        for part,label in PART_LABEL.items():
            if part not in found:
                if layout=="三片珠地坑数工艺单":
                    missing.append(label+"开针标题没有识得，无法将该列工艺归给此部位。")
                continue
            for suffix in ("cast_on","body_turns","stages"):
                f=out.by_key[part+"_"+suffix]
                if not f["value"]:
                    missing.append(f["label"]+"未取得可定位的唯一读数。")
            if layout=="按部位锚点识读的多片工艺单":
                group_names=("increase_rows","cap_rows") if part=="sleeve" else ("arm_rows","shoulder_rows","neck_rows")
                needed=[out.by_key[part+"_"+suffix]["label"] for suffix in group_names
                        if not out.by_key[part+"_"+suffix]["value"]]
                if needed:
                    missing.append("、".join(needed)+"未完整转成逐行动作，请对照纸面原文补录。")
        if kind=="unknown":
            missing.append("请从图上指定部位标题、开针和阶段数据，或上传工艺单。")
        texts=[flat(v["text"]) for v in source.rows]
        if layout=="三片珠地坑数工艺单":
            blockers=["1×1珠地，收针按坑计，单扒收和停针需分别映射；后片没有独立开领栏。"]
        elif layout=="前后片横织及独立贴条":
            blockers=["前后片横织分左右，须另处理脚边或夹边集中加针落针；纸面没有独立袖身。"]
        elif any("缩针" in t or "分前后夹收" in t for t in texts):
            blockers=["纸面标明缩针／分前后夹收，需要对应的缩针与分片工艺。"]
        elif any("嵌花" in t or "提花" in t for t in texts) and kind=="three_piece":
            blockers=["纸面要求嵌花／提花，须补实际图案、色纱与纱嘴编织规则。罗纹可独立核对。"]
        elif kind=="not_sheet":
            blockers=["当前图缺少可定位的织造工艺，不能由这张设计／示意图直接生成衣片。"]
        elif kind=="partial" and scope.startswith("纸面另列："):
            blockers=["原纸列的是独立部件，尚无整前片、后片和袖片的完整输入。"]
        elif any("左右2片" in t or "前片2[" in t for t in texts):
            blockers=["原图含左右分片或多组附片，需分别映射各部件，不能将多个前片合并为对称圆领。"]
        out.flags.extend(review_notes+missing)
    for part,label in PART_LABEL.items():
        rows=[r for _,r in found.get(part,[]) if "面1支包" in flat(r["text"])]
        out.add(part+"_cast_wrap",label+"包针排列","面1支包" if rows else None,rows,
                "只取本部位开针原文；未标时保留原生模板默认。")
    from shape_extra import refine_layout
    from shape_measures import add_measurements
    if kind in ("partial","three_piece"):
        add_measurements(source,out)
    result={"layout":layout,"applicable":kind in ("three_piece","partial"),"document_kind":kind,
            "scope":scope,"missing_reasons":missing,"generation_blockers":blockers,"review_notes":review_notes,
            "width":p.w,"height":p.h,"fields":out.fields,"pieces":out.pieces,
            "flags":out.flags,"coordinates":"摆正原图，左上为零，box=[左,上,右,下]"}
    result=refine_layout(result,source)
    fields=result["fields"]
    def cast_source(field):
        return (field.get("value"), tuple(tuple(item.get("box") or []) for item in field["evidence"]))
    named_casts={cast_source(f) for f in fields if f["key"].endswith("_cast_on") and f.get("evidence")}
    result["fields"]=[f for f in fields if not (
        f["key"].startswith("extra_cast_") and f.get("evidence") and cast_source(f) in named_casts)]
    return result
