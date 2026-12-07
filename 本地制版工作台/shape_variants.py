"""从部位标题、开针行、相邻的罗纹行和独立的阶段栏读取不同格式的工艺单。"""
import re
from statistics import mean
from unicodedata import normalize


def flat(t):
    return re.sub(r"\s+","",normalize("NFKC",t)).replace("×","x")


def xy(r,p):
    a,b,c,d=r["box"]
    return a/p.w,(b+d)/(2*p.h)


def proof(rows):
    return [{k:r.get(k) for k in ("text","box","confidence","origin")} for r in rows]


def write(out,key,label,val,rows,note="",status="候选"):
    field=out.by_key.get(key)
    if val in (None,""):return field
    ev=[];seen=set()
    for r in proof(rows):
        sig=(r["text"],tuple(r["box"]))
        if sig not in seen:ev.append(r);seen.add(sig)
    if field:
        field.update(value=str(val),evidence=ev,note=note,status=status)
        return field
    return out.add(key,label,val,ev,note,status)


def one(out,key,label,rows,pattern,format_value=None,note=""):
    hits=[]
    for r in rows:
        m=re.search(pattern,flat(r["text"]),re.I)
        if m:
            val=format_value(m) if format_value else m[1]
            hits.append((val,r))
    variants={v for v,r in hits}
    if len(variants)==1:return write(out,key,label,hits[0][0],[r for v,r in hits],note)
    if len(variants)>1:
        out.flags.append(label+"存在多组读数："+"、".join(map(str,sorted(variants)))+"。")
    return None


def raw_field(out,key,label,rows,note="纸面从下向上，保留原文、单位和括注。"):
    if rows:write(out,key,label,"；".join(r["text"] for r in rows),rows,note)


NAMES={"back":"后片","front":"前片","sleeve":"袖片"}
OPEN=re.compile(r"^(?P<n>前(?:幅|片)?|后(?:幅|片)?|袖(?:片)?)(?:\[(?:左右)?\d+片\])?[:：]?开(?P<v>\d+)(?:支|针)")
EXTRA=re.compile(r"(领贴|袖脚贴|衫脚贴|裤腰|裤子|袖罗纹|领子|帽边|门巾|前片-?\d+|后片-?\d+)(?:[:：]?|\[.*?\])开(\d+)(?:支|针|$)")
ACT=re.compile(r"^[^\d+\-]{0,2}(\d+(?:\.\d+)?)([+-])(\d+)(坑)?(?:[+-]|\*)(\d+)(?!\d)")
PLAIN=re.compile(r"^(\d+(?:\.\d+)?)转$")
LABELS={"arm_rows":"夹位收针","neck_rows":"领部收针","shoulder_rows":"肩部停针／收针",
        "increase_rows":"袖身加针","cap_rows":"袖山收针"}


def opening(p):
    found={};extras=[]
    for r in p.rows:
        t=flat(r["text"]);m=OPEN.search(t)
        if m:
            part={"前":"front","后":"back","袖":"sleeve"}[m["n"][0]]
            found.setdefault(part,[]).append((int(m["v"]),r))
        elif (m:=EXTRA.search(t)):
            extras.append((m[1],int(m[2]),r))
    # 有些袖图将“开102支”与“袖：分左右织”分开，借两个相邻原文框定位。
    if "sleeve" not in found:
        for r in p.rows:
            if not re.search(r"^袖[:：]分左右织",flat(r["text"])):continue
            x,y=xy(r,p)
            candidates=[v for v in p.rows if re.match(r"^开\d+(?:针|支)",flat(v["text"]))
                        and abs(xy(v,p)[0]-x)<.04 and 0<y-xy(v,p)[1]<.055]
            if len(candidates)==1:
                v=candidates[0];n=int(re.match(r"^开(\d+)",flat(v["text"]))[1])
                found["sleeve"]=[(n,v)]
    return found,extras


def rows_near(p,x,ymin,ymax,dx0=-.035,dx1=.09):
    return [r for r in p.rows if dx0 <= xy(r,p)[0]-x <= dx1 and ymin<=xy(r,p)[1]<=ymax]


