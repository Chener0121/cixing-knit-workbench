"""将当前图片的 OCR、逐项人工更正和本次恒强导出绑定在同一份工作单上。"""
from datetime import datetime
from pathlib import Path
import subprocess
import tempfile

import sheet_jobs as jobs

READER_VERSION = 4


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_draft(job_id):
    from shape_read import extract_shape
    folder = jobs.job_directory(job_id)
    saved = folder / "整片复核草稿.json"
    with jobs.locked(folder):
        previous = jobs.read_json(saved) if saved.is_file() else None
        if previous and previous.get("reader_version", 0) >= READER_VERSION:
            return previous
        sheet = jobs.read_json(folder / "识读与复核.json")
        if jobs.sha(Path(sheet["source_path"])) != sheet["sha256"]:
            raise ValueError("存档原图已经变化，请重新选择图片。")
        recognition = extract_shape(Path(sheet["source_path"]), sheet["ocr"])
        fields = recognition["fields"]
        if recognition.get("document_kind") != "three_piece":
            # 衣片不同的纸单只列有原文的项目，以及应补的机号和已定位的疑点。
            fields = [f for f in fields if f.get("value") is not None or f.get("evidence")
                      or (f["key"]=="gauge_text" and recognition.get("applicable"))]
        if len({f["key"] for f in fields}) != len(fields):
            raise ValueError("工艺字段重复，无法定位确认值。")
        values = {f["key"]: str(f["value"]) if f.get("value") is not None else "" for f in fields}
        draft = {"job_id":job_id, "image_sha256":sheet["sha256"], "image":sheet["source_path"],
                 "original_name":sheet["original_name"], "fields":fields, "values":values,
                 "layout":recognition.get("layout"),"applicable":recognition.get("applicable",False),
                 "flags":recognition.get("flags",[]), "profile":None, "revision":0, "history":[]}
        draft.update(reader_version=READER_VERSION, document_kind=recognition.get("document_kind","unknown"),
                     original_pieces=recognition.get("pieces",{}),
                     scope=recognition.get("scope",""), missing_reasons=recognition.get("missing_reasons",[]),
                     generation_blockers=recognition.get("generation_blockers",[]))
        if previous:
            if previous["image_sha256"] != draft["image_sha256"]:
                raise ValueError("旧草稿的图片与当前工作单不一致。")
            edited = {k for edit in previous.get("history",[]) for k in edit.get("fields",{})}
            # 新版不再展示的旧模板项如果曾由人修订，仍保留其值和原文。
            for old in previous.get("fields", []):
                key=old["key"]
                if key in edited and key not in values and key in previous["values"]:
                    fields.append(dict(old,reference_only=True,note="旧版表格中的人工复核项，随单保留。"))
                    values[key]=previous["values"][key]
            for key in edited & values.keys():
                values[key] = previous["values"][key]
            # 尚在旧窗口的提交必须重新加载，以免盖过新版识读或人工更正。
            draft.update(revision=previous["revision"]+1, profile=previous.get("profile"),
                         history=previous.get("history",[]))
        jobs.save_json(saved, draft)
        return draft


def operative(field):
    key=field["key"]
    if field.get("reference_only"):
        return False
    return not (key in {"style","size","back_neck_annotation","front_neck_split_stitch","body_density_text","rib_density_text"} or key.startswith("collar_")
                or key.endswith(("_start_instruction","_rib_slant","_split_cue","_twist")))


def form_fields(draft):
    return sorted(draft["fields"], key=lambda field: not operative(field))


def form_rows(draft):
    rows=[]
    for f in form_fields(draft):
        seen=[]
        for item in f.get("evidence",[]):
            if isinstance(item,dict) and item.get("text") and item["text"] not in seen:
                seen.append(item["text"])
        use="" if operative(f) else "随单记录"
        hint=" · ".join(filter(None,[use, f.get("status"), f.get("note") or f.get("hint")]))
        rows.append([f["label"],draft["values"][f["key"]]," ｜ ".join(seen),str(hint)])
    return rows


def entered_values(draft, rows):
    fields=form_fields(draft)
    if not isinstance(rows,list) or len(rows)!=len(fields):
        raise ValueError("复核表行数已变化，请重新载入本单草稿。")
    values=draft["values"].copy()
    for field,row in zip(fields, rows):
        if not isinstance(row,(list,tuple)) or len(row)<2 or row[0]!=field["label"]:
            raise ValueError("工艺项目与原稿顺序不一致，请重新载入本单草稿。")
        value="" if row[1] is None else str(row[1]).strip()
        if len(value)>2500:
            raise ValueError(f"{field['label']} 超出单项输入长度。")
        values[field["key"]]=value
    return values


def can_try_outline(draft):
    from shape_cxc import outline_candidate
    return draft.get("document_kind")=="three_piece" and outline_candidate(draft["values"])


