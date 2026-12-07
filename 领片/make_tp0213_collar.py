"""从 TP0213 M 领样版的针法和功能线，按工艺单建立 S/M/L 领片。

Windows，Python 3.11+，pywin32 和 Pillow。输出为待恒强编译的 PDS 源文件。
"""

import argparse
import hashlib
import io
import os
import struct
import tempfile
import zipfile
from itertools import accumulate
from pathlib import Path

import pythoncom
from PIL import Image


# 各段为两记号针之间的净针数，另有三枚记号针。
SIZES = {
    "S": ((93, 40, 93, 150), 1),
    "M": ((93, 40, 93, 150), 2),
    "L": ((97, 42, 97, 156), 3),
}
TEMPLATE_MEMBER = "25AWTP0213/制版程序/TP0213M领.pds"
TEMPLATE_SHA256 = "b297eb3020f3a518dfe774067dfa9ecbe765503cb18a63b92542cf3a39942638"
ROW_END = struct.pack("<i", -1)


def tag(label):
    return b"\xff\xfe\xff" + bytes([len(label)]) + label.encode("utf-16-le")


def read_contents(path):
    storage = pythoncom.StgOpenStorage(str(path), None, 0x20)
    stream = storage.OpenStream("Contents", None, 0x10, 0)
    return stream.Read(stream.Stat()[2])


def read_rows(data, pos):
    rows = {}
    while data[pos:pos + 4] != ROW_END:
        y, x, count = struct.unpack_from("<iii", data, pos)
        pos += 12
        if y in rows or not 0 <= y < 2048 or not 0 < count <= 2048:
            raise ValueError("针格数据超出本款模板范围")
        rows[y] = (x, data[pos:pos + count])
        pos += count
    return rows, pos + 4


def bitmap_start(data, view):
    return data.index(tag("BITMAP"), data.index(tag(view))) + len(tag("BITMAP"))


def expand_rows(rows, segments, size_marks):
    width = sum(segments) + 3
    # 行坐标为恒强绝对画布坐标；1989 行是尺码，1991/1992 行是领口定位。
    seam_indices = [total + i for i, total in enumerate(accumulate(segments[:3]))]
    result = {}
    for row, (x, original) in rows.items():
        if row in (1989, 1991, 1992):
            cells = bytearray([8]) * width
            if row == 1989:
                for i in range(size_marks):
                    cells[7 + i * 5] = 71
            else:
                for index in seam_indices:
                    cells[index] = 4
        elif len(original) <= 2:
            cells = original
        else:
            # 边缘缩进保留；1×1 的奇偶针相位从原行第一列起重复。
            period = original[:2]
            length = len(original) + width - 379
            if (period * ((len(original) + 1) // 2))[:len(original)] != original:
                raise ValueError(f"第 {row} 行不是适用的重复针法")
            cells = (period * ((length + 1) // 2))[:length]
        result[row] = (x, bytes(cells))
    return result


def serialize_rows(rows):
    parts = []
    for y, (x, cells) in rows.items():
        parts.extend((struct.pack("<iii", y, x, len(cells)), cells))
    return b"".join(parts) + ROW_END


def thumbnail(data, rows, width):
    height = max(rows) - min(rows) + 1
    palette_at = data.index(tag("PALETTE")) + len(tag("PALETTE")) + 4
    palette = data[palette_at:palette_at + 1024]
    pixels = bytearray(width * height * 3)
    for y, (x, row) in rows.items():
        off = ((y - min(rows)) * width + x - 1) * 3
        for cell in row:
            pixels[off:off + 3] = palette[4 * cell:4 * cell + 3]
            off += 3
    source = Image.frombytes("RGB", (width, height), bytes(pixels))
    preview = source.resize((180, max(1, int(180 * height / width))), Image.Resampling.BOX)
    buf = io.BytesIO()
    preview.convert("RGBA").save(buf, format="BMP")
    bmp = buf.getvalue()
    return struct.pack("<III", width, height, len(bmp)) + bmp


def replace_field(data, first, following, payload, after=0):
    start = data.index(tag(first), after) + len(tag(first))
    end = data.index(tag(following), start)
    return data[:start] + payload + data[end:]


def make_contents(template, size):
    if hashlib.sha256(template).hexdigest() != TEMPLATE_SHA256:
        raise ValueError("此工具适用于原包内指定的 TP0213M领.pds 版本")
    segments, marks = SIZES[size]
    start = bitmap_start(template, "VIEW_TYPE_KNIT")
    rows, end = read_rows(template, start)
    rows = expand_rows(rows, segments, marks)
    data = template[:start] + serialize_rows(rows) + template[end:]
    data = replace_field(data, "THUMB", "DOCDATA", thumbnail(data, rows, sum(segments) + 3))
    # 使用恒强未编译样版的空 PAT、空日志和旧输出缓存结构。
    view_start = data.index(tag("VIEW_TYPE_KNIT")) + len(tag("VIEW_TYPE_KNIT"))
    geometry = data[view_start:view_start + 28]
    data = replace_field(data, "VIEW_TYPE_PAT", "BMPDATA", geometry + tag("BITMAP") + ROW_END)
    data = replace_field(data, "COMPILEINFO", "COMPILESTITCH", struct.pack("<4I", 12, 0, 0, 0))
    data = replace_field(data, "OLDPDS", "YARNFILL", struct.pack("<I", 76) + bytes(76))
    action = data.index(tag("ACTION"))
    data = replace_field(data, "WORK", "DOCDATA",
                         struct.pack("<I", 1) + tag("PAGE") + tag("Work Parameters"), action)
    return data


def save_contents(path, contents):
    # Windows 文件重命名拒绝覆盖已存在的输出，包括并发创建的文件。
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        temp = Path(stage) / "collar.pds"
        storage = pythoncom.StgCreateDocfile(str(temp), 0x1012, 0)
        stream = storage.CreateStream("Contents", 0x1012, 0, 0)
        stream.Write(contents)
        stream.Commit(0)
        del stream
        storage.Commit(0)
        del storage
        if read_contents(temp) != contents:
            raise ValueError("写入后的 OLE Contents 回读不一致")
        os.rename(temp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="25AWTP0213.zip 路径")
    parser.add_argument("--size", choices=SIZES, required=True, help="目标尺码")
    parser.add_argument("--output", type=Path, required=True, help="新 PDS 文件路径")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".pds":
        parser.error("输出文件必须使用 .pds 扩展名")
    if args.output.exists():
        parser.error("输出文件已存在，请使用新文件名")
    with tempfile.TemporaryDirectory() as stage:
        template = Path(stage) / "template.pds"
        with zipfile.ZipFile(args.archive, metadata_encoding="gbk") as archive:
            template.write_bytes(archive.read(TEMPLATE_MEMBER))
        contents = make_contents(read_contents(template), args.size)
    save_contents(args.output, contents)
    segments, marks = SIZES[args.size]
    print(f"{args.size} 码 / {sum(segments) + 3} 针 / 尺码标记 {marks} / {args.output.resolve()}")


if __name__ == "__main__":
    main()