def merge_stages(rows):
    bands=[]
    for y,x,nums,r in sorted(rows,key=lambda a:a[0]):
        if not bands or abs(y-mean(v[0] for v in bands[-1]))>.008:bands.append([])
        bands[-1].append((y,x,nums,r))
    records=[]
    for band in reversed(bands):
        band.sort(key=lambda a:a[1])
        nums=[j for y,x,ns,r in band for j in ns]
        if len(nums)==2:
            records.append({"turns":nums[0],"needles":nums[1],"evidence":proof([r for y,x,ns,r in band])})
    return records


def targeted_stages(p,part,anchor,rowcols):
    x,y=xy(anchor,p)
    # 寻找重复的数字对列。限制在该部位左侧或右侧，不跨越相邻部位的正文列。
    best=None
    for dx in (-.16,-.14,-.12,-.10,-.08,-.06,-.04,.00,.02):
        nums=[]
        for row in p.rows:
            xx,yy=xy(row,p)
            if not x+dx<=xx<=x+dx+.064 or not .29<yy<min(y-.10,.73):continue
            if any(abs(xx-c)<.018 for c in rowcols):continue
            m=re.fullmatch(r"\s*(\d+)(?:\s+(\d+))?\s*",normalize("NFKC",row["text"]))
            if m:nums.append((yy,xx,[int(v) for v in m.groups() if v is not None],row))
        st=merge_stages(nums)
        if len(st)<2:continue
        first=int(re.search(r"开(\d+)",flat(anchor["text"]))[1])
        # 开针相合只作为栏目归属的证据；袖的首项会写加针后的针数。
        score=(3 if st[0]["needles"]==first else 0)+min(len(st),6)-abs(dx+.04)
        if best is None or score>best[0]:best=(score,st)
    return best[1] if best else []


def stage_fill(out,part,records):
    if not records:return
    out.pieces[part]["stages"]=records
    write(out,part+"_stages",NAMES[part]+"阶段（转/针）",
          ";".join(f"{a['turns']}/{a['needles']}" for a in records),
          [v for a in records for v in a["evidence"]],"阶段栏从下向上，肩领可能重叠。")


def header(p,out):
    rows=p.rows
    one(out,"gauge_text","前后幅袖针号原文",rows,r"(?:前后幅袖?|前后片袖?)[(（]针号[:：]([^针)]+)针")
    one(out,"size","尺码",rows,r"^尺码[:：]?([A-Z0-9]+)$")
    one(out,"style","款式编号",rows,r"(?:款式编号|生产编号)[:：]([A-Z0-9][A-Z0-9_-]{2,})")
    one(out,"collar_gauge","领贴针号",rows,r"^领贴(\d+)针")
    one(out,"collar_spacing","领贴间纱的V标记",rows,r"^(\d+(?:v\d+)+)[,，]")
    density=sorted([r for r in rows if re.search(r"^平方[:：]",flat(r["text"]))],key=lambda r:xy(r,p)[1])
    for k,l,r in zip(("body_density_text","rib_density_text"),("身片平方原文","下摆平方原文"),density):
        one(out,k,l,[r],r"平方[:：](.+)")
    materials=[r for r in rows if re.search(r"\d+支.*(?:羊绒|羊毛|棉|纱)",flat(r["text"]))]
    raw_field(out,"material_text","原纸毛料说明",materials)
    # SK 表型一般将尺码 M/L 单列在“尺码”右侧。
    if not out.by_key["size"]["value"]:
        for r in rows:
            if flat(r["text"]).strip(":")!="尺码":continue
            x,y=xy(r,p)
            vals=[v for v in rows if 0<xy(v,p)[0]-x<.145 and abs(xy(v,p)[1]-y)<.013 and
                  re.fullmatch(r"(?:[SMLX]{1,4}|\d{2,3})",flat(v["text"]))]
            if len(vals)==1:write(out,"size","尺码",flat(vals[0]["text"]),[r,vals[0]])
    if out.by_key["gauge_text"]["value"] is None:
        needle=[r for r in rows if re.search(r"(后片前片|裤[子身]|后前幅|后片|前片)",flat(r['text']))]
        one(out,"gauge_text","机号原文",needle,r"\((\d+(?:\.\d+)?)G\)")
    extras=[r for r in rows if re.search(r"领贴.*开\d+|领子.*开\d+",flat(r['text']))]
    one(out,"collar_cast_on","领贴／领子起针",extras,r"开(\d+)(?:支|针)")


