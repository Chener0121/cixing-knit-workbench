"""用恒强 7G 下摆、熊图四色格图和原厂 HQ009 的四色局部提花组建立 PDS 试片。

Windows，Python 3.11+，pywin32 和 Pillow。生成后需在恒强中重新编译。
"""

import argparse
import io
import os
import shutil
import struct
import tempfile
from pathlib import Path

import pythoncom
from PIL import Image


HERE = Path(__file__).resolve().parent
CARRIERS = (5, 4, 3, 6)  # A 鲜绿、B 漂白、C 花藏兰、D 浅兰
IMAGE_PALETTE = ((56, 219, 0), (244, 247, 246), (7, 10, 13), (175, 201, 204))
ROW_END = struct.pack("<i", -1)


def tag(name):
    return b"\xff\xfe\xff" + bytes((len(name),)) + name.encode("utf-16-le")


def contents(path):
    # 可读取已在恒强中打开且允许共享读取的源文件。
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "input.pds"
        shutil.copyfile(path, copy)
        storage = pythoncom.StgOpenStorage(str(copy), None, 0x20)
        stream = storage.OpenStream("Contents", None, 0x10, 0)
        payload = stream.Read(stream.Stat()[2])
        del stream, storage
        return payload


def write_new(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
        temp = Path(scratch) / "swatch.pds"
        storage = pythoncom.StgCreateDocfile(str(temp), 0x1012, 0)
        stream = storage.CreateStream("Contents", 0x1012, 0, 0)
        stream.Write(data)
        stream.Commit(0)
        del stream
        storage.Commit(0)
        del storage
        if contents(temp) != data:
            raise ValueError("复合文档回读失败")
        os.rename(temp, path)  # Windows 不覆盖同名文件


def field(data, name, next_name, replacement, after=0):
    first = data.index(tag(name), after) + len(tag(name))
    last = data.index(tag(next_name), first)
    return data[:first] + replacement + data[last:]


def read_layer(data, name):
    view_at = data.index(tag("VIEW_TYPE_" + name))
    start = data.index(tag("BITMAP"), view_at) + len(tag("BITMAP"))
    pos = start
    rows = {}
    while data[pos:pos + 4] != ROW_END:
        y, x, size = struct.unpack_from("<iii", data, pos)
        if y in rows or not 0 <= y < 8192 or not 0 < size <= 8192:
            raise ValueError(f"不支持的 {name} 位图行")
        pos += 12
        rows[y] = (x, data[pos:pos + size])
        pos += size
    return rows, start, pos + 4


def write_layer(data, name, rows):
    _, start, end = read_layer(data, name)
    payload = bytearray()
    for y, (x, stitches) in sorted(rows.items()):
        payload.extend(struct.pack("<iii", y, x, len(stitches)))
        payload.extend(stitches)
    return data[:start] + payload + ROW_END + data[end:]


def section_group_three(data):
    # YSY 的前 128 字节属于全局设置，其后每一个纱嘴组占 1024 字节。
    start = data.index(tag("YSY")) + len(tag("YSY")) + 128 + 2 * 1024
    return start, data[start:start + 1024]


def chart_thumbnail(image, hem_knit):
    width, height = image.size
    finish_rows, transition_rows = 1, 4
    hem_top = finish_rows + height + transition_rows
    thumb = Image.new("RGB", (width, hem_top + len(hem_knit)), IMAGE_PALETTE[0])
    thumb.paste(image.convert("RGB"), (0, finish_rows))
    # 下摆缩略图按原生针法的前后床区分两种绿色作示意。
    for y, (_, row) in sorted(hem_knit.items()):
        for x, stitch in enumerate(row[:width]):
            thumb.putpixel((x, hem_top + y - min(hem_knit)),
                           (42, 146, 5) if stitch in (2, 9) else IMAGE_PALETTE[0])
    buf = io.BytesIO()
    thumb.convert("RGBA").save(buf, format="BMP")
    bmp = buf.getvalue()
    return struct.pack("<III", *thumb.size, len(bmp)) + bmp


def build(hem, example, image):
    if image.mode != "P" or image.size != (180, 107):
        raise ValueError("输入应为原尺寸 180×107 的四色索引格图")
    palette = image.getpalette()
    if tuple(tuple(palette[i:i + 3]) for i in range(0, 12, 3)) != IMAGE_PALETTE:
        raise ValueError("格图四个索引的颜色顺序与 A/B/C/D 不符")
    if set(image.getdata()) != {0, 1, 2, 3}:
        raise ValueError("格图应只使用 A/B/C/D 四色")
    machine = hem.index(tag("MACHINE")) + len(tag("MACHINE"))
    if struct.unpack_from("<II", hem, machine) != (512, 512) or struct.unpack_from("<I", hem, machine + 24)[0] != 7:
        raise ValueError("需要本款 512×512 画布、7 针下摆工程")
    knit, _, _ = read_layer(hem, "KNIT")
    control, _, _ = read_layer(hem, "FUNC_LINE")
    if set(knit) != set(range(463, 512)) or set(control) != set(knit) or knit[463][0] != 1 or len(knit[463][1]) != 180:
        raise ValueError("源工程应含本款 180 针、49 个原生下摆行")
    preview = chart_thumbnail(image, knit)
    for name in ("INTARSIA", "JACQUARD"):
        if read_layer(hem, name)[0]:
            raise ValueError("原下摆中意外含有图案层")

    # 原厂 HQ009 的四把纱嘴按组 3 使用，局部背台为 13。
    _, donor_group = section_group_three(example)
    donor_control = read_layer(example, "FUNC_LINE")[0][1596][1]
    donor_back = read_layer(example, "JACQUARD")[0][1596][1]
    if (list(filter(None, donor_group)) != [4, 4, 3, 3, 5, 5, 6, 6]
            or bytes((216, 141, 18, 3, 0, 217)) not in donor_control or set(donor_back) != {13}):
        raise ValueError("原厂 HQ009 对照版本不匹配")
    group_offset, _ = section_group_three(hem)
    result = hem[:group_offset] + donor_group + hem[group_offset + 1024:]

    # 7 针下摆成功编译的末行将 L222 第一个参数置为 1。
    # 将结束点从下摆顶端搬到新增花带顶端。方向字节由恒强重新计算。
    x, last_row = control[463]
    if x != 24 or last_row[107 - x:109 - x] != bytes((222, 1)):
        raise ValueError("请选已经在恒强编译、含 L222 结束点的最终下摆")
    yarn_control = last_row.index(217)
    plain = last_row[:yarn_control + 2]
    if plain[-2:] != bytes((217, CARRIERS[0])):
        raise ValueError("该下摆的主纱嘴不是样片使用的 5 号")
    control[463] = (x, plain)
    jac_control = plain[:plain.index(216)] + bytes((216, 141, 18, 3, 0, 217))
    end_row = bytearray(last_row)
    end_row[yarn_control + 4] = 0
    width, height = image.size
    # 原厂“1X1过单边”在罗纹后先做一行前/后有翻针动作的 1/2，
    # 再做三行全宽 1 号前床编织。防止直接进入局部提花时外侧后床仍挂圈。
    for y in range(459, 463):
        knit[y] = (1, bytes((1, 2)) * (width // 2) if y == 462 else bytes([1]) * width)
        control[y] = (x, plain)
    top = 459 - height
    carriers, backs = {}, {}
    # 用固定横向区域容纳熊，区域两侧按主纱单面织。
    left, _, right, _ = image.getbbox()
    for index in range(height):
        y = top + index
        pixel_row = bytes(image.crop((0, index, width, index + 1)).getdata())
        knit[y] = (1, bytes([1]) * width)  # 花样页 1 号表示前床编织
        if any(pixel_row):
            carriers[y] = (1, bytes(CARRIERS[p] for p in pixel_row))
            backs[y] = (1 + left, bytes([13]) * (right - left))
            control[y] = (x, jac_control)
        else:
            control[y] = (x, plain)
    if top in carriers:
        raise ValueError("格图顶行需要保留原稿的全绿收尾空间")
    # 用主纱最后再织一行全宽鲜绿，把 5 号纱嘴带回原侧。
    finish = top - 1
    knit[finish] = (1, bytes([1]) * width)
    control[finish] = (x, bytes(end_row))
    for name, rows in (("KNIT", knit), ("FUNC_LINE", control), ("INTARSIA", carriers), ("JACQUARD", backs)):
        result = write_layer(result, name, rows)

    # 清空旧下摆的 PAT 和编译摘要，采用恒强原生未编译状态。
    knit_geo = result.index(tag("VIEW_TYPE_KNIT")) + len(tag("VIEW_TYPE_KNIT"))
    result = field(result, "VIEW_TYPE_PAT", "BMPDATA",
                   result[knit_geo:knit_geo + 28] + tag("BITMAP") + ROW_END)
    result = field(result, "COMPILEINFO", "COMPILESTITCH", struct.pack("<4I", 12, 0, 0, 0))
    result = field(result, "OLDPDS", "YARNFILL", struct.pack("<I", 76) + bytes(76))
    result = field(result, "THUMB", "DOCDATA", preview)
    result = field(result, "WORK", "DOCDATA", struct.pack("<I", 1) + tag("PAGE") + tag("Work Parameters"),
                   result.index(tag("ACTION")))
    # 复核最终结束点及每一格的实际纱嘴，而不是用缩略图作验证。
    rebuilt = read_layer(result, "FUNC_LINE")[0]
    endings = [y for y, (x, row) in rebuilt.items() if row[107 - x:109 - x] == bytes((222, 1))]
    if endings != [finish]:
        raise ValueError("成品应仅在花带最上行设置一个结束点")
    selected = read_layer(result, "INTARSIA")[0]
    for i in range(height):
        actual = selected.get(top + i, (1, bytes([CARRIERS[0]]) * width))[1]
        expected = bytes(CARRIERS[p] for p in image.crop((0, i, width, i + 1)).getdata())
        if actual != expected:
            raise ValueError(f"第 {i + 1} 行配色回读不一致")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hem", type=Path, default=HERE.parent / "下摆" / "TCXWW3033_M_180针17转.pds")
    parser.add_argument("--chart", type=Path, default=HERE / "TCXWW3033_前片熊图_180x107.png")
    parser.add_argument("--example", type=Path, default=Path("E:/HENGQIANG/HQPDS16(x64)/pds_file/HQ009.pds"))
    parser.add_argument("--output", required=True, type=Path, help="新 PDS 文件路径")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".pds" or args.output.exists():
        parser.error("请使用尚未存在的 .pds 输出文件名")
    with Image.open(args.chart) as image:
        data = build(contents(args.hem), contents(args.example), image)
    write_new(args.output, data)
    print(f"已生成 {args.output.resolve()}。请用恒强重新编译。")


if __name__ == "__main__":
    main()
