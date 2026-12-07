"""把编织工艺单的 OCR 转为可核对的候选值。box 使用 EXIF 摆正后的图像素。"""
import re
import unicodedata
from dataclasses import dataclass
from statistics import median


LABELS = (
    ("style", "款号"), ("size", "尺码"), ("gauge", "机号（针）"),
    ("front_needles", "前幅开针（针）"), ("back_needles", "后幅开针（针）"),
    ("sleeve_needles", "袖开针（针）"), ("hem_turns", "下摆转数（转）"),
    ("cuff_turns", "袖口转数（转）"), ("hem_structure", "下摆组织"),
    ("cuff_structure", "袖口组织"), ("body_turns", "衫身总转数（转）"),
    ("sleeve_turns", "袖身总转数（转）"), ("neck_spec", "领部工艺"),
    ("plain_density", "单边平方（支×转）"), ("rib_density", "1×1 组织平方（支×转）"),
    ("plain_yarn", "单边用毛"), ("rib_yarn", "1×1 组织用毛"),
)
TRADITIONAL = str.maketrans("後針轉開號碼領組織羅紋單邊雙線編織數幾條圓筒", "后针转开号码领组织罗纹单边双线编织数几条圆筒")
SEP = r"[:=\-·]*"
HEM = r"(?:衫脚|衣脚|下摆|下腳|衫腳|衣腳)"
CUFF = r"(?:袖咀|袖嘴|袖口)"
PIECES = {"front": r"前(?:幅|片|身)", "back": r"后(?:幅|片|身)", "sleeve": r"袖(?:子|片|身)?"}
OPEN = r"(?:开针(?:数)?|起针(?:数)?|开)"
OPEN_VALUE = r"(?P<v>[1-9]\d{0,3})(?![\d.])"
SHAPE = (r"(?P<v>(?:[1-9]\d?[xX×*][1-9]\d?)(?:罗纹|罗口)?"
         r"|双面罗纹|半畦编|全畦编|罗纹|罗口|单边|平针|双面|四平|元筒|圆筒)")
SIZES = r"(?:[2-9]X[LS]|X{0,4}[LS]|M|均码|F|\d{2,3}(?:/\d{2,3}[A-Z]?)?)"
STYLE_LABEL = r"(?:生产编号|产品编号|款(?:式编|式|编)?号|货号|款编)"
SIZE_LABEL = r"(?:尺码|码数|规格码|规格(?!表|书|单|要求))"
GAUGE_LABEL = r"(?:机号|针号|机针号|针型|针距)"
SEP_MARK = r"[/、,，~至-]"


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text)).translate(TRADITIONAL))


def union(boxes):
    valid = [b for b in boxes if b is not None]
    if not valid:
        return None
    return [min(b[0] for b in valid), min(b[1] for b in valid),
            max(b[2] for b in valid), max(b[3] for b in valid)]


@dataclass
class Span:
    raw: str
    box: list | None
    confidence: float | None = None

    @property
    def text(self):
        return compact(self.raw)


def combine(*spans):
    conf = [s.confidence for s in spans if isinstance(s.confidence, (int, float))]
    return Span(" ".join(s.raw for s in spans), union(s.box for s in spans), min(conf, default=None))


def upright_box(item, page):
    box = item.get("upright_box")
    if box is None:
        box = item.get("box")
        if not box or len(box) != 4:
            return None
        w, h, o = page.get("width"), page.get("height"), page.get("exif_orientation", 1)
        if o in range(2, 9) and w and h:
            x, y, X, Y = box
            box = {2: [w-X,y,w-x,Y], 3: [w-X,h-Y,w-x,h-y], 4: [x,h-Y,X,h-y],
                   5: [y,x,Y,X], 6: [h-Y,x,h-y,X], 7: [h-Y,w-X,h-y,w-x],
                   8: [y,w-X,Y,w-x]}[o]
    if len(box) == 4 and box[0] < box[2] and box[1] < box[3]:
        return list(map(round, box))
    return None


