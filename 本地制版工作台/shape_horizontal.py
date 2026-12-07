"""分左右横织纸单：每片两条边各自读，独立贴条按标题分区。"""
import re
from decimal import Decimal
from statistics import median

from shape_variants import NAMES, PLAIN, flat, one, proof, stage_fill, targeted_stages, write, xy

ACTION = re.compile(r"^(\d+(?:\.\d+)?)([-+])(\d+)([-+])(\d+)(?![\d.])")
START = re.compile(r"^\d+(?:\.\d+)?[-+]\d+")
EDGEEVENT = re.compile(r"((?:夹边|脚边)(?:间纱落|加)(\d+)(?:支|针)(?:即收)?)")
BANDS = {"领贴":"collar", "衫脚贴":"hem_band", "袖脚贴":"cuff_band"}


def _set(out, key, title, value, rows, note="", status="候选"):
    if value is not None:
        return write(out, key, title, value, rows, note, status)
    f = out.by_key.get(key)
    if f:
        f.update(value=None, evidence=proof(rows), note=note, status="待核" if rows else "缺失")
        return f
    return out.add(key, title, None, rows, note, "待核" if rows else "缺失")


def _strip_parts(p, out, extras):
    present = [(label, cast, r) for label, cast, r in extras if label in BANDS]
    for label, cast, anchor in present:
        key = BANDS[label]
        _set(out,key+"_cast_on",label+"起针",cast,[anchor])
        one(out,key+"_quantity",label+"数量",[anchor],r"\((\d+)条\)")
        one(out,key+"_cast_wrap",label+"包针",[anchor],r"(面\d+支包)")
        ax, ay = xy(anchor, p)
        titles = [r for r in p.rows if re.fullmatch(label+r"\d+(?:针|G)", flat(r["text"]), re.I)
                  and abs(xy(r,p)[0]-ax)<.095 and xy(r,p)[1]<ay]
        if len(titles)!=1:
            out.flags.append(label+"未定位到唯一的贴条标题；仅保留起针原文。")
            continue
        title = titles[0]
        tx, ty = xy(title, p)
        centers = sorted(xy(r,p)[0] for _,_,r in present)
        stop = min((v for v in centers if v>ax+.05), default=1.)
        start = max(0., min(tx,ax)-.018)
        rows = [r for r in p.rows if start<=xy(r,p)[0]<stop-.008 and ty-.006<=xy(r,p)[1]<=ay+.006]
        rows.sort(key=lambda r:xy(r,p)[1],reverse=True)
        one(out,key+"_gauge",label+"针号",[title],r"(\d+)(?:针|G)")
        one(out,key+"_start",label+"起底及圆筒",rows,r"((?:结|纱|单边)?上梳[,、]?圆筒(?:半|\d+(?:\.\d+)?)转)")
        one(out,key+"_finish",label+"结束/间纱",rows,r"((?:放眼半转[,、]?毛\d+(?:\.\d+)?转[,、]?间纱完|间纱\d+转打花\d+转))")
        rib_rows = []
        for r in rows:
            t = flat(r["text"])
            m = re.fullmatch(r"([1-9][xX*][0-9])(\d+(?:\.\d+)?)转",t)
            n = PLAIN.fullmatch(t)
            if m or n:
                rib_rows.append((m[2] if m else n[1], m[1].replace("x","×").replace("*","×") if m else None, r))
        if not rib_rows and getattr(p,"image_path",None):
            from shape_read import crop_evidence
            suspect=[r for r in rows if re.fullmatch(r"\d+[^\d转]{1,3}\d+转",flat(r["text"]))]
            for suspect_row in suspect:
                xx, yy, xr, yb = suspect_row["box"]
                height=(yb-yy)/p.h
                left=xx/p.w
                for width in (.085,.117):
                    b=(max(0,left-.004),max(0,yy/p.h-height*.15),min(stop-.01,left+width),min(1,yb/p.h+height*.15))
                    if b[0]>=b[2]:continue
                    reread=crop_evidence(p.image_path,b,p.w,p.h)
                    joined="".join(flat(t["text"]) for t in sorted(reread,key=lambda v:v["box"][0]))
                    m=re.fullmatch(r"([1-9][xX*][0-9])(\d+(?:\.\d+)?)转",joined)
                    if m:
                        rib_rows.append((m[2],m[1].lower().replace("x","×").replace("*","×"),
                                         {"text":joined,"origin":"贴条局部OCR",
                                          "box":[min(t["box"][0] for t in reread),min(t["box"][1] for t in reread),
                                                 max(t["box"][2] for t in reread),max(t["box"][3] for t in reread)],
                                          "confidence":None}))
                        break
        if len(rib_rows)==1:
            turns, structure, r = rib_rows[0]
            _set(out,key+"_turns",label+"图内平织／组织转数",turns,[r])
            _set(out,key+"_structure",label+"图内组织",structure,[r],
                 "" if structure else "此贴图内只读到转数，组织须另核。")
        else:
            _set(out,key+"_turns",label+"图内平织／组织转数",None,[title,anchor],"未获得本贴唯一转数。")
            _set(out,key+"_structure",label+"图内组织",None,[title,anchor],"未获得本贴明确的组织。")
        # 从本贴的起针向上显示全部工序；不在相邻贴之间传递组织。
        process = [r for r in rows if r is not title and r is not anchor and
                   re.search(r"上梳|圆筒.+转|放眼|间纱|打花|顶密针|结平|^\d+(?:[xX*]\d+)?转$",flat(r["text"]))]
        _set(out,key+"_process",label+"全部工序原文","；".join(r["text"] for r in process) or None,
             process,"自起口向上。印字重叠的行请按原图核对。")
        if key=="collar":
            spacing=[r for r in rows if re.search(r"\d+[vV]\d+",flat(r["text"]))]
            if len(spacing)==1:
                raw=flat(spacing[0]["text"])
                m=re.fullmatch(r"(\d+(?:[vV]\d+)+)[,、]?间纱完",raw)
                _set(out,"collar_spacing","领贴间纱分段",m[1] if m else None,spacing,
                     "本行印字有重叠，分段数列需对照放大原图。" if not m else "")


