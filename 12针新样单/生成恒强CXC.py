"""从本次 12G/M 工艺单的识读 JSON 和恒强原生模板生成五份 F4 工艺文件。"""
import argparse
import hashlib
import json
import os
import struct
import tempfile
from pathlib import Path

# 本机 H3(12)、52 寸、无起底板，恒强 F4 原生另存的空白工艺。
TEMPLATE_SHA256 = "67d8e01f717a12dcf104ec3b63241d28eb8e2d869ffcda9d3201792847fa2eee"
PAPER_SHA256 = "9728374ced64b405d64c7546fe6d25819a2cbbc414e862bf2504aecf92bdaee3"
ROW = struct.Struct("<d4i")  # 每项依次为转、针、次、边、其他。
ROW_STRIDE = 128
BODY_START = 612
BODY_CAPACITY = 20
NECK_START = BODY_START + 2 * BODY_CAPACITY * ROW_STRIDE
NECK_CAPACITY = 12
EMPTY = (0, 0, 1, 0, 0)
PLAIN, COTTON, BIND, CENTER_HOLE = 0, 3, 4, 14


def ensure(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def total_turns(rows):
    return sum(turns * repeats for turns, needles, repeats, edge, mark in rows)


def side_change(rows):
    return sum(needles * repeats for turns, needles, repeats, edge, mark in rows)


def schedule(check, edges, first_turn=None, neck=False):
    steps = check["steps_per_side"]
    ensure(len(steps) == len(edges), "收／加针段数与支边定义不符")
    rows = []
    for index, (step, edge) in enumerate(zip(steps, edges)):
        sign = step["sign"]
        ensure(sign in ("-", "+"), "缺少明确的针数方向")
        needle = step["needles_each_time"] * (-1 if sign == "-" else 1)
        if neck:
            needle = -needle  # 恒强左领栏以正数收领，大身栏以负数收针。
        interval = step["interval"]
        repeats = step["repeats"]
        ensure(interval > 0 and repeats > 0, "工艺间隔和次数应为正")
        if index == 0 and first_turn is not None and first_turn != interval:
            rows.append((first_turn, needle, 1, edge, PLAIN))
            repeats -= 1
        if repeats:
            rows.append((interval, needle, repeats, edge, PLAIN))
    return rows


def encode(template, cast_on, left_top, right_top, center, body, neck, split_neck=False):
    buffer = bytearray(template)
    struct.pack_into("<4i", buffer, 4, cast_on, left_top, right_top, center)
    # A / B 两份原生模板仅改“面1支包”和“空转高度1转”，改变这两处字段。
    struct.pack_into("<i", buffer, 32, 0)
    struct.pack_into("<i", buffer, 176, 1)
    if neck:
        struct.pack_into("<i", buffer, 36, 3)  # 与实际套装前后片 PDS 内的原生圆领表一致。
        if split_neck:
            # F4同时选“V领使用一把纱嘴”和“分领”，整片先左领再右领。
            # 两份本机前后片另存对照的动作表不变，共同改变这两个32位选项。
            for offset in (476, 484):
                ensure(struct.unpack_from("<i", template, offset)[0] == 0, "模板分领选项与对照不同")
                struct.pack_into("<i", buffer, offset, 1)
    for start, capacity, rows in ((BODY_START, BODY_CAPACITY, body), (NECK_START, NECK_CAPACITY, neck)):
        ensure(len(rows) <= capacity, "超出模板的 F4 行数")
        for i, row in enumerate(rows):
            offset = start + i * ROW_STRIDE
            ensure(ROW.unpack_from(template, offset) == EMPTY, "模板内有既存动作")
            ROW.pack_into(buffer, offset, *row)
        readback = [ROW.unpack_from(buffer, start + i * ROW_STRIDE) for i in range(capacity)]
        ensure(readback == rows + [EMPTY] * (capacity - len(rows)), "工艺行回读不同")
    return bytes(buffer)


def body_shapes(name, piece, template, split_neck):
    cast = piece["cast_on"]["value"]
    total = piece["body_turns"]["value"]
    stages = piece["stage_table_bottom_to_top"]
    checks = {entry["name"]: entry for entry in piece["checks"]}
    reductions = checks["夹位双侧收针"]
    shoulder = checks["双肩停针分配"]
    collar = checks["领口中央向两侧分配"]
    front = name == "前片"
    first_turn = piece["turn_checks"]["夹位收针段"]["components"][0]
    rows = [(stages[0]["turns"], -reductions["each_side_bind"]["value"], 1, 0, BIND)]
    rows += schedule(reductions, [4] * len(reductions["steps_per_side"]), first_turn)
    ensure(total_turns(rows) == stages[0]["turns"] + stages[1]["turns"], "夹位段转数有差")
    width = cast + 2 * side_change(rows)
    ensure(width == reductions["observed"]["value"] == stages[2]["needles"], "夹位宽度有差")
    rows.append((stages[2]["turns"], 0, 1, 0, PLAIN))
    short = list(rows)
    if not front:
        short.append((stages[3]["turns"], 0, 1, 0, PLAIN))
    boundary = "开领前" if front else "停肩前"
    short_name = f"{name}_{cast}针_{total_turns(short)}转至{boundary}{width}针.CXC"
    result = {short_name: encode(template, cast, width // 2, width - width // 2, 0, short, [])}

    # 首次停肩在纸单直织段最后一转，另保留顶端“齐织1转”。
    holds = schedule(shoulder, [0, 0])
    interval, needle, repeats, edge, mark = holds[0]
    ensure(repeats > 1 and interval == 1, "首段停针与本单排法不符")
    rows.append((stages[3]["turns"], needle, 1, edge, COTTON))
    rows.append((interval, needle, repeats - 1, edge, mark))
    rows.extend(holds[1:])
    rows.append((1, 0, 1, 0, PLAIN))
    ensure(total_turns(rows) == total, "肩部齐织完成后的总转数有差")

    neck_rows = schedule(collar, [0] * len(collar["steps_per_side"]), neck=True)
    # 原图前领顶部标14转，后领顶部标齐织1转。领表独立与大身顶对齐。
    neck_rows.append((14 if front else 1, 0, 1, 0, PLAIN))
    neck_turns = total_turns(neck_rows)
    ensure(neck_turns == stages[-1]["turns"], "领深与阶段栏不同")
    if not front:
        seventh_hold = total_turns(rows[:-4]) + rows[-4][0] + 6
        ensure(total - neck_turns == seventh_hold, "后领未对齐第7次停肩")
    center = collar["start"]["value"]
    top = cast + 2 * side_change(rows)
    ensure(top == center + 2 * side_change(neck_rows) == stages[-1]["needles"], "肩和领针数不平")
    full_name = f"{name}_{cast}针_{total}转_肩领同步待核.CXC"
    result[full_name] = encode(template, cast, 0, 0, center, rows, neck_rows, split_neck)
    return result


def sleeve_shape(piece, template):
    cast = piece["cast_on"]["value"]
    total = piece["body_turns"]["value"]
    stages = piece["stage_table_bottom_to_top"]
    checks = {entry["name"]: entry for entry in piece["checks"]}
    cap = checks["袖山双侧收针"]
    turns = piece["turn_checks"]
    rows = schedule(checks["袖身双侧加针"], [0, 0], turns["袖身加针段"]["components"][0])
    ensure(total_turns(rows) == stages[0]["turns"], "袖身加针段转数有差")
    ensure(cast + 2 * side_change(rows) == stages[0]["needles"] == stages[1]["needles"], "袖宽有差")
    rows.append((stages[1]["turns"], -cap["each_side_bind"]["value"], 1, 0, BIND))
    rows.extend(schedule(cap, [4, 4, 4, 0], turns["袖山段"]["components"][0]))
    rows.append((turns["袖山段"]["components"][-1], 0, 1, 0, CENTER_HOLE))
    tip = cast + 2 * side_change(rows)
    ensure(total_turns(rows) == total and tip == stages[-1]["needles"] == cap["observed"]["value"],
           "袖顶转数或针数有差")
    filename = f"袖片_{cast}针_{total}转至袖山顶{tip}针.CXC"
    return {filename: encode(template, cast, tip // 2, tip - tip // 2, 0, rows, [])}


def generate(spec_path, template_path, output_dir, split_neck=True):
    template = Path(template_path).read_bytes()
    ensure(hashlib.sha256(template).hexdigest() == TEMPLATE_SHA256, "请选择本次恒强另存的 H3 12G 原生空模板")
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
    ensure(spec["source_sha256"] == PAPER_SHA256 and spec["header"]["gauge"]["value"] == 12,
           "这份生成器只实现已校对的这张 12G 工艺单")
    pieces = spec["pieces"]
    ensure(set(pieces) == {"前片", "后片", "袖片"}, "工艺单缺少前后片或袖片")
    planned = {}
    for name, piece in pieces.items():
        ensure(piece["edge_structure"]["value"] == "1×1" and piece["edge_turns"]["value"] == 33,
               f"{name} 罗纹与原生模板不一致")
        ensure(all(item.get("status") == "一致" for item in piece["checks"]), f"{name} 源针数有差")
        if name == "袖片":
            planned.update(sleeve_shape(piece, template))
        else:
            planned.update(body_shapes(name, piece, template, split_neck))
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in planned.items():
        path = directory / name
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError(f"已有不同内容的文件，请保留原件并选择新输出目录：{path}")
    paths = []
    for name, data in planned.items():
        path = directory / name
        if not path.exists():
            with tempfile.NamedTemporaryFile(delete=False, dir=directory) as tmp:
                temp_path = Path(tmp.name)
                try:
                    tmp.write(data)
                except BaseException:
                    tmp.close()
                    temp_path.unlink(missing_ok=True)
                    raise
            try:
                # 同目录硬链接保证已有同名文件在并发时也不会被覆盖。
                try:
                    os.link(temp_path, path)
                except FileExistsError:
                    pass
            finally:
                temp_path.unlink(missing_ok=True)
        ensure(path.read_bytes() == data, f"文件回读失败：{path}")
        paths.append(path)
    return paths


if __name__ == "__main__":
    argp = argparse.ArgumentParser(description=__doc__)
    argp.add_argument("--spec", required=True, type=Path)
    argp.add_argument("--template", required=True, type=Path)
    argp.add_argument("--out", required=True, type=Path)
    argp.add_argument("--neck-mode", choices=("single-split", "original"), default="single-split",
                      help="整前后片默认采用已试编的单嘴分领。original 可在新目录重建旧式并行领口以供对照。")
    args = argp.parse_args()
    for created in generate(args.spec, args.template, args.out, split_neck=args.neck_mode == "single-split"):
        print(created)