def page_spans(page):
    spans = []
    for item in page.get("lines", []):
        if not isinstance(item, dict) or not item.get("text"):
            continue
        # 一行 OCR 偶尔横跨多个表格栏；遇到宽空隙时按可定位的原词拆开。
        words = [Span(str(w["text"]), upright_box(w, page), w.get("confidence", item.get("confidence")))
                 for w in item.get("words", []) if w.get("text")]
        if words and all(w.box for w in words):
            rows = [[]]
            for word in words:
                last = rows[-1][-1] if rows[-1] else None
                if last and word.box[0] - last.box[2] > 3.2 * (word.box[3] - word.box[1]):
                    rows.append([])
                rows[-1].append(word)
            if len(rows) > 1:
                spans.extend(combine(*r) for r in rows)
                continue
        spans.append(Span(str(item["text"]), upright_box(item, page), item.get("confidence")))
    return spans


class Evidence:
    def __init__(self):
        self.candidates = {}
        self.hints = {}

    def add(self, key, value, span, note=""):
        self.candidates.setdefault(key, []).append((value, span, note))

    def hint(self, key, span, note):
        self.hints.setdefault(key, []).append((span, note))

    def result(self, key, label):
        cand = self.candidates.get(key, [])
        values = list(dict.fromkeys(v for v, _, _ in cand))
        value = ""
        note = "未识读到带字段名称的内容，请对照原图填写。"
        span = None
        if len(values) > 1:
            # 把冲突证据原文都交给界面；框同时包含这些位置。
            span = combine(*(s for _, s, _ in cand))
            note = "识读到多个不同值（" + "、".join(values) + "），请核对款式、尺码和部位。"
        elif cand:
            good = [c for c in cand if c[1].confidence is None or c[1].confidence >= .65]
            value, span, note = (good or cand)[0]
            if not good:
                value, note = "", "这段文字的 OCR 置信度偏低，请对照原图录入。"
        elif key in self.hints:
            span, note = self.hints[key][0]
        return {"key": key, "label": label, "value": value, "box": span.box if span else None,
                "source": span.raw if span else "", "note": note}


def aligned_right(left, right, distance):
    if not left.box or not right.box:
        return False
    a, b = left.box, right.box
    h = min(a[3] - a[1], b[3] - b[1])
    return min(a[3], b[3]) - max(a[1], b[1]) >= .55*h and -.2*h <= b[0]-a[2] <= distance*h


def adjacent_spans(spans):
    # 仅拼字段标签及其紧邻的一段，避免逐段拼接穿过多栏。
    end_label = re.compile(r"(?:" + "|".join((STYLE_LABEL, SIZE_LABEL, GAUGE_LABEL, HEM, CUFF,
                            r"(?:前幅|后幅|袖(?:片|子)?)" + SEP + r"(?:开针数|开针|开)",
                            HEM + r"(?:转数|组织)", CUFF + r"(?:转数|组织)")) + r")[:=]?$")
    for left in spans:
        if not left.box or not end_label.search(left.text):
            continue
        peers = [right for right in spans if right is not left and aligned_right(left, right, 3)]
        if len(peers) == 1:
            yield combine(left, peers[0])