def base_parts(p,out,found,extra):
    for part,values in found.items():
        lab=NAMES[part];vals={v for v,r in values}
        if len(vals)!=1:
            out.flags.append(lab+"有多个起针，请核对分片。");continue
        n,r=values[0];x,y=xy(r,p)
        write(out,part+"_cast_on",lab+"起针",n,[r]);t=flat(r["text"])
        near=rows_near(p,x,max(.0,y-.085),y+.018,-.045,.065)
        rib=[v for v in near if re.search(r"(?:衫脚|袖咀|罗纹|脚[:：])",v["text"])]
        def ribtype(m):return re.sub(r"[xX*]","×",m[1])+("珠地" if m[2] else "")
        one(out,part+"_rib_structure",lab+"罗纹／珠地组织",rib,r"([1-9][xX*][012345])(?:\s*)(珠地)?",ribtype)
        # 先消耗组织中的两个数字，避免把“2x1 23转”合并成123转。
        one(out,part+"_rib_turns",lab+"下摆／袖口转数",
            [v for v in rib if not re.search(r"起底空转|过面完",v["text"])],
            r"(?:衫脚|袖咀|罗纹|脚)[:：]?[1-9][xX*][0-5](?:珠地)?(?:\d+条毛)?(?:斜\d+支)?(\d+(?:\.\d+)?)转")
        if not out.by_key[part+"_rib_turns"]["value"] and len(rib)==1:
            rr=rib[0];rx,ry=xy(rr,p);height=(rr["box"][3]-rr["box"][1])/p.h
            adjacent=[v for v in near if abs(xy(v,p)[0]-rx)<.025 and
                      height*.30<ry-xy(v,p)[1]<height*1.8 and PLAIN.fullmatch(flat(v["text"]))]
            if len(adjacent)==1:
                v=adjacent[0];write(out,part+"_rib_turns",lab+"下摆／袖口转数",PLAIN.fullmatch(flat(v["text"]))[1],
                                    [v,rr],"紧邻本部位罗纹组织行的独立转数。")
        one(out,part+"_cast_tube_turns",lab+"起底圆筒／空转转数",[r],r"(?:圆筒|空转)(\d+(?:\.\d+)?)(?:转|$)")
        one(out,part+"_start_instruction",lab+"起底说明",[r],r"(面\d+支包.*|空转\d+(?:\.\d+)?转.*)")
        longrows=rows_near(p,x,.20,y-.015,-.066,.110)
        pattern=r"袖身共(\d+)转" if part=="sleeve" else r"衫身共(\d+)转"
        one(out,part+"_body_turns",lab+"身总转数",longrows,pattern)
        orgrows=rows_near(p,x,max(.15,y-.14),y+.008,-.065,.11)
        one(out,part+"_body_structure",lab+"大身组织",orgrows,r"(?:袖身|衫身|大身)[:：]?([0-9xX*]+珠地|单边搬花|单边|单面|双面|珠地)",
            lambda m:m[1].replace('x','×').replace('X','×').replace('*','×'))
        actions=[v for v in longrows if ACT.match(flat(v["text"]))]
        actions.sort(key=lambda v:xy(v,p)[1],reverse=True)
        raw_field(out,part+"_actions_original",lab+"收放工艺原文",actions)
        if actions:
            out.pieces[part]["raw_actions"]=proof(actions)
        raw_field(out,part+"_rib_original",lab+"下摆/袖口纸面原文",rib)
    for i,(label,n,r) in enumerate(extra):
        # 每个额外部位均独立保留，不拿领、贴、帽、裤身顶替袖片。
        write(out,f"extra_cast_{i}",label+"起针",n,[r],r["text"])
        x,y=xy(r,p)
        near=rows_near(p,x,y-.040,y,-.025,.034)
        prep=[v for v in near if re.search(r"罗纹|[0123][xX*][0123]|^\d+转$",flat(v["text"]))]
        raw_field(out,f"extra_rib_{i}",label+"邻近组织/转数",prep)
    if extra:
        out.pieces["other"]={"parts":[{"name":label,"cast_on":n,"evidence":proof([r])} for label,n,r in extra]}


