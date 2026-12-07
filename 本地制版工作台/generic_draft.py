"""将部件轮廓、更正及识读版本绑定到原工作单。"""
from copy import deepcopy
import hashlib
import json
import re
import unicodedata

import sheet_jobs as jobs
import shape_flow


FILENAME = "通用部件复核.json"
MODEL_VERSION = 4
EDITABLE = ("name", "quantity", "cast_on", "turns", "geometry_type", "contour_text",
            "traced_points", "traced_size", "f4_rib_turns", "f4_left_rows", "f4_right_rows","f4_rib_in_outline")

BASE_MAPPING = {
    "gauge":("gauge_text",), "front_needles":("front_cast_on",), "back_needles":("back_cast_on",),
    "sleeve_needles":("sleeve_cast_on",), "body_turns":("front_body_turns",),
    "back_body_turns":("back_body_turns",),"sleeve_turns":("sleeve_body_turns",),
    "hem_turns":("front_rib_turns","back_rib_turns"),"hem_structure":("front_rib_structure","back_rib_structure"),
    "cuff_turns":("sleeve_rib_turns",),"cuff_structure":("sleeve_rib_structure",),"collar_cast_on":("collar_cast_on",),
    "front_hem_turns":("front_rib_turns",),"back_hem_turns":("back_rib_turns",),
    "front_hem_structure":("front_rib_structure",),"back_hem_structure":("back_rib_structure",),
}


def base_signature(sheet):
    reviewed=[(f["key"],str(f["value"]),f.get("reviewed_at","")) for f in sheet["fields"] if f.get("reviewed")]
    return hashlib.sha256(json.dumps(sorted(reviewed),ensure_ascii=False).encode("utf-8")).hexdigest()


def up_to_date(old,shape,sheet):
    return (old.get("model_version")==MODEL_VERSION and old.get("source_revision")==shape["revision"]
            and shape.get("reader_version")==shape_flow.READER_VERSION
            and old.get("base_signature")==base_signature(sheet))


def resolved_sources(shape,sheet):
    """上层字段只在人工确认后覆盖识读；整片表已手改的同项保留，并公开冲突。"""
    source={**shape,"values":dict(shape["values"]),"fields":list(shape.get("fields",[]))}
    known={f["key"] for f in source["fields"]}
    edited={k for change in shape.get("history",[]) for k in change.get("fields",{})}
    fields={f["key"]:f for f in sheet["fields"] if f.get("reviewed")}
    notes={}
    shape_fields={f["key"]:f for f in source["fields"]}
    pairs=list(BASE_MAPPING.items())
    pairs.extend((k,(k,)) for k in fields if k in shape_fields and k not in BASE_MAPPING and not k.startswith("extra_cast_"))
    owners=sorted((k[:-8] for k in shape_fields if k.endswith("_cast_on")),key=len,reverse=True)
    for k,f in fields.items():
        if not k.startswith("extra_cast_"):
            continue
        boxes={tuple(row["box"]) for row in shape_fields.get(k,{}).get("evidence",[]) if row.get("box")}
        if not boxes and f.get("verified_box"):
            boxes.add(tuple(f["verified_box"]))
        aliases=[key for key,field in shape_fields.items() if key.endswith("_cast_on") and
                 any(tuple(row.get("box") or ()) in boxes for row in field.get("evidence",[]))]
        pairs.append((k,(k,*aliases)))
    for key,targets in pairs:
        if key not in fields:
            continue
        f=fields[key];raw=f["value"]
        numeric_kind=("front_needles" if key.endswith("_cast_on") or key.startswith("extra_cast_") else key)
        value=jobs.normalized_value(numeric_kind,raw) if numeric_kind=="gauge" or numeric_kind.endswith(("_turns","_needles")) else raw
        if key.endswith("_quantity"):
            value=re.sub(r"^\s*(\d+)\s*(?:条|件|片|个)?\s*$",r"\1",str(raw))
        for target in targets:
            owner=next((p for p in owners if target.startswith(p+"_")),target.partition("_")[0])
            if target=="gauge_text":owner="*"
            if target.startswith("extra_cast_"):owner=target
            if target in edited and str(source["values"].get(target,""))!=str(value):
                msg=f"基础字段「{f['label']}」已确认为 {raw}，整片表该项已手改为 {source['values'].get(target)}；当前使用整片手改值。"
            else:
                source["values"][target]=value
                msg=f"基础字段「{f['label']}」已人工确认为 {raw}。"
                if target not in known:
                    name={"front_cast_on":"前片起针","back_cast_on":"后片起针","sleeve_cast_on":"袖片起针",
                          "collar_cast_on":"领贴起针"}.get(target,f["label"])
                    box=f.get("verified_box") or f.get("box")
                    original=f.get("verified_source") or f.get("source")
                    proof=[{"text":original,"box":box,"origin":"基础人工复核依据"}] if original and box else []
                    source["fields"].append({"key":target,"label":name,"value":value,"evidence":proof})
                    known.add(target)
            notes.setdefault(owner,[]).append(msg)
    return source,notes