def header_fields(ev, s):
    t = s.text
    for key, label, pattern in (
        ("style", STYLE_LABEL, r"(?P<v>[A-Z0-9][A-Z0-9_./-]{2,37})"),
        ("size", SIZE_LABEL, r"(?P<v>" + SIZES + r")(?=码|[^A-Z0-9]|$)"),
        ("gauge", GAUGE_LABEL, r"(?P<v>[1-9]\d?(?:\.\d+)?)\s*(?:G|针)?"),
    ):
        if not re.search(label, t):
            continue
        ev.hint(key, s, "已定位标签，数值缺失或不清，请对照原图填写。")
        for m in re.finditer(label + SEP + pattern, t, re.I):
            v = m["v"]
            if key == "style" and not any(c.isdigit() for c in v):
                continue
            end = t[m.end():]
            if key in ("size", "gauge"):
                if key == "size" and m[0].startswith("规格") and not m[0].startswith("规格码"):
                    if v.isdigit() and not end.startswith("码"):
                        continue
                more = SIZES if key == "size" else r"\d{1,2}"
                multi = re.match(r"^码?" + SEP_MARK + r"(" + more + r")", end, re.I)
                if multi:
                    ev.add(key, v.upper(), s)
                    ev.add(key, multi[1].upper(), s)
                    continue
                if key == "gauge" and (end.startswith((".", "+")) or re.match(r"^\d", end)):
                    continue
            ev.add(key, v.upper(), s)

    # “12G”自身含机号单位，但仅在明确的机型字段中采用，避免纱重和设计编号。
    for m in re.finditer(r"(?:机型|机器类型|横机|针型)" + SEP + r"([1-9]\d?)G(?![A-Z0-9])", t, re.I):
        ev.add("gauge", m[1], s)


def piece_fields(ev, s, anchors):
    for part, piece in PIECES.items():
        key = part + "_needles"
        label = piece + SEP + OPEN
        for m in re.finditer(label, s.text):
            anchors[part].append(s)
            ev.hint(key, s, "已定位开针行，开针数或单位未完整识读，请看原图。")
            tail = s.text[m.end():].lstrip(":=")
            unit = r"(?:支|针|枚|$)"
            if "针" in m[0]:
                unit = r"(?:支|针|枚|(?=[,，;；、]|前幅|后幅|袖|$))"
            match = re.match(OPEN_VALUE + unit, tail)
            if match:
                ev.add(key, match["v"], s)
                second = re.match(SEP_MARK + r"(\d+)(?:支|针)", tail[match.end():])
                if second:
                    ev.add(key, second[1], s)


def explicit_structure(ev, s):
    t = s.text
    # 空间上相近的“组织:单边”“组织:1x1”可能分别属于多种部位。
    # 只使用写明部位的描述，识别同一行明确共用的组织。
    for key, part in (("hem", HEM), ("cuff", CUFF)):
        for name in re.finditer(part, t):
            if re.match(r"(?:高|宽|阔|长|围)", t[name.end():]):
                continue
            after = t[name.end():]
            shared = re.match(r"(?:及|和|与|、)(?:" + HEM + "|" + CUFF + ")", after)
            if shared:
                after = after[shared.end():]
            intro = SEP + r"(?:组织|织法|罗纹组织)?" + SEP + r"[（(]?"
            shape = re.match(intro + SHAPE, after)
            if shape:
                ev.add(key + "_structure", re.sub(r"[xX*]", "×", shape["v"]), s)
                alternative = re.match(SEP_MARK + SHAPE, after[shape.end():])
                if alternative:
                    ev.add(key + "_structure", re.sub(r"[xX*]", "×", alternative["v"]), s)
            else:
                ev.hint(key + "_structure", s, "已定位部位，组织或罗纹比例未完整识读。")

            # 排除开针后的圆筒行与其余工艺转数。允许直接写“下摆1×1 17转”。
            amount = re.match(intro + r"(?:" + SHAPE.replace("?P<v>", "?:") + r")?\)?"
                              + r"(?:共|总|织|转数|转数为|共织)?" + SEP + r"([1-9]\d{0,3})转", after)
            symbolic = re.match(r"^(?:转数|总转数)" + SEP + r"([1-9]\d{0,3})(?:转|$)", after)
            if amount or symbolic:
                matched = amount or symbolic
                ev.add(key + "_turns", matched[1], s)
                alternative = re.match(SEP_MARK + r"(\d+)转", after[matched.end():])
                if alternative:
                    ev.add(key + "_turns", alternative[1], s)