def check_snapshot(job_id, revision, rows, profile, *, approving=False, fabric_mode="standard"):
    from shape_cxc import validate_shapes
    from shape_cad import profile_choices
    folder=jobs.job_directory(job_id)
    path=folder/"整片复核草稿.json"
    with jobs.locked(folder):
        draft=jobs.read_json(path)
        if draft["job_id"]!=job_id or draft["revision"]!=revision:
            raise ValueError("表格版本已变化，请点击「载入本单工艺」再复核。")
        values=entered_values(draft,rows)
        if profile and profile not in {key for _,key in profile_choices()}:
            raise ValueError("请选择工作台列出的试制机型。")
        if fabric_mode not in ("standard","outline"):
            raise ValueError("请选择本单可用的出样方式。")
        if fabric_mode=="outline" and not can_try_outline(draft):
            raise ValueError("本单不符合素组织三片轮廓的适用条件。")
        issues = list(draft.get("generation_blockers",[])) if fabric_mode=="standard" else []
        if not issues:
            from shape_cxc import profile_for_gauge
            matching = profile or profile_for_gauge(values.get("gauge_text"))
            if not profile:
                issues.append("请先核对衣身针号，在「恒强试制机型」选择对应的数字档。")
            if matching:
                issues.extend(validate_shapes(values,matching,mode=fabric_mode))
            else:
                issues.append("请在整片工艺表核实衣身针号。领贴、衫脚贴、袖脚贴的机号单独记录。")
        issues=list(dict.fromkeys(issues))
        if approving and issues:
            raise ValueError("工艺仍需复核。\n"+"\n".join(str(s) for s in issues))
        changed={k:{"原值":draft["values"][k],"现值":v} for k,v in values.items() if v!=draft["values"][k]}
        if changed or profile!=draft["profile"]:
            draft["history"].append({"time":now(),"fields":changed,"previous_profile":draft["profile"],"profile":profile})
            draft.update(values=values,profile=profile,revision=revision+1)
            jobs.save_json(path,draft)
        return draft,issues


def export_reviewed(job_id,revision,rows,profile,accept,mode,fabric_mode="standard"):
    from shape_cxc import write_shapes
    if accept is not True:
        raise ValueError("请先核对表格、试制机型和下方工艺范围，勾选确认后再生成。")
    if mode not in ("cxc","pds"):
        raise ValueError("整片复核支持生成 CXC 或调用恒强生成 PDS。")
    draft,_=check_snapshot(job_id,revision,rows,profile,approving=True,fabric_mode=fabric_mode)
    if jobs.sha(Path(draft["image"]))!=draft["image_sha256"]:
        raise ValueError("工作单原图已替换，请重新识读。")
    folder=jobs.job_directory(job_id)
    batch,meta=jobs.make_batch(folder,"reviewed_"+mode+("_outline" if fabric_mode=="outline" else ""))
    output_home=jobs.HERE/"出样"
    output_home.mkdir(exist_ok=True)
    target=Path(tempfile.mkdtemp(prefix="",dir=output_home))
    scope = ("素组织外轮廓试制。使用普通1×1起口和单边大身；保留前领轮廓。珠地循环、单扒收和真实起底须另制。"
             if fabric_mode=="outline" else "单边圆领前后片与袖片数字轮廓，含已映射的收放针。真实起底、扭叉、间纱和领口细节依提示复核。")
    snapshot={"确认时间":now(),"原图":draft["original_name"],"原图指纹":draft["image_sha256"],
              "草稿版本":draft["revision"],"机型":profile,"已确认数字试制范围":True,
              "字段":draft["values"],"原文及位置":draft["fields"],"修订历史":draft["history"],
              "出样方式":fabric_mode,"范围":scope}
    jobs.save_json(target/"本次确认工艺.json",snapshot)
    error=""
    completed_cxc=False
    tech=[]
    try:
        cxc=target/"CXC"
        cxc.mkdir()
        products=write_shapes(draft["values"],cxc,profile,mode=fabric_mode)
        if len(products)!=3 or {p["part"] for p in products}!={"front","back","sleeve"}:
            raise ValueError("本次衣片工艺不完整。")
        for p in products:
            path=Path(p["cxc_path"])
            if path.resolve().parent!=cxc.resolve() or not path.is_file():
                raise ValueError("生成的 CXC 与本次目录不匹配。")
            tech.append(f"{path.name}　开 {p['needles']} 针，罗纹 {p['turns']} 转")
        manifest=target/"三片工艺与试制范围.json"
        jobs.save_json(manifest,products)
        completed_cxc=True
        if mode=="pds":
            output=target/("PDS_素组织轮廓" if fabric_mode=="outline" else "PDS")
            command=[str(jobs.RUNNER),"-B","-X","utf8",str(jobs.HERE/"shape_cad.py"),
                     "--manifest",str(manifest),"--out",str(output),"--profile",profile,"--confirmed"]
            run=subprocess.run(command,cwd=jobs.HERE,capture_output=True,encoding="utf8",errors="replace",
                               creationflags=subprocess.CREATE_NO_WINDOW)
            if run.returncode:
                raise ValueError((run.stderr or run.stdout or "恒强展开未完成。").strip())
            result=jobs.read_json(output/"原生试制记录.json")
            if not result.get("completed") or len(result.get("files",[]))!=3 or len(list(output.glob("*.pds")))!=3:
                raise ValueError("恒强没有返回三份完整花样。")
            if any(not f.get("embedded_recipe_verified") for f in result["files"]):
                raise ValueError("PDS 的内嵌工艺没有全部通过校验。三份 CXC 可单独下载。")
            tech.append("恒强已为三片完成展开和针格回读。每份 PDS 的内嵌 F4 工艺已与本片 CXC 逐字节核对。")
    except Exception as exc:
        error=str(exc)
    (batch/"运行日志.txt").write_text("\n".join([*tech,*(["停止生成　"+error] if error else [])])+"\n",encoding="utf8")
    return jobs.finish_batch(batch,meta,not error,error,target,completed_cxc=completed_cxc),draft