def pearl_form(p,out,found):
    """珠地坑数纸。依据开针锚点确定三主列，按套针/停肩/中停文字分隔。"""
    data={};unit_proofs=[]
    for part,values in found.items():
        n,r=values[0];x,y=xy(r,p);lab=NAMES[part]
        col=rows_near(p,x,.34,y,-.031,.055)
        col.sort(key=lambda v:xy(v,p)[1],reverse=True)
        bound=next((v for v in col if re.search(r"两边各套针\d+坑",flat(v["text"]))),None)
        if not bound:continue
        firstbind=int(re.search(r"套针(\d+)坑",flat(bound["text"]))[1])
        bidx=col.index(bound);above=col[bidx+1:]
        arm=[];arm_first=None;endpoint=None
        for v in above:
            text=flat(v["text"]);m=ACT.match(text)
            if m and m[4] and m[2]=="-":arm.append((m,v));continue
            if PLAIN.fullmatch(text) and not arm:arm_first=v;continue
            if arm and (PLAIN.fullmatch(text) or "中停" in text):endpoint=v;break
        # 纸面原表与窄袖常规针数分开，纸上明确以坑计时不先假定针距。
        inc=[(m,v) for v in col if (m:=ACT.match(flat(v["text"]))) and m[2]=="+"]
        shoulder=[(m,v) for v in above if (m:=ACT.match(flat(v["text"]))) and m[4] and
                  (not arm or xy(v,p)[1]<min(xy(q,p)[1] for _,q in arm)-.018)]
        table=targeted_stages(p,part,r,[x+.02]);stage_fill(out,part,table)
        data[part]=(n,r,col,bound,firstbind,arm,arm_first,endpoint,inc,shoulder,table)
        if arm and len(table)>=2:
            initial=table[0]["needles"] if part=="sleeve" else n
            tip=table[-1]["needles"] if part=="sleeve" else table[1]["needles"]
            scale=(initial-tip)/(2*(firstbind+sum(int(m[3])*int(m[5]) for m,v in arm)))
            if scale.is_integer() and 1<=scale<=4:
                unit_proofs.append((int(scale),[r,bound,*[v for m,v in arm],*table[0]["evidence"],*table[1]["evidence"],*table[-1]["evidence"]]))
    scales={s for s,_ in unit_proofs}
    unit=next(iter(scales)) if len(scales)==1 and len(unit_proofs)>=2 else None
    if unit:
        write(out,"needle_per_pit","每坑折合针数（由纸上多片宽度验算）",unit,
              [r for _,rr in unit_proofs for r in rr],"按开针、平套、坑数与阶段净宽交叉算得。工艺师确认实际组织。","待核")
    else:out.flags.append("纸上按坑计收针，当前独立证据不足以换算为针。")
    for part,(n,r,col,bound,bind,arm,arm_first,end,inc,shoulder,stages) in data.items():
        lab=NAMES[part];x,y=xy(r,p)
        write(out,part+"_bind_pits",lab+"两侧各套的原始坑数",bind,[bound],"原纸单位为坑。")
        if unit:write(out,part+"_bind_off",lab+"每侧平套折合针数",bind*unit,[bound],"纸上按坑计，换算需复核。","待核")
        if arm_first:one(out,part+("_cap_first" if part=="sleeve" else "_arm_first"),lab+"首次收针前转数",[arm_first],r"^(\d+)转$")
        if end and part=="sleeve":one(out,"sleeve_cap_finish","袖顶平织转数",[end],r"^(\d+)转$")
        if part=="sleeve":
            plus=next((i for i,v in enumerate(col) if ACT.match(flat(v["text"])) and "+" in v["text"]),None)
            if plus is not None and plus>0:
                one(out,"sleeve_increase_first","首次加针前转数",col[:plus],r"^(\d+)转$")
            bi=col.index(bound)
            if bi:one(out,"sleeve_before_cap","袖山前平织转数",col[bi-1:bi],r"^(\d+)转$")
        near=rows_near(p,x,.32,.88,-.035,.16)
        border_rows=[v for v in near if re.search(r"\d+坑边",flat(v["text"]))]
        bvals={int(re.search(r"(\d+)坑边",flat(v["text"]))[1]) for v in border_rows}
        edge=next(iter(bvals))*unit if unit and len(bvals)==1 else None
        if len(bvals)==1:
            write(out,part+"_edge_pits",lab+"收边的原始坑数",next(iter(bvals)),border_rows,"原纸括出的坑边数。")
        groups={"increase_rows":inc,"cap_rows":arm} if part=="sleeve" else {"arm_rows":arm,"shoulder_rows":shoulder}
        if part=="front":
            neckcol=rows_near(p,x+.087,.44,.561,-.014,.048)
            neck=sorted([(m,v) for v in neckcol if (m:=ACT.match(flat(v["text"]))) and m[4]],key=lambda z:xy(z[1],p)[1],reverse=True)
            groups["neck_rows"]=neck
            one(out,"front_neck_first","初次收领前转数",neckcol,r"领[:：](\d+)转")
            one(out,"front_neck_finish","领顶平织转数",near,r"齐织(\d+)转")
            one(out,"front_center","中央停针数",col,r"中停(\d+)支分边收领")
            one(out,"front_neck_middle_offset","夹后至中停转数",col,r"(\d+)转中停")
            if stages and col:
                total=out.by_key["front_body_turns"]
                if total["value"]:
                    write(out,"front_neck_turns","领深阶段转数",stages[-1]["turns"],stages[-1]["evidence"])
                    write(out,"front_neck_split_at","大身开领累计转数",int(total["value"])-stages[-1]["turns"],
                          total["evidence"]+stages[-1]["evidence"],"大身总转减纸面领深。")
        if part!="sleeve":
            shoulder_sizes=[v for v in near if re.search(r"(\d+)坑\((\d+)支\)(\d+)坑",flat(v["text"]))]
            if len(shoulder_sizes)==1 and unit:
                q=shoulder_sizes[0];m=re.search(r"(\d+)坑\((\d+)支\)(\d+)坑",flat(q["text"]))
                for idx,side in [(1,"left"),(3,"right")]:
                    write(out,part+"_shoulder_"+side,lab+"肩部"+("左" if idx==1 else "右")+"侧总针数",int(m[idx])*unit,[q],
                          "由纸面肩坑数及本单宽度验算换算。","待核")
            if end and part=="back":one(out,"back_shoulder_first","肩工艺前直织转数",[end],r"^(\d+)转$")
            if part=="front" and shoulder:
                coord=xy(shoulder[0][1],p)[1]
                between=[v for v in col if coord<xy(v,p)[1]<(xy(end,p)[1] if end else coord)]
                one(out,"front_shoulder_first","停肩前平织转数",between,r"^(\d+)转$")
            if shoulder:
                q=shoulder[-1][1]; yy=xy(q,p)[1]
                top=[v for v in col if 0<yy-xy(v,p)[1]<.045]
                one(out,part+"_shoulder_finish",lab+"肩顶平织转数",top,r"^(\d+)转$")
        for g,vals in groups.items():
            if not vals:continue
            rows=[];usable=True
            for m,v in vals:
                pit=bool(m[4]);count=int(m[3]);ed=edge if g in ("arm_rows","cap_rows") else 0
                nd=count*unit if pit and unit else None if pit else count
                row={"group":g,"interval":int(m[1]),"amount_original":count,"unit":"坑" if pit else "针",
                     "repeats":int(m[5]),"edge":ed,"delta":None if nd is None else nd*(1 if m[2]=="+" else -1),
                     "status":"待核" if pit or g=="shoulder_rows" else "候选","evidence":proof([v])}
                rows.append(row);usable&=nd is not None and ed is not None
            out.pieces[part]["actions"].extend(rows)
            if usable:
                text=";".join(f"{a['interval']},{abs(a['delta'])},{a['repeats']},{a['edge']}" for a in rows)
                write(out,part+"_"+g,lab+LABELS[g],text,[v for m,v in vals]+(border_rows if g in ("arm_rows","cap_rows") else []),
                      "由下至上，间隔,每次每侧针数,次数,边宽。按坑计的段已另列原文；单扒收与停针有别。",
                      "待核" if any(a['status']=="待核" for a in rows) else "候选")
        if unit and len(stages)>=2:
            start=stages[0]["needles"] if part=="sleeve" else n
            target=stages[-1]["needles"] if part=="sleeve" else stages[1]["needles"]
            computed=start-2*unit*(bind+sum(int(m[3])*int(m[5]) for m,v in arm))
            if computed!=target:
                key=part+("_cap_rows" if part=="sleeve" else "_arm_rows")
                out.issue(key,f"{lab}按识得的平套及收针算得{computed}针，图上阶段为{target}针。请核对漏行或误读，暂不能生成该轮廓。")
    return bool(unit)


