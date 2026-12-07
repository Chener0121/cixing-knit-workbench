"""读写恒强 PDS 的 Contents/CXC 工艺段；保留其他逻辑数据和针格。"""
import ctypes
import hashlib
import math
import os
from pathlib import Path
import struct
import sys
import tempfile

import pythoncom

CAD_TOOLS = Path(__file__).resolve().parent.parent / "12针新样单"
if str(CAD_TOOLS) not in sys.path:
    sys.path.insert(0, str(CAD_TOOLS))
from 核验恒强PDS import contents, grid, tag


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _field(data):
    """厂商原生参考件中 CXC 前置 32 位长度，段后接两个保留 DWORD 和 FTA。"""
    marker = tag("CXC")
    if data.count(marker) != 1:
        raise ValueError("无法唯一定位 PDS 的工艺段")
    pos = data.index(marker) + len(marker)
    if pos + 4 > len(data):
        raise ValueError("PDS 的工艺段没有完整长度")
    size, = struct.unpack_from("<I", data, pos)
    end = pos + 4 + size
    if not data.startswith(bytes(8) + tag("FTA"), end):
        raise ValueError("PDS 工艺段长度或后续区段与原生格式不符")
    return pos, end


def embedded_recipe(pds_path):
    raw = contents(Path(pds_path).read_bytes())
    pos, end = _field(raw)
    return raw[pos + 4:end]


def _recipe_header(data):
    if len(data) < 612 or struct.unpack_from("<i", data)[0] != 10:
        raise ValueError("CXC 不属于已核验的恒强 F4 格式")
    needles, = struct.unpack_from("<i", data, 4)
    rib, = struct.unpack_from("<f", data, 24)
    counts = struct.unpack_from("<4i", data, 356)
    if not (0 < needles <= 10000 and math.isfinite(rib) and 0 <= rib <= 10000 and
            all(0 < n <= 200 for n in counts) and 612 + sum(counts)*128 <= len(data)):
        raise ValueError("CXC 开针、罗纹或动作栏长度异常")
    if not data.endswith(tag("") + bytes(4)):
        raise ValueError("CXC 末端与原生序列不一致")
    return {"needles":needles, "rib_turns":rib, "table_capacity":list(counts)}


def _inventory(storage, parts=()):
    result = {}
    for name, typ, size, *_ in storage.EnumElements():
        key = parts + (name,)
        if typ == 1:
            result[key] = (typ,)
            sub = storage.OpenStorage(name, None, 0x10)
            result.update(_inventory(sub, key))
        elif typ == 2:
            # Contents 的前后两段另作字节级比较。
            if key != ("Contents",):
                stream = storage.OpenStream(name, None, 0x10, 0)
                result[key] = (typ, size, _digest(stream.Read(size)))
        else:
            raise ValueError(f"未知的复合文档元素：{name}")
    return result


def _write_stream(path, data):
    # CoInitialize 会屏蔽 RPC_E_CHANGED_MODE。使用原生 HRESULT，只释放本次
    # 成功增加的引用，调用方已有的 STA（例如 MSAA 自动化）和 MTA 均保持原样。
    ole = ctypes.WinDLL("ole32")
    initialize = ole.CoInitializeEx
    initialize.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    initialize.restype = ctypes.c_int32
    release = ole.CoUninitialize
    release.argtypes = []
    release.restype = None
    status = initialize(None, 2)  # COINIT_APARTMENTTHREADED
    owns_reference = status in (0, 1)  # S_OK / S_FALSE
    if not owns_reference and (status & 0xffffffff) != 0x80010106:
        raise OSError(f"CoInitializeEx 失败，HRESULT=0x{status & 0xffffffff:08x}")
    storage = stream = stored = None
    try:
        storage = pythoncom.StgOpenStorage(str(path), None, 0x12)
        original_inventory = _inventory(storage)
        stream = storage.OpenStream("Contents", None, 0x12, 0)
        stream.SetSize(len(data))
        stream.Seek(0, 0)
        stream.Write(data)
        stream.Commit(0)
        stream = None
        storage.Commit(0)
        storage = None
        stored = pythoncom.StgOpenStorage(str(path), None, 0x20)
        if _inventory(stored) != original_inventory:
            raise OSError("PDS 的其他存储流回读不符")
    finally:
        stream = stored = storage = None
        if owns_reference:
            release()
    return len(original_inventory)