def from_layout(ev, spans, anchors):
    turns = [s for s in spans if s.box and re.fullmatch(r"[1-9]\d{0,3}转", s.text)]
    for part, items in anchors.items():
        key = "cuff" if part == "sleeve" else "hem"
        for anchor in items:
            if not anchor.box:
                continue
            a = anchor.box
            h = a[3] - a[1]
            # 图底常分三行“转数 / 组织 / 开针”。按开针左缘同列找候选，
            # 再用组织行或同片上方的衣身描述双重定位，拒绝其它成形转数。
            local = [s for s in turns if 0 < a[1]-s.box[3] <= 2.1*h
                     and abs(a[0]-s.box[0]) <= 2.5*h]
            if len(local) != 1:
                continue
            turn = local[0]
            t = turn.box
            zone = [s for s in spans if s.box and s is not anchor
                    and -.45*h <= a[1]-s.box[3] <= 6*h and abs(a[0]-s.box[0]) <= 3*h]
            structure = [s for s in zone if t[1] <= s.box[1] and re.search(CUFF if key=="cuff" else HEM, s.text)
                         and not re.search(r"高|阔|宽|长", s.text)]
            body = [s for s in zone if s.box[3] <= t[1] and t[1]-s.box[3] <= 2.5*h
                    and re.search(r"(?:袖身|袖片)" + SEP + r"(?:单边|平针|双面|组织)" if key=="cuff"
                                  else r"(?:衫身|衣身|大身)" + SEP + r"(?:单边|平针|双面|组织)", s.text)]
            if structure or body:
                evidence = sorted([turn, *(structure[:1] or body[:1]), anchor], key=lambda s: s.box[1])
                ev.add(key+"_turns", turn.text[:-1], combine(*evidence),
                       "图底独立转数按同片组织和开针位置关联，请核对图框。")
                if not structure:
                    ev.hint(key+"_structure", combine(turn, anchor), "请核对转数与开针之间的组织行，OCR 未读全。")


def material_blocks(ev, spans):
    """使用同一纵栏内最近的明确组织标题，保留纸单平方单位及用毛原文。"""
    heads = [s for s in spans if s.box and re.fullmatch(r"组织[:=](.{1,10})", s.text)]
    for s in spans:
        if not s.box or not re.match(r"(?:平方|毛料)[:=]", s.text):
            continue
        a = s.box
        height = a[3]-a[1]
        limit = 2*height if s.text.startswith("毛料") else 4*height
        local = [h for h in heads if -.45*height <= a[1]-h.box[3] <= limit
                 and abs(a[0]-h.box[0]) < 2*height]
        if not local:
            continue
        local.sort(key=lambda h: h.box[3], reverse=True)
        if len(local) > 1 and local[0].box[3]-local[1].box[3] < height:
            continue
        header = local[0]
        shape = re.split("[:=]", header.text, maxsplit=1)[1]
        prefix = "plain" if shape == "单边" else "rib" if re.fullmatch(r"1[xX×*]1(?:罗纹)?", shape) else ""
        if not prefix:
            continue
        evidence = combine(header, s)
        if s.text.startswith("平方"):
            key = prefix + "_density"
            ev.hint(key, evidence, "请核对该组织的平方、支数、转数及小数点。")
            # 纸单将二者记为每个“平方”的支数和转数，未给出平方边长。
            m = re.fullmatch(r"平方[:=](\d{1,2}(?:\.\d{1,2})?)支[xX×*](\d{1,2}(?:\.\d{1,2})?)转", s.text)
            if m and all(float(n) > 0 for n in m.groups()):
                ev.add(key, m[1]+"×"+m[2], evidence, "按纸单“平方”原单位记录，请复核小数点。")
        else:
            m = re.fullmatch(r"毛料[:=](.{2,48})", s.text)
            if m and re.search(r"\d+(?:条|股|支)", m[1]):
                ev.add(prefix+"_yarn", m[1], evidence, "请核对该组织的纱色、股数和添纱。")


