"""读取本款原图的领贴说明，输出有坐标的工艺明细和仅覆盖罗纹起口段的恒强 CXC。"""
import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import unicodedata


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
PAPER = "9728374ced64b405d64c7546fe6d25819a2cbbc414e862bf2504aecf92bdaee3"
SEED = "67d8e01f717a12dcf104ec3b63241d28eb8e2d869ffcda9d3201792847fa2eee"
REVIEW = [
    "起底：纸单写结上梳，确认实机起底板、梳及本次用纱；现用模板为无起底板。",
    "顶密针及结平半转：确认前后床参与针位、度目、移圈顺序和行程方向。",
    "放眼1转和毛2转：确认放眼的针距、方向、床别，以及毛段的组织与纱嘴。",
    "间纱1转、打花1转：确认两段的纱嘴与针法、5个v实际做什么，是否分别占1针，以及对应机床的阅读方向。",
    "圆筒及罗纹密度为纸面拉伸量，编织度目需要本机实际纱线试样校准。",
]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def need(yes, reason):
    if not yes:
        raise ValueError(reason)


def rows_by_y(ocr):
    """按原图领贴区内文字中心分行；同一横行的框保持从左至右。"""
    bands = []
    for row in ocr["lines"]:
        x0, y0, x1, y1 = row.get("upright_box", row["box"])
        if not (350 <= (x0+x1)/2 <= 610 and 112 <= (y0+y1)/2 <= 318):
            continue
        bands.append(((y0+y1)/2, x0, {"text": row["text"], "box": [x0,y0,x1,y1],
                                       "confidence": row.get("confidence")}))
    result = []
    for y, x, row in sorted(bands, key=lambda it: (it[0], it[1])):
        if result and abs(result[-1][0]-y) <= 5:
            result[-1][1].append((x,row))
        else:
            result.append((y, [(x,row)]))
    return [[r for x,r in sorted(group, key=lambda it: it[0])] for y,group in result]


def read(ocr):
    bands = rows_by_y(ocr)
    def match(pattern):
        found = []
        for group in bands:
            words = " ".join(row["text"] for row in group)
            text = unicodedata.normalize("NFKC", words).replace("×","x").lower()
            m = re.fullmatch(pattern, text.strip())
            if m:
                found.append((group, m))
        need(len(found) == 1, f"领贴区域未唯一读到所需字样：{pattern}")
        return found[0]

    header, mh = match(r"领贴\s*(\d+)\s*针")
    density = []
    for org in (r"圆筒", r"1\s*x\s*1"):
        evidence, m = match(rf"({org})\s*(\d+)\s*支拉\s*(\d+)\s+(\d+)\s*/\s*(\d+)\s*英[吋寸]")
        mixed = Fraction(int(m[3]),1)+Fraction(int(m[4]),int(m[5]))
        density.append({"组织":m[1], "拉伸针数":int(m[2]), "英寸":float(mixed), "原图":evidence})
    start, m = match(r"\(\s*(\d+)\s*条\s*\)\s*领贴\s*:\s*开\s*(\d+)\s*支\s*面\s*(\d+)\s*支包")
    qty, cast, face = (int(m[i]) for i in (1,2,3))
    comb, m = match(r"结上梳\s*[,，]\s*圆筒\s*(\d+)\s*转")
    tube = int(m[1])
    rib, m = match(r"(1\s*x\s*1)\s+(\d+)\s*转")
    rib_turns = int(m[2])
    dense, m = match(r"顶密针\s*[,，]\s*圆筒\s*(\d+)\s*转\s*[,，]\s*结平\s*(半|\d+(?:\.\d+)?)\s*转")
    dense_tube = int(m[1]); flat_turn = 0.5 if m[2]=="半" else float(m[2])
    extra, m = match(r"圆筒\s*(\d+)\s*转")
    extra_turns = int(m[1])
    holes, m = match(r"放眼\s*(\d+)\s*转\s*[,，]\s*毛\s*(\d+)\s*转")
    hole, wool = int(m[1]), int(m[2])
    waste, m = match(r"间纱\s*(\d+)\s*转\s*打花\s*(\d+)\s*转")
    waste_turns, pattern_turns = int(m[1]), int(m[2])
    positions, m = match(r"(\d+(?:\s*v\s*\d+)+)\s*[,，]\s*间纱完")
    lengths = [int(v) for v in re.split(r"\s*v\s*",m[1])]
    cumulative = 0
    marks = []
    for n in lengths[:-1]:
        cumulative += n+1
        marks.append(cumulative)
    need(cumulative+lengths[-1] == cast, "净段加V数量与开针不平，需看图复核")
    steps = [
        {"工序":"起口","条数":qty,"开针":cast,"面包针数":face,"原图":start},
        {"工序":"结上梳及起底圆筒","圆筒转数":tube,"原图":comb},
        {"工序":"1×1罗纹","转数":rib_turns,"原图":rib},
        {"工序":"顶密针、圆筒及结平","圆筒转数":dense_tube,"结平转数":flat_turn,"原图":dense},
        {"工序":"圆筒","转数":extra_turns,"原图":extra},
        {"工序":"放眼及毛段","放眼转数":hole,"毛段转数":wool,"原图":holes},
        {"工序":"间纱及打花","间纱转数":waste_turns,"打花转数":pattern_turns,"原图":waste},
        {"工序":"间纱完前的V位置","净分段":lengths,"原图":positions},
    ]
    return {"部位":"领贴","针号":int(mh[1]),"针号依据":header,"密度":density,
            "由下向上的工序":steps,
            "V位置":{"六段合计":sum(lengths),"V数":len(marks),"开针":cast,
                     "解释":"假设每个V各占一针，从纸面文字左端第1针计起；针法、物理方向待核。",
                     "从纸面左起位置":marks,"方向镜像时从左数":sorted(cast+1-v for v in marks)},
            "尚需师傅核定":REVIEW}