def _copy_with_recipe(snapshot, recipe, target):
    header = _recipe_header(recipe)
    before = contents(snapshot)
    pos, end = _field(before)
    existing = before[pos + 4:end]
    if existing and existing != recipe:
        raise ValueError("PDS 已有不同的工艺表，保留原内容")
    expected = before[:pos] + struct.pack("<I", len(recipe)) + recipe + before[end:]
    target.write_bytes(snapshot)
    other_streams = None
    if not existing:
        other_streams = _write_stream(target, expected)
    after_raw = target.read_bytes()
    after = contents(after_raw)
    if after != expected:
        raise OSError("PDS 工艺段及其前后原始数据回读不符")
    pos2, end2 = _field(after)
    if after[pos2+4:end2] != recipe:
        raise OSError("PDS 内嵌 CXC 与本批源工艺不一致")
    grids = {}
    for name in ("KNIT", "FUNC_LINE"):
        a, b = grid(before, name), grid(after, name)
        if a != b:
            raise OSError(f"{name} 回读不符")
        grids[name] = {"width":b[0], "height":b[1], "stored_rows":len(b[2])}
    return {**header, "changed":not bool(existing), "recipe_bytes":len(recipe),
            "cxc_sha256":_digest(recipe), "before_pds_sha256":_digest(snapshot),
            "pds_sha256":_digest(after_raw), "preserved_other_storage_entries":other_streams,
            "preserved_contents_prefix_bytes":pos, "preserved_contents_suffix_bytes":len(before)-end,
            "grids":grids}


def embed_recipe(source_pds, cxc_path, output_pds):
    """生成新的带工艺 PDS 副本，拒绝覆盖现有文件。"""
    source, recipe, output = map(lambda p: Path(p).resolve(), (source_pds, cxc_path, output_pds))
    if source.suffix.lower() != ".pds" or output.suffix.lower() != ".pds" or recipe.suffix.lower() != ".cxc":
        raise ValueError("请提供源 PDS、原始 CXC 和新 PDS 路径")
    if output.exists() or output == source:
        raise FileExistsError(f"请为修复副本指定新文件：{output}")
    if not output.parent.is_dir():
        raise FileNotFoundError(output.parent)
    with tempfile.TemporaryDirectory(dir=output.parent) as td:
        temp = Path(td) / "制作中.pds"
        report = _copy_with_recipe(source.read_bytes(), recipe.read_bytes(), temp)
        # Windows 的 rename 对已有目标报错，包含并发创建的文件。
        os.rename(temp, output)
    return report


def ensure_closed_export(pds_path, cxc_path):
    """仅供生成器在本批次已关闭的原生 PDS 上使用。已正确嵌入则保留原字节。"""
    target, recipe_file = Path(pds_path).resolve(), Path(cxc_path).resolve()
    if target.suffix.lower() != ".pds" or recipe_file.suffix.lower() != ".cxc":
        raise ValueError("本批出口须提供 PDS 与配套 CXC")
    # 允许替换，拒绝其他写者加入，保护读取快照至发布之间的源文件。
    import win32con
    import win32file
    handle = win32file.CreateFile(str(target), win32con.GENERIC_READ,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_DELETE, None,
                win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, None)
    try:
        source = target.read_bytes()
        with tempfile.TemporaryDirectory(dir=target.parent) as td:
            temp = Path(td) / "制作中.pds"
            report = _copy_with_recipe(source, recipe_file.read_bytes(), temp)
            if report["changed"]:
                if target.read_bytes() != source:
                    raise OSError("本批 PDS 在嵌入工艺前被更改，请核查批次")
                # NTFS 上 MoveFileEx 的替换操作要求先关闭目的文件的读句柄。
                # 调用方持有本批次的独占权；在最后一次比对完成后立即发布。
                handle.Close()
                handle = None
                os.replace(temp, target)
            return report
    finally:
        if handle is not None:
            handle.Close()