def populate(p,out):
    found,other=opening(p)
    rows=p.rows; texts=[flat(r["text"]) for r in rows]
    garment=len(found)
    structured=garment>0 or bool(other)
    if not structured:
        signs=sum(any(k in t for t in texts) for k in ("量度单位","编织规格表","工艺单","开单人","套针","衣片","下机高"))
        labels=sum(any(k in t for t in texts) for k in ("效果图","设计图","款式设计","正面","背面","配色","款式图"))
        if signs>=2:
            header(p,out)
            return "partial","工艺单局部","识得工艺/规格标识，未取得可归属的开针行。",["寻找原纸部位标题、起针、脚组织及阶段栏。"]
        if labels>=1:
            return "not_sheet","设计/示意图","可查看图像，本图缺少可定位的衣片工艺。",["未识得部位开针、织造行或阶段栏，不生成衣片。"]
        return "unknown","未判明图纸","未取得足够的工艺单证据。",["无可复核的部位开针依据。"]
    header(p,out)
    parts=", ".join(NAMES[k] for k in found)
    accessory="、".join(dict.fromkeys(n for n,v,r in other))
    if garment>=2 and any("分左右" in t for t in texts) and any(re.search(r"(夹边|脚边)加\d+支",t) for t in texts):
        from shape_horizontal import horizontal
        horizontal(p,out,found,other)
        sleeve_note = "另识得袖身标题，须按本部位工艺核实。" if "sleeve" in found else "未识得独立袖身开针，袖脚贴不能代作袖身。"
        if "sleeve" in found:
            base_parts(p,out,{"sleeve":found["sleeve"]},[])
        return "partial","前后片横织及独立贴条",parts+"；独立贴条："+accessory+"。",[
            "本单按分左右横织，夹边／脚边有集中加针与间纱落针。"+sleeve_note]
    base_parts(p,out,found,other)
    if garment>=2 and any("坑边" in t for t in texts) and any("坑" in t and "单扒收" in t for t in texts):
        pearl_form(p,out,found)
        return ("three_piece" if garment==3 else "partial"),"三片珠地坑数工艺单",parts+("，另列"+accessory if accessory else "")+"。",[
            "珠地按坑计数；核对每坑实际针数、夹边、单扒收与停针各自针法。",
            "后片未印中央开领／左右收领段，不能套写常规圆领动作；珠地织法及1.5转起底不能按普通1×1罗纹代替。"]
    if garment==3:
        for part,v in found.items():
            r=v[0][1];x,y=xy(r,p)
            if not any("下机高" in t for t in texts):
                stage_fill(out,part,targeted_stages(p,part,r,[x+.02]))
        return "three_piece","按部位锚点识读的多片工艺单",parts+"；"+("另列"+accessory+"。" if accessory else "各片工艺原文已定位。"),[
            "此版式按部位、开针及其邻近组织取数，未证实的肩领时序、前后分夹或缩针方式需逐段确认。"]
    return "partial","分部件工艺单",("衣片："+parts+"；" if parts else "")+"纸面另列："+accessory+"。",[
        "图中部位组合不同于标准整前、整后、整袖；仅使用有原文的部件字段。"]
