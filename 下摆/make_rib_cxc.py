"""用本目录内已核对的恒强三系统 1×1 矩形罗纹工艺单生成同结构 CXC。"""

import argparse
import hashlib
import os
from pathlib import Path
import struct
import tempfile


TEMPLATE = Path(__file__).with_name("TCXWW3033_M_180针17转.CXC")
TEMPLATE_SHA256 = "ecb20ddb88a0f077ad9c7326f4df70394410ad33b1162ae26caacaec113b54c5"
NEEDLES_OFFSET = 4
TURNS_OFFSET = 24


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--needles", required=True, type=int, help="起始针数，2 至 180 的偶数")
    parser.add_argument("--turns", required=True, type=int, help="罗纹转数，1 至 17 的整数")
    parser.add_argument("--output", required=True, type=Path, help="新工艺单的 .CXC 路径")
    args = parser.parse_args()
    if not 2 <= args.needles <= 180 or args.needles % 2:
        parser.error("起始针数须为 2 至 180 的偶数")
    if not 1 <= args.turns <= 17:
        parser.error("罗纹转数须为 1 至 17 的整数")
    if args.output.suffix.lower() != ".cxc":
        parser.error("输出文件扩展名须为 .CXC")

    try:
        original = TEMPLATE.read_bytes()
        if hashlib.sha256(original).hexdigest() != TEMPLATE_SHA256:
            parser.error("原生模板校验失败，请核对同目录中的原始 180 针 17 转 CXC")
        result = bytearray(original)
        struct.pack_into("<I", result, NEEDLES_OFFSET, args.needles)
        struct.pack_into("<f", result, TURNS_OFFSET, args.turns)
        # 在目标目录写完并回读后再发布。硬链接不会覆盖同名文件。
        with tempfile.TemporaryDirectory(dir=args.output.parent) as stage:
            pending = Path(stage) / "rib.cxc"
            pending.write_bytes(result)
            if pending.read_bytes() != result:
                raise OSError("写入后回读异常")
            os.link(pending, args.output)
    except FileExistsError:
        parser.exit(1, f"输出文件已存在，请使用新文件名：{args.output}\n")
    except OSError as exc:
        parser.exit(1, f"读取模板或创建工艺单失败：{exc}\n")
    print(f"{args.needles} 针，{args.turns} 转：{args.output.resolve()}")


if __name__ == "__main__":
    main()
