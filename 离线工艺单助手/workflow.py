"""Offline review workflow and the validated H3 rectangular rib export."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fields import extract_fields

ROOT = Path(__file__).resolve().parent
PARTS = {
    "front": ("front_needles", "hem_turns", "hem_structure"),
    "back": ("back_needles", "hem_turns", "hem_structure"),
    "sleeve": ("sleeve_needles", "cuff_turns", "cuff_structure"),
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalized(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


@contextmanager
def database():
    folder = Path(os.environ.get("CIXING_REVIEW_HOME") or
                  Path(os.environ["LOCALAPPDATA"]) / "CiXingKnitOCR")
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "review.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS edits(
                    id INTEGER PRIMARY KEY, digest TEXT, field TEXT, value TEXT,
                    engine TEXT, source TEXT, previous TEXT, box TEXT, time TEXT);
                CREATE INDEX IF NOT EXISTS edits_by_sheet ON edits(digest, id);
                CREATE TABLE IF NOT EXISTS annotations(
                    id INTEGER PRIMARY KEY, digest TEXT, text TEXT, box TEXT, time TEXT);
                CREATE TABLE IF NOT EXISTS terms(
                    token TEXT, raw TEXT, meaning TEXT, scope TEXT, time TEXT,
                    PRIMARY KEY(token, scope));
            """)
            yield db
    finally:
        db.close()


def list_terms():
    with database() as db:
        return [tuple(row) for row in db.execute(
            "SELECT raw, meaning, scope FROM terms ORDER BY scope, raw")]


def add_term(raw, meaning, scope="通用"):
    raw, meaning, scope = raw.strip(), meaning.strip(), scope.strip() or "通用"
    if not raw or not meaning:
        raise ValueError("请同时填写原词和确认的工艺含义。")
    with database() as db:
        db.execute("""INSERT INTO terms VALUES(?, ?, ?, ?, ?)
                      ON CONFLICT(token,scope) DO UPDATE SET
                      raw=excluded.raw,meaning=excluded.meaning,time=excluded.time""",
                   (normalized(raw), raw, meaning, scope, now()))


def apply_terms(sheet):
    terms = list_terms()
    # 未收进字段表的工艺行也能复用词条，例如轮廓旁的套针批注。
    sheet["term_hits"] = []
    for line in sheet["ocr"]["lines"]:
        original = line["text"]
        evidence = normalized(original)
        for raw, meaning, scope in terms:
            token = normalized(raw)
            if scope != "通用" or not token:
                continue
            if token == evidence or (not token.isascii() and token in evidence):
                sheet["term_hits"].append({"raw": raw, "meaning": meaning, "source": original,
                                           "box": line.get("upright_box", line.get("box"))})
    for field in sheet["fields"]:
        evidence = normalized(field["source"])
        matches = []
        for raw, meaning, scope in terms:
            token = normalized(raw)
            if scope not in ("通用", field["label"], field["key"]):
                continue
            if not token or not evidence:
                continue
            # 数字和短拉丁串只整段匹配，避免把 18 命中 180。
            if token == evidence or (len(token) >= 2 and not token.isascii() and token in evidence):
                matches.append(f"{raw} → {meaning}")
        field["suggestion"] = "；".join(matches)


def load_sheet(path, engine):
    path = Path(path).resolve(strict=True)
    if engine == "rapid":
        from rapid_backend import recognize
    elif engine == "windows":
        from ocr_engine import recognize
    else:
        raise ValueError("请选择 RapidOCR 或 Windows OCR。")
    before = path.stat()
    with path.open("rb") as image_file:
        digest = hashlib.file_digest(image_file, "sha256").hexdigest()
    ocr = recognize(str(path))
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise ValueError("识别期间原图发生变化，请重新打开。")
    fields = extract_fields(ocr)
    sheet = {"path": str(path), "digest": digest, "ocr": ocr, "fields": fields, "annotations": []}
    keyed = {f["key"]: f for f in fields}
    for field in fields:
        field.update(reviewed=False, detected=field["value"])
    with database() as db:
        for row in db.execute("SELECT * FROM edits WHERE digest=? ORDER BY id", (digest,)):
            if row["field"] in keyed:
                keyed[row["field"]].update(value=row["value"], reviewed=True,
                                           reviewed_at=row["time"], verified_source=row["source"],
                                           verified_box=json.loads(row["box"]), verified_engine=row["engine"])
        for row in db.execute("SELECT * FROM annotations WHERE digest=? ORDER BY id", (digest,)):
            sheet["annotations"].append({"text": row["text"], "box": json.loads(row["box"]),
                                         "time": row["time"]})
    apply_terms(sheet)
    return sheet