def _decode(r):
    t=flat(r["text"]).replace("−","-").replace("–","-")
    t=EDGEEVENT.sub("",t)
    m=ACTION.match(t)
    if m and m[2]==m[4]:
        interval=float(m[1]); interval=int(interval) if interval.is_integer() else interval
        step=int(m[3])*(1 if m[2]=="+" else -1)
        note=next((a for a in ("无边分两行收","套针","停针","放针","无边") if a in t),"")
        return dict(kind="加针" if step>0 else "减针", interval=interval, delta=step, repeats=int(m[5]), annotation=note,
                    display=f"{m[1]}{m[2]}{m[3]}{m[4]}{m[5]}"+("（"+note+"）" if note else ""))
    plain=re.fullmatch(r"(?:领边[:：]?)?(\d+(?:\.\d+)?)转",t)
    if plain:
        return dict(kind="平织",turns=float(plain[1]),display=plain[1]+"转")
    return None


def _reread(p, x, y, pitch, next_x):
    path=getattr(p,"image_path",None)
    if not path: return []
    from shape_read import crop_evidence
    for dx,extent,h in ((-.007,.071,.48),(-.009,.080,.54)):
        bounds=(max(0,x+dx),max(0,y-pitch*h),min(1,x+extent,next_x-.006),min(1,y+pitch*h))
        if bounds[0]>=bounds[2]:return []
        recovered=[r for r in crop_evidence(path,bounds,p.w,p.h) if _decode(r)]
        if len(recovered)==1:return recovered
    return []


def _sequence(p, rows, x, next_x):
    # 锚点列内部各行等距排布，检测漏行或“1+10+”一类缺尾读数。
    rows=sorted(rows,key=lambda r:xy(r,p)[1])
    if len(rows)<2:return rows,[]
    heights=[xy(r,p)[1] for r in rows]
    gaps=[b-a for a,b in zip(heights,heights[1:]) if b>a+.002]
    if not gaps:return rows,[]
    pitch=median(gaps)
    missing=[]; recovered=[]
    for i,r in enumerate(rows):
        here=heights[i]
        if _decode(r):
            recovered.append(r)
        else:
            fresh=_reread(p,x,here,pitch,next_x)
            if len(fresh)==1:recovered.append(fresh[0])
            else:missing.append(r)
        if i+1<len(heights):
            gap=heights[i+1]-here
            if 1.55*pitch<=gap<=3.35*pitch:
                for j in range(1,round(gap/pitch)):
                    y=here+j*gap/round(gap/pitch)
                    fresh=_reread(p,x,y,pitch,next_x)
                    if len(fresh)==1:recovered.append(fresh[0])
                    else:
                        # 位置来自相邻基线，用于复核。数字与动作均不补造。
                        missing.append({"text":"行间留白，未读到工艺","box":[round(x*p.w),round((y-pitch/2)*p.h),
                                 round(min(next_x,x+.085)*p.w),round((y+pitch/2)*p.h)],
                                 "origin":"相邻工艺行定位","confidence":None})
    return recovered,missing


