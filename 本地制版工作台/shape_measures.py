"""从纸面明示为厘米的部位量度表取数。尺寸不参与衣片针数与转数计算。"""

from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import re
import unicodedata


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


NAMES = {
    "胸阔 胸宽":"chest_width", "胸围":"chest_circumference", "上胸阔 上胸宽":"upper_chest_width",
    "肩阔 肩宽":"shoulder_width", "身长 衣长":"body_length", "夹阔斜度":"armhole_diagonal",
    "膊斜 肩斜":"shoulder_slope", "领阔 领宽":"neck_width", "前领深":"front_neck_depth",
    "后领深":"back_neck_depth", "腰阔 腰宽":"waist_width", "腰距":"waist_position",
    "下脚阔 下摆宽 下摆阔":"hem_width", "领贴高":"neck_band_height", "衫脚高 下摆高":"hem_height",
    "袖咀高 袖罗高":"cuff_height", "袖口阔 袖口宽":"cuff_width", "袖长膊边度":"sleeve_length_shoulder",
    "袖长":"sleeve_length", "袖阔 袖宽":"sleeve_width", "领高":"neck_height", "挂肩":"armhole",
    "挂肩平收":"armhole_bind", "袖山宽":"sleeve_cap_width", "帽边":"hood_band", "帽宽":"hood_width",
    "帽顶宽":"hood_top_width", "帽高":"hood_height", "门襟宽":"placket_width", "门巾宽":"front_band_width",
    "裤长":"trouser_length", "裤腿宽":"trouser_leg_width", "裤腰宽":"trouser_waist_width",
    "裤脚宽":"trouser_hem_width", "裤脚高":"trouser_hem_height", "后档平收 后裆平收":"back_rise_bind",
    "前档平收 前裆平收":"front_rise_bind", "后档 后裆":"back_rise", "前档 前裆":"front_rise",
    "腰边高":"waistband_height", "前后档相差 前后裆相差":"rise_difference",
}
LABEL = {name: code for names, code in NAMES.items() for name in names.split()}
# 小字“阔”的内外框常被整页识作“间、阁”，只作有标记的部位建议。
UNCERTAIN_LABELS = {part+mistake: part+"阔" for part in ("胸","肩","领","下脚","袖口")
                    for mistake in ("间","阁","飼","闷")}
NUMBER = re.compile(r"\d{1,3}(?:\.\d{1,3})?")


def centre(row):
    x,y,z,b = row["box"]
    return (x+z)/2, (y+b)/2


def header(rows):
    for row in rows:
        text = compact(row["text"])
        x,y,z,b = row["box"]
        if re.fullmatch(r"量度单位[:：]?(?:厘米|cm)",text,re.I):
            w = z-x
            return [row], x-.18*w, x+.60*w, x+.68*w, x+1.64*w
        if text == "部位":
            matches = [r for r in rows if compact(r["text"]).lower() in ("厘米","cm") and
                       0<r["box"][0]-z<4*(b-y) and abs(centre(r)[1]-centre(row)[1])<.36*(b-y)]
            if len(matches)==1:
                unit = matches[0]
                width = unit["box"][2]-x
                return [row,unit], x-.35*width,x+.48*width, x+.48*width,unit["box"][2]+.12*width
    return None


def grid(rows, head):
    heads,left,label_end,num_min,right = head
    top = max(centre(r)[1] for r in heads)
    boundaries = [centre(r)[1] for r in rows if left<=r["box"][0]<=label_end and centre(r)[1]>top and
                  re.match(r"每打落机重量|衣片$|重量|总重|复核人",compact(r["text"]))]
    end = min(boundaries,default=float("inf"))
    cells = []
    nums = []
    for r in rows:
        x=r["box"][0]; cx,y=centre(r); text=compact(r["text"])
        if not top<y<end:
            continue
        if left<=x<=label_end:
            paired=re.fullmatch(r"([\u4e00-\u9fff]{1,8})(\d{1,3}(?:\.\d{1,3})?)",text)
            if paired and paired[1] in LABEL and r["box"][2]>=num_min:
                cells.append((y,paired[1],r));nums.append((y,paired[2],r))
            elif re.fullmatch(r"[\u4e00-\u9fff]{1,8}",text):
                cells.append((y,text,r))
        if num_min<=cx<=right and NUMBER.fullmatch(text):
            nums.append((y,text,r))
    nums.sort(key=lambda a:a[0])
    if not nums:
        return []
    heights=[r["box"][3]-r["box"][1] for _,_,r in nums]
    typical=median(heights)
    gaps=[b[0]-a[0] for a,b in zip(nums,nums[1:]) if .6*typical<b[0]-a[0]<3*typical]
    pitch=median(gaps) if gaps else 1.5*typical
    result=[]
    for y,value,row in nums:
        if result and y-result[-1]["y"]>3.2*pitch:
            break
        matches=[(s,r) for yy,s,r in cells if abs(yy-y)<.42*pitch]
        result.append({"y":y,"text":value,"number":row,"labels":matches})
    return result