def confirm_field(sheet, key, value):
    field = next(f for f in sheet["fields"] if f["key"] == key)
    value = value.strip()
    if not value:
        raise ValueError("请先填写确认值。无法判断的字段可保留为待核，或记入批注。")
    stamp = now()
    engine = sheet["ocr"]["engine"]
    with database() as db:
        db.execute("""INSERT INTO edits
                      (digest,field,value,engine,source,previous,box,time) VALUES(?,?,?,?,?,?,?,?)""",
                   (sheet["digest"], key, value, engine, field["source"], field["value"],
                    json.dumps(field["box"]), stamp))
    field.update(value=value, reviewed=True, reviewed_at=stamp, verified_source=field["source"],
                 verified_box=field["box"], verified_engine=engine)


def annotate(sheet, text, box=None):
    text = text.strip()
    if not text:
        raise ValueError("请填写批注。")
    if box is not None:
        x0, y0, x1, y1 = box
        if not (0 <= x0 < x1 <= sheet["ocr"]["upright_width"] and
                0 <= y0 < y1 <= sheet["ocr"]["upright_height"]):
            raise ValueError("批注区域应在原图范围内。")
    item = {"text": text, "box": box, "time": now()}
    with database() as db:
        db.execute("INSERT INTO annotations(digest,text,box,time) VALUES(?,?,?,?)",
                   (sheet["digest"], text, json.dumps(box), item["time"]))
    sheet["annotations"].append(item)


def export_review(sheet, path):
    target = Path(path)
    if target.suffix.lower() != ".json":
        raise ValueError("审核记录请保存为 .json。")
    with database() as db:
        edits = [dict(r) for r in db.execute(
            "SELECT field,value,engine,source,previous,box,time FROM edits WHERE digest=? ORDER BY id",
            (sheet["digest"],))]
    for record in edits:
        record["box"] = json.loads(record["box"])
    data = {**sheet, "schema_version": 1, "exported_at": now(), "edit_history": edits,
            "field_box_coordinates": "upright_pixels"}
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        pending = Path(stage) / "review.json"
        pending.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if target.exists():
            raise FileExistsError("文件已存在，请另取文件名。")
        os.link(pending, target)


def export_cxc(sheet, part, path, machine_confirmed=False):
    if not machine_confirmed:
        raise ValueError("请确认这次采用 H3 三系统、7 针、52 英寸、无起底板的矩形试片模板。")
    if part not in PARTS:
        raise ValueError("请选择前幅、后幅或袖。")
    fields = {f["key"]: f for f in sheet["fields"]}
    needles, turns, structure = PARTS[part]
    for key in ("gauge", needles, turns, structure):
        if not fields[key]["reviewed"]:
            raise ValueError(f"请先复核“{fields[key]['label']}”。")
    if normalized(fields["gauge"]["value"]) not in ("7", "7针", "7g"):
        raise ValueError("这份模板只验证了 7 针，请核对纸单机号。")
    shape = normalized(fields[structure]["value"]).replace("*", "×").replace("x", "×")
    if shape not in ("1×1", "1×1罗纹"):
        raise ValueError("当前模板仅支持 1×1 罗纹。")
    target = Path(path).resolve()
    tool = ROOT.parent / "下摆" / "make_rib_cxc.py"
    args = [sys.executable, "-X", "utf8", str(tool), "--needles", fields[needles]["value"],
            "--turns", fields[turns]["value"], "--output", str(target)]
    proc = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=30)
    if proc.returncode:
        raise ValueError((proc.stderr or proc.stdout).strip().splitlines()[-1])
    return str(target)