def horizontal(p,out,found,extras):
    _strip_parts(p,out,extras)
    out.pieces["other"]={"parts":[{"name":label,"cast_on":n,"evidence":proof([r]),
                        "fields":{k:f["value"] for k,f in out.by_key.items() if k.startswith(BANDS[label]+"_")}}
                        for label,n,r in extras if label in BANDS]}
    for part in ("front","back"):
        anchors=found.get(part,[])
        if len(anchors)==1:
            n,r=anchors[0]
            _set(out,part+"_cast_on",NAMES[part]+"横织起针",n,[r])
        for key in ("rib_structure","rib_turns","rib_original","actions_original"):
            f=out.by_key.get(part+"_"+key)
            if f:f.update(value=None,evidence=[],status="不适用",note="横织片的边注及两侧动作独立记录，贴条另列。")
    anchors=sorted([(xy(v[0][1],p)[0],k,v[0][1]) for k,v in found.items() if k in ("back","front") and len(v)==1])
    neck_tags=sorted([r for r in p.rows if re.fullmatch(r"领边[:：]?\d+(?:\.\d+)?转",flat(r["text"]))],key=lambda r:xy(r,p)[0])
    adds=sorted([r for r in p.rows if re.search(r"(?:夹边|脚边)加\d+(?:支|针)",flat(r["text"]))],key=lambda r:xy(r,p)[0])
    if not len(anchors)==len(neck_tags)==len(adds):
        out.flags.append("横织衣片与领边／集中加针列未一一定位，不能合并相邻两片的动作。")
        return
    centers=[]
    for (_,part,anchor),neck,outer in zip(anchors,neck_tags,adds):
        nx,ny=xy(neck,p);ox,oy=xy(outer,p)
        # 领边文字含前缀，下一段连续的针数公式给出真正的数码列。
        candidates=[xy(r,p)[0] for r in p.rows if START.match(flat(r["text"])) and
                    nx-.012<=xy(r,p)[0]<=nx+.07 and ny-.22<xy(r,p)[1]<ny and abs(xy(r,p)[0]-ox)>.025]
        centers.append((median(candidates) if candidates else nx,ox))
    limits=[(max(centers[i])+min(centers[i+1]))/2 for i in range(len(centers)-1)]
    for i,(_,part,anchor) in enumerate(anchors):
        lab=NAMES[part]; nx,ox=centers[i]; upper=limits[i] if i<len(limits) else 1
        low=limits[i-1] if i else 0
        ay=xy(anchor,p)[1]
        region=[r for r in p.rows if low<=xy(r,p)[0]<upper]
        totals=[r for r in region if re.search(r"衫身共\d+转",flat(r["text"]))]
        if len(totals)!=1:continue
        region=[r for r in region if xy(totals[0],p)[1]-.03<=xy(r,p)[1]<=ay+.025]
        _set(out,part+"_body_turns",lab+"身总转数",re.search(r"衫身共(\d+)转",flat(totals[0]["text"]))[1],totals)
        stages=targeted_stages(p,part,anchor,[])
        stage_fill(out,part,stages)
        if stages and sum(v["turns"] for v in stages)!=int(out.by_key[part+"_body_turns"]["value"]):
            out.issue(part+"_stages",lab+"阶段转数合计与身总转数不同，请核对。")
        top=[r for r in region if re.fullmatch(r"\d+支\(\d+支\)",flat(r["text"]))]
        for tag,lab2,index in (("top_width","图顶针数",1),("top_parenthesized","图顶括号针数",2)):
            one(out,part+"_"+tag,lab+lab2,top,r"^(\d+)支\((\d+)支\)$",lambda m,i=index:m[i],
                "按图顶原标注；括注保留独立读数。")
        one(out,part+"_direction",lab+"织造方向",region,r"(分左右(?:织)?)")
        for tag,title,rx in (("band_add","集中加针",r"((?:夹边|脚边)加\d+支)"),("band_drop","间纱落针",r"((?:夹边|脚边)间纱落\d+支即收)")):
            one(out,part+"_"+tag,lab+title,region,rx)
        local_org=[r for r in region if re.search(r"(?:衫身|大身)[:：](单边|单面|双面|珠地)",flat(r["text"]))]
        header=[r for r in p.rows if re.fullmatch(r"组织[:：](单边|单面|双面|珠地)",flat(r["text"]))]
        header_scope=[r for r in p.rows if re.search(r"前后(?:幅|片).*针号",flat(r["text"]))]
        if local_org:one(out,part+"_body_structure",lab+"大身组织",local_org,r"(?:衫身|大身)[:：](单边|单面|双面|珠地)")
        elif len(header)==1 and header_scope:
            _set(out,part+"_body_structure",lab+"大身组织",re.search(r"组织[:：](.+)",flat(header[0]["text"]))[1],header_scope+header,
                 "前后幅共同组织栏。")
        foot=[r for r in region if re.search(r"脚[:：].*?斜梳|纱上梳",flat(r["text"]))]
        foot.sort(key=lambda r:xy(r,p)[1])
        foot_text=[]
        for r in foot:
            text=flat(r["text"])
            desc=re.search(r"(?:衫脚|脚)[:：](\d+)[xX*](\d+).*?(斜梳过面完)",text)
            if desc:foot_text.append(f"脚：{desc[1]}×{desc[2]}，{desc[3]}")
            elif "纱上梳" in text:foot_text.append("纱上梳")
        _set(out,part+"_foot_setup",lab+"横织脚边及上梳原注","；".join(foot_text) or None,foot,
             "横织边注，没有单独罗纹高度。")
        sides={}
        for side,x,title in (("neck",nx,"领边"),("outer",ox,"脚边／夹边")):
            def in_lane(r):
                xx,yy=xy(r,p)
                return abs(xx-x)<.024 and (_decode(r) or START.match(flat(r["text"])))
            lane=[r for r in region if in_lane(r) and xy(r,p)[1]>xy(totals[0],p)[1]+.035]
            original_tag=neck_tags[i] if side=="neck" else None
            if original_tag and original_tag not in lane:lane.append(original_tag)
            bound=ox if ox>x else upper
            full,gaps=_sequence(p,lane,x,bound) if side=="neck" else (lane,[])
            operations=[]
            for row in full:
                step=_decode(row)
                if step:operations.append({**step,"evidence":proof([row])})
                else:gaps.append(row)
            if side=="outer":
                for row in region:
                    for m in EDGEEVENT.finditer(flat(row["text"])):
                        operations.append({"kind":"集中加针" if "加" in m[1] else "间纱落针",
                             "delta":int(m[2])*(1 if "加" in m[1] else -1),"repeats":1,
                             "display":m[1],"evidence":proof([row])})
            for row in gaps:
                operations.append({"kind":"待核","display":"〔待核〕"+row["text"],"evidence":proof([row])})
            operations.sort(key=lambda op:sum(op["evidence"][0]["box"][1::2]),reverse=True)
            name=part+"_"+side+"_edge_sequence"
            _set(out,name,lab+title+"工艺（从下往上）","；".join(s["display"] for s in operations) or None,
                 [r for s in operations for r in s["evidence"]],"本列独立按编织顺序读；“+ / −”分别表示本侧放／收针。",
                 "待核" if gaps else "候选")
            if gaps:out.issue(name,lab+title+"有未识清的行，已保留位置，请按图核对。")
            sides[side]=operations
        out.pieces[part]["sides"]=sides
        brackets=[r for r in region if re.search(r"无边|套针|放针|停针",flat(r["text"]))]
        brackets.sort(key=lambda r:xy(r,p)[1],reverse=True)
        _set(out,part+"_needle_notes",lab+"无边、放针及停套针括注","；".join(r["text"] for r in brackets) or None,
             brackets,"保留纸上括注位置。跨多行括号的适用范围须结合图中括线核对。")
        top_val=out.by_key.get(part+"_top_width",{}).get("value")
        ops=[s for lane in sides.values() for s in lane]
        if top_val and ops and not any(s["kind"]=="待核" for s in ops):
            start=found[part][0][0]
            result=start+sum(s.get("delta",0)*s.get("repeats",0) for s in ops)
            out.pieces[part]["width_check"]={"cast_on":start,"calculated":result,"observed":int(top_val),"agrees":result==int(top_val)}
            if result!=int(top_val):
                out.issue(part+"_outer_edge_sequence",f"{lab}起针加两侧全部变动为{result}针，图顶为{top_val}针；请核对动作漏行或单位。")