def _same_numbered_source(prior,candidate,changes):
    def openings(piece):
        anchors=[]
        for row in piece.get("evidence",[]):
            text=re.sub(r"\s+","",unicodedata.normalize("NFKC",str(row.get("text",""))))
            if re.search(r"(?:开|起)(?:针)?\d+(?:针|支)",text) and row.get("box"):
                anchors.append((text,row["box"]))
        return anchors
    old,new=openings(prior),openings(candidate)
    if old and new:
        return any(a==b and max(abs(i-j) for i,j in zip(x,y))<=max(3,(x[3]-x[1])*.45)
                   for a,x in old for b,y in new)
    return "name" not in changes and prior.get("name")==candidate.get("name")


def _merge(shape, sheet, old):
    from generic_pieces import suggest_pieces
    source,source_notes=resolved_sources(shape,sheet)
    pieces = suggest_pieces(source, sheet["ocr"])
    if len({p["id"] for p in pieces}) != len(pieces):
        raise ValueError("同一张纸有重复的部件标识，无法保存轮廓。")
    current = {p["id"]: p for p in pieces}
    edits = deepcopy(old.get("edits", {}))
    for prior in old.get("pieces", []):
        key = prior["id"]
        legacy_f4=any(prior.get(k) not in (None,"") for k in ("f4_left_rows","f4_right_rows")) or any(
            k.startswith("f4_") for k in edits.get(key,{}))
        if prior.get("manual") and prior.get("f4_rib_turns") not in (None,""):
            legacy_f4=True
        if key in current:
            candidate=current[key]
            if (re.fullmatch(r"(?:ocr_|extra_cast_)\d+",key,re.I) and
                    not _same_numbered_source(prior,candidate,edits.get(key,{}))):
                prior_changes=edits.pop(key,{})
                if prior_changes or prior.get("manual"):
                    extra=deepcopy(prior)
                    token=hashlib.sha256(json.dumps([key,prior.get("name"),prior.get("evidence",[])],
                                     sort_keys=True,ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
                    extra.update(id="retained_"+token,manual=True,previous_source_id=key)
                    extra.setdefault("f4_rib_in_outline",not legacy_f4)
                    extra.setdefault("issues",[]).append("识读更新后原稿起针行与同编号候选不同；已独立保留旧手改件，请重新对照原图。")
                    pieces.append(extra)
                    edits[extra["id"]]=prior_changes
                continue
            for k,v in edits.get(key,{}).items():
                if k in ("cast_on","turns","f4_rib_turns") and candidate.get(k) not in (None,"") and str(candidate[k])!=str(v):
                    label={"cast_on":"起针","turns":"总转数","f4_rib_turns":"F4 罗纹转数"}[k]
                    candidate.setdefault("issues",[]).append(
                        f"本部件已将{label}改为 {v}，当前图纸及复核所得为 {candidate.get(k)}；保留部件手改值，请核对。")
                candidate[k]=v
            if "f4_rib_in_outline" in prior:
                candidate["f4_rib_in_outline"]=edits.get(key,{}).get("f4_rib_in_outline",prior["f4_rib_in_outline"])
            elif legacy_f4:
                candidate["f4_rib_in_outline"]=False
        elif prior.get("manual") or key in edits:
            extra = deepcopy(prior)
            extra.setdefault("f4_rib_in_outline",not legacy_f4)
            if not prior.get("manual"):
                extra["issues"] = [*extra.get("issues", []), "识读更新后需重新确认这个原稿部件。"]
            pieces.append(extra)
    for p in pieces:
        p.setdefault("f4_rib_in_outline",True)
        p.setdefault("issues",[]).extend([*source_notes.get("*",[]),*source_notes.get(p["id"],[])])
    gauge_text = re.fullmatch(r"(7|12)\s*(?:针|G)?", str(source["values"].get("gauge_text","")).strip(), re.I)
    suggested_gauge = int(gauge_text[1]) if gauge_text else None
    if old.get("gauge_edited") and suggested_gauge and suggested_gauge!=old.get("gauge"):
        for p in pieces:
            p["issues"].append(f"原稿及基础复核为 {suggested_gauge} 针；本单已手选 {old.get('gauge')} 针画板，请核对。")
    for p in pieces:
        p["issues"]=list(dict.fromkeys(p.get("issues",[])))
    return dict(job_id=shape["job_id"], image_sha256=shape["image_sha256"], original_name=sheet["original_name"],
                model_version=MODEL_VERSION,base_signature=base_signature(sheet),
                source_revision=shape["revision"], revision=old.get("revision", -1)+1,
                gauge=old.get("gauge") if old.get("gauge_edited") else suggested_gauge,
                gauge_edited=old.get("gauge_edited",False), pieces=pieces, edits=edits)


def load(job_id):
    folder=jobs.job_directory(job_id)
    shape_flow.load_draft(job_id)
    with jobs.locked(folder):
        shape=jobs.read_json(folder/"整片复核草稿.json")
        sheet=jobs.read_json(folder/"识读与复核.json")
        path=folder/FILENAME
        old=jobs.read_json(path) if path.is_file() else {}
        if old:
            if old["image_sha256"]!=shape["image_sha256"] or old["job_id"]!=job_id:
                raise ValueError("部件草稿与本单原图不相符。")
            if up_to_date(old,shape,sheet):
                return old
        doc=_merge(shape,sheet,old)
        jobs.save_json(path,doc)
        return doc


def save(job_id, document, gauge):
    folder=jobs.job_directory(job_id)
    with jobs.locked(folder):
        old=jobs.read_json(folder/FILENAME)
        shape=jobs.read_json(folder/"整片复核草稿.json")
        sheet=jobs.read_json(folder/"识读与复核.json")
        if (any(doc.get("job_id")!=job_id for doc in (document,old,shape,sheet)) or
                document.get("image_sha256")!=old["image_sha256"] or old["image_sha256"]!=shape["image_sha256"]
                or old["image_sha256"]!=sheet["sha256"] or type(document.get("revision")) is not int
                or document.get("revision")!=old["revision"] or not up_to_date(old,shape,sheet)):
            raise ValueError("另一窗口或工艺表已更新。请点「重载本单部件」再核对。")
        if gauge not in (None,7,12):
            raise ValueError("请选择本机已有的 7 针或 12 针试制机型。")
        previous={p["id"]:p for p in old["pieces"]}
        ids=[p["id"] for p in document["pieces"]]
        if len(ids)!=len(set(ids)) or not previous.keys()<=set(ids):
            raise ValueError("部件列表已变化，请重载本单部件。")
        updated=deepcopy(old)
        pieces=[]
        for candidate in document["pieces"]:
            key=candidate["id"]
            orig=previous.get(key)
            if orig is None:
                if not candidate.get("manual"):
                    raise ValueError("新增部件须使用「新增部件」。")
                pieces.append(deepcopy(candidate))
                continue
            piece=deepcopy(orig)
            for k in EDITABLE:
                if k not in candidate and k not in ("traced_points","traced_size"):
                    continue
                if k=="f4_rib_in_outline" and type(candidate[k]) is not bool:
                    raise ValueError("请明确选择轮廓总转数是否已含罗纹。")
                if candidate.get(k)!=orig.get(k):
                    piece[k]=candidate.get(k)
                    updated["edits"].setdefault(key,{})[k]=piece[k]
            pieces.append(piece)
        updated["pieces"]=pieces
        if gauge!=old.get("gauge"):
            updated.update(gauge=gauge,gauge_edited=True)
        if updated!=old:
            updated["revision"]+=1
            jobs.save_json(folder/FILENAME,updated)
        return updated