def reread(page, head, rows):
    from PIL import Image, ImageOps
    from shape_read import infer
    path=getattr(page,"image_path",None)
    if not path or not rows:
        return []
    number_rows=[r["number"] for r in rows]
    h=median(r["box"][3]-r["box"][1] for r in number_rows)
    if h>=26 and all((r.get("confidence") or 0)>=.92 for r in number_rows):
        return []
    labels=[r for cell in rows for _,r in cell["labels"]]
    all_rows=number_rows+labels
    x0=max(0,int(min([r["box"][0] for r in all_rows]+[head[0][0]["box"][0]])-2))
    x1=min(page.w,int(max(r["box"][2] for r in all_rows)+.40*h))
    y0=max(0,int(min(r["box"][1] for r in all_rows)-.12*h))
    y1=min(page.h,int(max(r["box"][3] for r in all_rows)+.12*h))
    if x1<=x0 or y1<=y0:
        return []
    with Image.open(path) as original:
        upright=ImageOps.exif_transpose(original)
        if upright.size != (page.w,page.h):
            return []
        crop=upright.crop((x0,y0,x1,y1)).convert("RGB")
        scale=min(4.,1400/crop.height)
        zoom=crop.resize((max(1,round(crop.width*scale)),max(1,round(crop.height*scale))),Image.Resampling.LANCZOS)
    with TemporaryDirectory(prefix="cixing-measures-") as folder:
        img=Path(folder)/"table.png"
        zoom.save(img); result=infer(img)
    evidence=[]
    for row in result["lines"]:
        a,b,c,d=row.get("upright_box") or row["box"]
        evidence.append({"text":row["text"],"confidence":row.get("confidence"),
            "box":[round(x0+a*crop.width/zoom.width),round(y0+b*crop.height/zoom.height),
                   round(x0+c*crop.width/zoom.width),round(y0+d*crop.height/zoom.height)],
            "origin":"尺寸表局部OCR"})
    return grid(evidence,head)


def add_measurements(page,out):
    head=header(page.rows)
    if not head:
        return
    full=grid(page.rows,head)
    try:
        local=reread(page,head,full)
    except (OSError,RuntimeError,ValueError) as err:
        out.flags.append("尺寸表局部复读未完成："+str(err));local=[]
    by_key={}
    recovered=[r for r in local if r["labels"] and not any(abs(c["y"]-r["y"])<
               .53*(c["number"]["box"][3]-c["number"]["box"][1]) for c in full)]
    for cell in sorted(full+recovered,key=lambda r:r["y"]):
        height=cell["number"]["box"][3]-cell["number"]["box"][1]
        others=[v for v in local if v is not cell and abs(v["y"]-cell["y"])<height*.53]
        readings=[cell,*others]
        names=[(n,r) for rec in readings for n,r in rec["labels"] if n in LABEL]
        name_in_doubt=False
        if not names:
            names=[(UNCERTAIN_LABELS[n],r) for rec in readings for n,r in rec["labels"] if n in UNCERTAIN_LABELS]
            name_in_doubt=bool(names)
        keys={LABEL[n] for n,_ in names}
        if len(keys)!=1:
            observations="、".join(dict.fromkeys(r["text"] for r in readings))
            out.flags.append("厘米表中数值「"+observations+"」的部位标签缺失或冲突，请对照原图。")
            continue
        key=next(iter(keys));canon_name=names[0][0]
        if key not in by_key:
            by_key[key]=(canon_name,[],name_in_doubt)
        by_key[key][1].extend(readings)
    for key, (name,readings,uncertain_label) in by_key.items():
        values={float(r["text"]) for r in readings}
        evidence=[]
        for rec in readings:
            for row in [*[r for _,r in rec["labels"]],rec["number"]]:
                if row not in evidence:
                    evidence.append(row)
        notes=["厘米表的参考尺寸。"]
        if uncertain_label:
            notes.append("小字部位名疑似「"+name+"」，请核对标签原字。")
        stable=len(values)==1
        sufficient=max((rec["number"].get("confidence") or 0) for rec in readings)>=.90
        if not stable or not sufficient:
            observations="、".join(dict.fromkeys(r["number"]["origin"]+" "+r["text"] for r in readings))
            notes.append("数值待核（"+observations+"）。")
        f=out.add("measure_"+key+"_cm",name+"（厘米）",readings[0]["text"] if stable and sufficient else None,
                  evidence+head[0],"".join(notes),"候选" if stable and sufficient and not uncertain_label else "待核")
        f["reference_only"]=True
        f["unit"]="cm"
    if not full:
        return
    # 即使数值格漏读，保留已读得的部位，避免用相邻行数字填补。
    _,left,right,_,_=head
    top,bottom=full[0]["number"]["box"][1],full[-1]["number"]["box"][3]
    for row in page.rows:
        name=compact(row["text"]);_,y=centre(row)
        if name not in LABEL or LABEL[name] in by_key or not top<=y<=bottom or not left<=row["box"][0]<=right:
            continue
        key="measure_"+LABEL[name]+"_cm"
        if key in out.by_key:
            continue
        f=out.add(key,name+"（厘米）",None,[row,*head[0]],"已读到部位，同一行未取得可核对的数值。","待核")
        f.update(reference_only=True,unit="cm")
