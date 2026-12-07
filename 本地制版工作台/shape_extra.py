"""辨认插肩搬花、裤装、帽款及另列前后片的工艺纸，保留可定位的部件信息。"""
import re

from shape_variants import flat, proof


def refine_layout(result, page):
    """保留通用识读结果，凭原文中的部件组合识别特定纸型。"""
    rows = [(flat(row["text"]), row) for row in page.rows]

    def matches(pattern):
        return [(match, row) for text, row in rows if (match := re.fullmatch(pattern, text, re.I))]

    def has(pattern):
        return bool(matches(pattern))

    def field(key, label, value, evidence, *, note="", reference=True, status="候选"):
        item = next((f for f in result["fields"] if f["key"] == key), None)
        if item is None:
            item = {"key": key, "label": label}
            result["fields"].append(item)
        item.update(value=None if value is None else str(value), evidence=proof(evidence), status=status, note=note)
        if reference:
            item["reference_only"] = True

    def unique(key, label, pattern, *, note="", reference=True):
        hits = matches(pattern)
        values = {m[1] for m, _ in hits}
        if len(values) == 1:
            field(key, label, values.pop(), [r for _, r in hits], note=note, reference=reference)

    def classify(layout, scope, blocker, *, partial=False):
        result.update(layout=layout, scope=scope, generation_blockers=[blocker])
        if partial:
            result["document_kind"] = "partial"
        collar = next((f for f in result["fields"] if f["key"]=="collar_cast_on"), None)
        if collar and collar.get("value") and collar.get("evidence"):
            boxes = {tuple(r["box"]) for r in collar["evidence"] if r.get("box")}
            duplicate = [f for f in result["fields"] if f["key"].startswith("extra_cast_")
                         and f["label"] in ("领贴起针","领子起针") and f.get("value")==collar["value"]
                         and boxes and {tuple(r["box"]) for r in f["evidence"] if r.get("box")}==boxes]
            if duplicate:
                collar["label"] = duplicate[0]["label"]
                result["fields"] = [f for f in result["fields"] if f not in duplicate]

    if has(r"插肩搬花套衫") and has(r"袖[:：]?分左右织") and has(r"以上分前后夹收"):
        unique("raglan_body_pattern", "大身组织（纸面总说明）", r"组织[:：](单边搬花)")
        unique("front_center", "前片领中留针", r"第\d+次收花另\d+转中停(\d+)支分边收领", reference=False)
        unique("front_split_cue", "前片分领原句", r"(第\d+次收花另\d+转中停\d+支分边收领)")
        unique("raglan_sleeve_split", "袖山分收说明", r"(以上分前后夹收)")
        sleeve = next((f for f in result["fields"] if f["key"]=="sleeve_cast_on"), None)
        if sleeve and sleeve.get("evidence") and sleeve.get("value"):
            cast = sleeve["evidence"][0]
            nearby = [r for _,r in matches(r"袖[:：]?分左右织")
                      if abs(r["box"][0]-cast["box"][0]) < .04*page.w
                      and 0 < r["box"][1]-cast["box"][1] < .065*page.h]
            if len(nearby)==1 and nearby[0]["box"] not in [r["box"] for r in sleeve["evidence"]]:
                sleeve["evidence"].extend(proof(nearby))
        classify("插肩搬花套衫工艺单", "整前片、整后片、分左右的袖片及独立领贴。",
                 "原稿要求单边搬花、缩针、插肩袖分左右织并分前后夹收；需为这些工艺另行制版。")
        return result

    if not (has(r"针型[:：]?") and has(r"吓数师傅[:：]?")):
        return result

    if has(r"裤子\[左右\d+片\]开\d+针.*") and has(r"裤腰开\d+针.*"):
        unique("pants_waist_gauge", "裤腰局部机号（G）", r"裤腰\((\d+(?:\.\d+)?)G\)",
               note="机号印在裤腰组织栏，裤身机号须单独核对。")
        unique("pants_leg_count", "裤身左右片数", r"裤子\[左右(\d+)片\]开\d+针.*")
        unique("pants_body_turns", "裤身图旁总转数", r"总(\d+)")
        classify("左右裤身与独立裤腰工艺单", "左右裤身、裤脚罗纹与独立裤腰。",
                 "裤装需分别实现裤身两侧与前后裆收放针、裤腰；当前套衫生成器不适用于该结构。", partial=True)
        return result

    hood = (has(r"帽边开\d+针.*") and has(r"前片2\[左右\d+片\]开\d+.*")
            and has(r"袖片\[\d+片\]开\d+针.*"))
    split = (has(r"后片-1开\d+针.*") and has(r"前片-1\[左右\d+片\]开\d+针.*")
             and has(r"袖罗纹\[\d+片\]开\d+针.*"))
    if not (hood or split):
        return result

    unique("front_pair_count", "前片左右片数", r"前片\[左右(\d+)片\]开\d+针.*")
    if hood:
        unique("hood_front2_count", "前片2左右片数", r"前片2\[左右(\d+)片\]开\d+.*")
        unique("hood_sleeve_count", "袖片件数", r"袖片\[(\d+)片\]开\d+针.*")
        unique("hood_collar_count", "领子件数", r"领子\[(\d+)片\]开\d+针.*")
        # 此纸型的每幅图在衣片开针行上方、图框右侧各有一个“总”数。
        anchor_patterns = {"front": r"前片\[左右\d+片\]开\d+针.*", "back": r"后片开\d+针.*",
                           "sleeve": r"袖片\[\d+片\]开\d+针.*", "front2": r"前片2\[左右\d+片\]开\d+.*"}
        anchors = []
        for part, pattern in anchor_patterns.items():
            hits = matches(pattern)
            if len(hits) == 1:
                anchors.append((hits[0][1]["box"][0], part, hits[0][1]))
        anchors.sort()
        names = {"front":"前片", "back":"后片", "sleeve":"袖片"}
        totals = matches(r"总(\d+)(?:左|右)?")
        for (left, part, anchor), (right, _, _) in zip(anchors, anchors[1:]):
            candidates = [(m, r) for m, r in totals if left <= r["box"][0] < right
                          and r["box"][3] < anchor["box"][1]]
            if part in names and len(candidates) == 1:
                m, r = candidates[0]
                field(part+"_body_turns", names[part]+"身总转数", m[1], [r, anchor], reference=False)
        classify("分左右前片及帽边工艺单", "后片、成对的前片和前片2、两只袖片、两片领子及帽边。",
                 "两组左右前片、帽边、领子与衣袖分别成形，须核对连接、铲针及各部件的动作。", partial=True)
    else:
        unique("split_front1_count", "前片-1左右片数", r"前片-1\[左右(\d+)片\]开\d+针.*")
        unique("cuff_count", "独立袖罗纹件数", r"袖罗纹\[(\d+)片\]开\d+针.*")
        # 两件大身图各有一条在右侧的总转标尺。只认该尺栏中带明确“总”字的单一读数。
        # 全页 OCR 对小字号“总”可能输出字母或第四个数字，保留原文与坐标交给人核对。
        for key, label, pattern in (("front_body_turns","前片身总转数",r"前片\[左右\d+片\]开\d+针.*"),
                                    ("back_body_turns","后片身总转数",r"后片开\d+针.*")):
            anchors = matches(pattern)
            if len(anchors)!=1:
                continue
            anchor = anchors[0][1]
            right = anchor["box"][2]
            readings = [(text, row) for text, row in rows
                        if right < row["box"][0] < right + .20*page.w
                        and .17*page.h < row["box"][1] < anchor["box"][1] - .07*page.h
                        and re.fullmatch(r"总(?:计)?\d{1,4}(?:转)?|\d{4}|[^\d\s/:+*=\-]{1,2}\d{2,3}(?:转)?",text)]
            clear = re.fullmatch(r"总(?:计)?(\d{1,4})(?:转)?",readings[0][0]) if len(readings)==1 else None
            evidence = [row for _,row in readings] + [anchor]
            if clear:
                field(key,label,clear[1],evidence,reference=False)
            else:
                field(key,label,None,evidence,note="请点本行对照图旁总转标尺，再填写总转数。",reference=False,status="待核")
        placket = matches(r"门巾开\d+针.*")
        if len(placket) == 1:
            anchor = placket[0][1]
            nearby = [(m, r) for m, r in matches(r"四平(\d+)转")
                      if abs(r["box"][0]-anchor["box"][0]) < .04*page.w
                      and 0 <= anchor["box"][1]-r["box"][1] < .06*page.h]
            if len(nearby) == 1:
                m, r = nearby[0]
                field("placket_interlock_turns","门巾四平转数",m[1],[r,anchor])
        classify("左右前片及独立前后配片工艺单", "左右前片、后片、前片-1、后片-1、领子、门巾与袖罗纹。",
                 "原稿的袖部仅列袖罗纹；左右前片、后片及独立前后配片须分别制版。", partial=True)

    # 通用读取在细分纸型之前已生成缺项提示，已找到的总转不再提示缺失。
    recovered = {f["label"]+"未取得可定位的唯一读数。" for f in result["fields"] if f.get("value")}
    for name in ("missing_reasons", "flags"):
        result[name] = [text for text in result[name] if text not in recovered]
    return result