def _edited_sequence(value, label):
    chunks=[flat(s).replace("−","-").replace("–","-") for s in re.split(r"[;；\n]+",str(value or "")) if s.strip()]
    if not chunks:raise ValueError(label+"动作缺失")
    change,turns,after_flat=0,Decimal(0),False
    for text in chunks:
        concentrated=EDGEEVENT.fullmatch(text)
        if concentrated:
            n=int(concentrated[2])
            if n<=0:raise ValueError(label+"集中加减针数应大于零")
            change+=n if "加" in text else -n
            continue
        step=_decode({"text":text})
        if not step:raise ValueError(label+"有未识明的动作「"+text+"」")
        if step["kind"]=="平织":
            d=Decimal(str(step["turns"]))
            if d<=0:raise ValueError(label+"平织转数应大于零")
            turns+=d
            after_flat=True
            continue
        m=ACTION.match(text)
        suffix=text[m.end():] if m else text
        suffix_ok=not suffix or re.fullmatch(r"\((?:无边分两行收|套针|停针|放针|无边)\)|无边分两行收|套针|停针|放针|无边",suffix)
        if not suffix_ok or not step["delta"] or step["repeats"]<=0 or step["interval"]<=0:
            raise ValueError(label+"有未核明的动作或括注「"+text+"」")
        change+=step["delta"]*step["repeats"]
        # 横织栏“平织N转；a±b±c”的第一次动作在前段末转发生。集中加/落针本身不另计转。
        turns+=Decimal(str(step["interval"]))*(step["repeats"]-int(after_flat))
        after_flat=False
    return change,turns


