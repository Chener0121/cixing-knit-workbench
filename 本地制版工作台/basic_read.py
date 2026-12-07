"""以同张图的部位原文补齐基础复核表；已确认的值及其原始凭据独立保留。"""

from shape_read import extract_shape


READER_VERSION = 3
SCOPE_PREFIX = "本图识别范围"


def candidates(ocr):
    result = extract_shape(None, ocr)
    fields = {f["key"]: f for f in result["fields"]}
    return result, fields


def evidence_for(nodes):
    evidence = []
    for node in nodes:
        for row in node.get("evidence", []):
            if row.get("box") and row.get("text") and row not in evidence:
                evidence.append(row)
    if not evidence:
        return {}
    box = [op(row["box"][i] for row in evidence) for i, op in enumerate([min,min,max,max])]
    scores = [row["confidence"] for row in evidence if row.get("confidence") is not None]
    return {"source": " ｜ ".join(dict.fromkeys(r["text"] for r in evidence)), "box": box,
            "confidence": min(scores, default=None), "evidence": evidence}


def reconcile(sheet):
    result, indexed = candidates(sheet["ocr"])
    by_key = {f["key"]: f for f in sheet["fields"]}
    warnings = []

    def set_field(key, label, value, nodes, note=""):
        source = evidence_for(nodes)
        if not source:
            return
        field = by_key.get(key)
        if field is None:
            field = {"key":key, "reviewed":False}
            sheet["fields"].append(field)
            by_key[key] = field
        original_detected = field.get("detected","")
        if field.get("reviewed"):
            if str(value) != str(original_detected) and str(field["value"]) != str(value):
                warnings.append(f"{label}保留已确认的「{field['value']}」，按本图部位原文重读为「{value or '待分部位核对'}」。")
        else:
            field["value"] = str(value)
        field.update(label=label, detected=str(value), note=note, **source)

    def project(key, label, shape_key, note=""):
        node = indexed.get(shape_key) or {}
        if node.get("value") not in (None,""):
            set_field(key,label,node["value"],[node],note or node.get("note",""))

    competing_sizes = any("识读到多个不同值" in by_key[key].get("note","") for key in ("style","size"))
    explicit_cast = any(f.get("value") and ("起口" in f["source"] or "起针" in f["source"])
                        for f in (by_key["front_needles"],by_key["back_needles"],by_key["sleeve_needles"]))
    if competing_sizes:
        warnings.append("同页读到多个款号或尺码，须先区分目标款码，再采用其针数和转数。")
    elif result["document_kind"] == "not_sheet" and not explicit_cast:
        for f in sheet["fields"]:
            if not f.get("reviewed"):
                f.update(value="", detected="", note="当前图片未识得衣片工艺，请查阅设计／示意图。")
    else:
        if result["document_kind"]=="not_sheet" and explicit_cast:
            result.update(document_kind="partial",scope="局部衣片图上有明确的起口或起针标注。")
        for key,label,shape_key in (
                ("size","尺码","size"), ("gauge","机号（针）","gauge_text"),
                ("front_needles","前幅开针（针）","front_cast_on"),
                ("back_needles","后幅开针（针）","back_cast_on"),
                ("sleeve_needles","袖开针（针）","sleeve_cast_on"),
                ("cuff_structure","袖口组织","sleeve_rib_structure"),
                ("cuff_turns","袖口转数（转）","sleeve_rib_turns"),
                ("body_turns","前片衫身总转数（转）","front_body_turns"),
                ("back_body_turns","后片衫身总转数（转）","back_body_turns"),
                ("sleeve_turns","袖身总转数（转）","sleeve_body_turns"),
                ("collar_cast_on","独立领贴开针（针）","collar_cast_on")):
            project(key,label,shape_key)
        for key, label, suffix in (("hem_structure","下摆组织","rib_structure"),("hem_turns","下摆转数（转）","rib_turns")):
            nodes = [node for part in ("front","back") if (node:=indexed.get(part+"_"+suffix)) and node.get("value")]
            values = list(dict.fromkeys(n["value"] for n in nodes))
            if len(values)==1:
                set_field(key,label,values[0],nodes)
            elif len(values)>1:
                set_field(key,label,"",nodes,"前后片不同，请按下面两个部位的原文核对。")
                for part, prefix in (("front","前片"),("back","后片")):
                    project(part+"_"+key,prefix+label,part+"_"+suffix)
        for key, node in indexed.items():
            if key.startswith("extra_cast_") and "领贴" not in node["label"]:
                project(key,node["label"],key)
        if result.get("layout")=="前后片横织及独立贴条":
            for prefix,label in (("collar","领贴"),("hem_band","衫脚贴"),("cuff_band","袖脚贴")):
                for suffix,title in (("cast_on","开针（针）"),("quantity","条数"),("turns","图内转数（转）")):
                    key=prefix+"_"+suffix
                    project(key,"独立"+label+title,key)
            if by_key["hem_structure"].get("value"):
                by_key["hem_structure"]["label"]="前后幅衫脚组织（规格栏）"
            for key in ("sleeve_needles","cuff_structure","cuff_turns","sleeve_turns"):
                f = by_key[key]
                if not f.get("reviewed"):
                    f.update(value="",detected="",source="",box=None,note="只列袖脚贴，未列独立袖身。")

    flags = sheet.setdefault("template_flags",[])
    if result["document_kind"]!="three_piece":
        flags[:]=[s for s in flags if not s.startswith("圆领单边套衫可在")]
    if result.get("scope"):
        flags[:]=[s for s in flags if not s.startswith(SCOPE_PREFIX)]
        flags.append(SCOPE_PREFIX+"："+result["scope"])
    flags.extend(warnings)
    sheet.update(basic_reader_version=READER_VERSION,document_kind=result["document_kind"],
                 scope=result["scope"])