def diagram_cast_on(ev, spans):
    # 部分纸单直接写“前片 … 针”“袖片 ×2 对称 … 针”。仅在相邻同片
    # 明确出现“起口 / 起针”时将其认作片底针数。
    cast_on = [s for s in spans if s.box and re.search(r"起口|起针", s.text)]
    for s in spans:
        if not s.box:
            continue
        m = re.fullmatch(r"(前片|后片|袖片)(?:[×xX*]\d+(?:对称)?)?[:=]?(\d{1,4})针", s.text)
        if not m:
            continue
        a = s.box
        height = a[3]-a[1]
        nearby = [c for c in cast_on if -.5*height <= a[1]-c.box[3] <= 1.6*height
                  and min(a[2],c.box[2])-max(a[0],c.box[0]) >= .6*height]
        if len(nearby) != 1:
            continue
        part = {"前片":"front", "后片":"back", "袖片":"sleeve"}[m[1]]
        edge = "cuff" if part == "sleeve" else "hem"
        evidence = combine(nearby[0], s)
        ev.add(part + "_needles", m[2], evidence, "按同一织片下方的起口标记关联，请核对。")
        shape = re.search(SHAPE + r"起(?:口|针)", nearby[0].text)
        if shape:
            ev.add(edge + "_structure", re.sub(r"[xX*]","×",shape["v"]), evidence)


def handwritten_review(spans):
    key, label = "handwritten_notes", "手写批注（人工录入）"
    explicit = [s for s in spans if re.search(r"手写(?:批注|备注|说明)|手寫(?:批註|備註)", s.text)]
    located = [s for s in spans if s.box]
    if not explicit and located:
        # 不能从普通 OCR 判定书写方式。仅给成组的大字纱嘴/左右符号留复核位置。
        height = median(s.box[3]-s.box[1] for s in located)
        large = [s for s in located if s.box[3]-s.box[1] >= 1.55*height]
        marks = [s for s in large if re.search(r"\d[LR]|(?:废纱|拉架).*[LR]", s.text, re.I)]
        if len(marks) >= 2:
            head = marks[0].box
            block = [s for s in marks if abs(s.box[0]-head[0]) <= 4*height
                     and abs(s.box[1]-head[1]) <= 11*height]
            if len(block) >= 2:
                explicit = sorted(block, key=lambda s: s.box[1])
    source = combine(*explicit) if explicit else None
    return {"key": key, "label": label, "value": "", "box": source.box if source else None,
            "source": source.raw if source else "",
            "note": "已定位疑似批注，请逐行核对原图后手工录入。" if source else "请在原图查阅手写批注，有内容时手工录入。"}


def extract_fields(ocr: dict) -> list[dict]:
    """字段均可人工修改。box 对应摆正预览；无法可靠关联时返回空值和证据。"""
    spans = page_spans(ocr)
    ev = Evidence()
    anchors = {p: [] for p in PIECES}
    for s in [*spans, *adjacent_spans(spans)]:
        header_fields(ev, s)
        piece_fields(ev, s, anchors)
        explicit_structure(ev, s)
        for key, part in (("body_turns", "(?:衣身|衫身|大身)"), ("sleeve_turns", "(?:袖身|袖片)")):
            for m in re.finditer(part + r"(?:共|总|合计|总转数)" + SEP + r"([1-9]\d{0,3})转", s.text):
                ev.add(key, m[1], s)
        neck = re.search(r"(?:领子用|领部用料[:=]|领子用料[:=])(.{2,45})", s.text)
        if neck:
            ev.add("neck_spec", neck[0], s, "请核对领用毛料、股数和弹力纱规格。")
    from_layout(ev, spans, anchors)
    material_blocks(ev, spans)
    diagram_cast_on(ev, spans)
    results = [ev.result(key, label) for key, label in LABELS]
    if any(len({v for v, _, _ in ev.candidates.get(key, [])}) > 1 for key in ("style", "size")):
        for item in results:
            if item["key"] not in ("style", "size") and item["value"]:
                item["value"] = ""
                item["note"] = "这页含多个款号或尺码，请先定位目标款码，再核对本项原文。"
    return [*results, handwritten_review(spans)]