def review_counts(values):
    """按前后片分别核对当前表格的两个边、图顶针数、阶段合计和身总转数。"""
    report=[]
    for part in ("front","back"):
        lab=NAMES[part]
        issues=[]; fragments=[]; lanes=[]
        def value(key):
            return flat(str(values.get(part+"_"+key) or ""))
        for side,name in (("neck","领边"),("outer","脚边／夹边")):
            try:lanes.append(_edited_sequence(values.get(part+"_"+side+"_edge_sequence"),name))
            except ValueError as exc:issues.append(str(exc))
        cast,top=value("cast_on"),value("top_width")
        if not (re.fullmatch(r"[1-9][0-9]*",cast) and re.fullmatch(r"[1-9][0-9]*",top)):
            issues.append("开针或图顶针数缺失／无效")
        elif len(lanes)==2:
            calculated=int(cast)+sum(n for n,_ in lanes)
            fragments.append(f"起{cast}针→按两边动作算得{calculated}针（图顶{top}针）")
            if calculated!=int(top):issues.append("图顶针数不合")
        stages=[flat(s) for s in re.split(r"[;；\n]+",str(values.get(part+"_stages") or "")) if s.strip()]
        pairs=[re.fullmatch(r"([1-9][0-9]*(?:\.[0-9]+)?)/([1-9][0-9]*)",s) for s in stages]
        declared=value("body_turns")
        if not stages or not all(pairs):issues.append("阶段栏缺失或不是“转/针”")
        elif not re.fullmatch(r"[1-9][0-9]*(?:\.[0-9]+)?",declared):issues.append("身总转数缺失／无效")
        else:
            nums=[m[1] for m in pairs]
            total=sum(Decimal(n) for n in nums)
            fragments.append(f"阶段{'＋'.join(nums)}＝{total}转（原单{declared}转）")
            if total!=Decimal(declared):issues.append("阶段转数合计与身总转数不合")
            if len(lanes)==2:
                for label,(_,t) in zip(("领边","脚边／夹边"),lanes):
                    if t!=total:
                        shown=format(t.normalize(),"f")
                        issues.append(f"{label}按动作时序合计{shown}转，与阶段合计不合")
        reason="待核："+"；".join(issues) if issues else "两边时序、针数和阶段转数相符"
        report.append("　".join([lab,*fragments,reason]))
    return report