def lower_cxc(info, template):
    need(sha(template)==SEED, "需要本机原生H3、12针、52寸的指定空模板")
    start, comb, rib = info["由下向上的工序"][:3]
    need(info["针号"]==12 and start["面包针数"]==1 and comb["圆筒转数"]==1,
         "原生差分目前只实证12针、面1支包、起底空转1转")
    cast, turns = start["开针"], rib["转数"]
    need(cast==321 and turns==12 and start["条数"]==1,"起针／罗纹与已看图核定的本款不同")
    buf=bytearray(template)
    struct.pack_into("<3i", buf, 4, cast,cast//2,cast-cast//2)
    struct.pack_into("<f", buf, 24, turns)
    struct.pack_into("<i", buf, 32, 0)   # 面1支包和空转1转来自相同版本F4对照。
    struct.pack_into("<i", buf, 176, 1)
    need(struct.unpack_from("<f",buf,24)[0]==turns,"写入罗纹转数失败")
    need(all(struct.unpack_from("<d4i",buf,612+i*128)==(0,0,1,0,0) for i in range(64)),
         "模板大身或领子栏含额外动作")
    return bytes(buf)


def put(path, data):
    if path.exists():
        need(path.read_bytes()==data, f"输出目录中已有不同内容的同名文件，请选新目录：{path}")
        return
    with path.open("xb") as handle:
        handle.write(data)
    need(path.read_bytes()==data,"输出回读不一致")


def text_report(info):
    lines=["领贴 321针 · M码工艺单", "",
           "仅起口下段已转入CXC。该文件设置面1支包、空转1转、1×1罗纹12转，保留试验模板的40转废纱。纸单写结上梳，本机模板为无起底板。本款另存的起口试片 PDS 已在主项目的“领贴”目录完成回读，39 行、最大跨度 321 针；完整领贴及实机效果待核。", "",
           "从下向上，原图逐行", ""]
    for step in info["由下向上的工序"]:
        lines.append(" ".join(r["text"] for r in step["原图"]))
    lines += ["","密度（纸单原文）"]
    lines.extend(" ".join(r["text"] for r in d["原图"]) for d in info["密度"])
    marks=info["V位置"]
    lines += ["",f"净段合计{marks['六段合计']}针，加{marks['V数']}个独立定位等于开针{marks['开针']}。"
              +"纸面从左至右定位为"+"、".join(map(str,marks["从纸面左起位置"]))+"针。"
              +"左右镜像时为"+"、".join(map(str,marks["方向镜像时从左数"]))+"针。",
              "", *info["尚需师傅核定"],"",
              "留样对照：25AWCDG1713 的领／领包边为12针，但其嵌入工艺开针为60、115或127；TP0213 L领为395针、三个定位，PDS机器字段14针。两者工序均与本领贴不同。"]
    return "\n".join(lines)+"\n"


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image",type=Path,default=Path("E:/cixingzb/a258ed7290a38f8959e4950139363eee.png"))
    ap.add_argument("--ocr",type=Path,default=PROJECT/"OCR原始行.json")
    ap.add_argument("--fresh",action="store_true",help="重新用本机离线 RapidOCR 读取指定原图")
    ap.add_argument("--template",type=Path,default=PROJECT/"CXC"/"H3_12G_原生309针33转.CXC")
    ap.add_argument("--out",type=Path,default=HERE)
    args=ap.parse_args()
    fingerprint=sha(args.image.read_bytes())
    need(fingerprint==PAPER,"这是只处理该张已复核工艺单的脚本")
    if args.fresh:
        sys.path.insert(0,str(PROJECT.parent/"离线工艺单助手"))
        from rapid_backend import recognize
        raw=recognize(str(args.image))
    else:
        raw=json.loads(args.ocr.read_text(encoding="utf-8-sig"))
        need(raw.get("source_sha256")==fingerprint,"OCR原文与指定原图指纹不一致")
    info=read(raw)
    lower=lower_cxc(info,args.template.read_bytes())
    info.update({"原图":str(args.image.resolve()),"原图SHA256":fingerprint,
                 "坐标":"原图左上为零，box为左上右下。原稿1177×822；由下向上列工艺。",
                 "OCR引擎":raw["engine"],"起口CXC_SHA256":sha(lower),
                 "输出边界":"仅覆盖321针面1支包、1转起底空转、1×1罗纹12转；上梳及罗纹后的组织未制成。模板废纱40转非纸单指定。"})
    args.out.mkdir(parents=True,exist_ok=True)
    put(args.out/"领贴_321针_1x1罗纹12转_仅下段_上梳待核.CXC",lower)
    put(args.out/"领贴_321针_逐行工艺及定位.json",(json.dumps(info,ensure_ascii=False,indent=2)+"\n").encode("utf8"))
    put(args.out/"领贴_321针_工艺原文与待核项.txt",text_report(info).encode("utf8"))
    print(f"已回读校验321针起口CXC；生成证据和定位列表：{args.out.resolve()}")


if __name__=="__main__":
    main()
