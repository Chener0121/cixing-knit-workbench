"""只读检查恒强 PDS 的原始针格、CXC、L222 结束点及已有编译记录。"""
import argparse
import collections
import ctypes
import hashlib
import io
import json
import re
import struct
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def contents(raw):
    try:
        import olefile
    except ImportError:
        return windows_contents(raw)
    with olefile.OleFileIO(io.BytesIO(raw)) as compound:
        return compound.openstream("Contents").read()


def windows_contents(raw):
    """不需额外库，用 Windows 结构化存储在只读内存快照中打开 Contents。"""
    ole = ctypes.WinDLL("ole32")
    ptr = ctypes.c_void_p
    size = ctypes.c_size_t
    uint = ctypes.c_uint32
    integer = ctypes.c_int32
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def export(lib, name, result_type, argtypes):
        func = getattr(lib, name)
        func.restype = result_type
        func.argtypes = argtypes
        return func

    def method(obj, index, result_type, argtypes):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ptr))).contents
        return ctypes.WINFUNCTYPE(result_type, ptr, *argtypes)(table[index])

    def check(status, operation):
        if status < 0:
            raise OSError(f"{operation} 失败，HRESULT=0x{status & 0xffffffff:08x}")

    alloc = export(kernel, "GlobalAlloc", ptr, [uint, size])
    lock = export(kernel, "GlobalLock", ptr, [ptr])
    unlock = export(kernel, "GlobalUnlock", integer, [ptr])
    free = export(kernel, "GlobalFree", ptr, [ptr])
    make_bytes = export(ole, "CreateILockBytesOnHGlobal", integer, [ptr, integer, ctypes.POINTER(ptr)])
    open_store = export(ole, "StgOpenStorageOnILockBytes", integer,
                        [ptr, ptr, uint, ptr, uint, ctypes.POINTER(ptr)])
    handle = alloc(2, len(raw))
    if not handle:
        raise MemoryError("无法为 PDS 文件分配内存")
    lock_bytes, store, stream = ptr(), ptr(), ptr()
    try:
        address = lock(handle)
        if not address:
            raise OSError("GlobalLock 失败")
        ctypes.memmove(address, raw, len(raw))
        unlock(handle)
        check(make_bytes(handle, 1, ctypes.byref(lock_bytes)), "CreateILockBytesOnHGlobal")
        handle = None  # 锁字节对象释放时一并释放内存。
        check(open_store(lock_bytes, None, 0x20, None, 0, ctypes.byref(store)), "IStorage")
        open_stream = method(store, 4, integer,
                             [ctypes.c_wchar_p, ptr, uint, uint, ctypes.POINTER(ptr)])
        check(open_stream(store, "Contents", None, 0x10, 0, ctypes.byref(stream)), "OpenStream")
        read = method(stream, 3, integer, [ptr, uint, ctypes.POINTER(uint)])
        chunks = []
        block = ctypes.create_string_buffer(1024 * 1024)
        used = uint()
        while True:
            check(read(stream, block, len(block), ctypes.byref(used)), "IStream.Read")
            chunks.append(block.raw[:used.value])
            if used.value < len(block):
                break
        return b"".join(chunks)
    finally:
        for obj in (stream, store, lock_bytes):
            if obj:
                method(obj, 2, uint, [])(obj)
        if handle:
            free(handle)


def tag(name):
    return b"\xff\xfe\xff" + bytes([len(name)]) + name.encode("utf-16-le")


def field(data, name, start=0):
    return data.index(tag(name), start) + len(tag(name))


def grid(data, name):
    view = field(data, "VIEW_TYPE_" + name)
    width, height = struct.unpack_from("<ii", data, view)
    pos = field(data, "BITMAP", view)
    rows = {}
    while True:
        stored_y, = struct.unpack_from("<i", data, pos)
        if stored_y == -1:
            return width, height, rows
        y, x, n = struct.unpack_from("<3i", data, pos)
        pos += 12
        if not (0 <= y < height and 0 <= x and 0 < n <= width and x+n <= width and pos+n <= len(data)):
            raise ValueError(f"{name} 非法行记录 ({y}, {x}, {n}, {width}, {height})")
        board_y = height-y
        if board_y in rows:
            raise ValueError(f"{name} 重复记录 {board_y}")
        rows[board_y] = (x, data[pos:pos+n])
        pos += n


def nonzero_profile(rows):
    profile = []
    gaps = []
    plain = []
    palette = collections.Counter()
    cell_count = 0
    longest = 0
    for y, (x, cells) in sorted(rows.items()):
        nonzero = cells.strip(b"\0")
        if not nonzero:
            continue
        lt = x + len(cells) - len(cells.lstrip(b"\0"))
        rt = lt + len(nonzero) - 1
        occupied = len(cells) - cells.count(0)
        cell_count += occupied
        palette.update(cells)
        longest = max(longest, rt-lt+1)
        if profile and profile[-1][1] == y-1 and profile[-1][2:] == [lt, rt]:
            profile[-1][1] = y
        else:
            profile.append([y, y, lt, rt])
        internal = [[lt+m.start(), lt+m.end()-1] for m in re.finditer(b"\0{5,}", nonzero)]
        if internal:
            if gaps and gaps[-1][1] == y-1 and gaps[-1][2] == internal:
                gaps[-1][1] = y
            else:
                gaps.append([y, y, internal])
        if nonzero.count(1) == len(nonzero):
            if plain and plain[-1][1] == y-1 and plain[-1][2:] == [lt, rt]:
                plain[-1][1] = y
            else:
                plain.append([y, y, lt, rt])
    palette.pop(0, None)
    return {
        "非零行": sum(end-start+1 for start, end, left, right in profile),
        "非零格数": cell_count,
        "起末画板行": [profile[0][0], profile[-1][1]] if profile else [],
        "最大非零跨度": longest,
        "色码频数": dict(sorted(palette.items())),
        "轮廓_画板起行末行及存储左列右列": profile,
        "内部连续空5格以上_画板起末行及空列段": gaps,
        "连续全为1号色码的横行_画板起末行及左列右列": plain,
    }


def embedded(data, expected_dir):
    pos = field(data, "CXC")
    size, = struct.unpack_from("<I", data, pos)
    if not size:
        return {"字节": 0, "存在": False}
    packed = data[pos+4:pos+4+size]
    if len(packed) != size or size < 612:
        raise ValueError("内嵌 CXC 长度异常")
    cast_on, left, right, center, waste = struct.unpack_from("<5i", packed, 4)
    rib_raw, = struct.unpack_from("<I", packed, 24)
    rib_turns = rib_raw if rib_raw < 10000 else struct.unpack_from("<f", packed, 24)[0]
    body, right_body, neck, right_neck = struct.unpack_from("<4i", packed, 356)
    def rows(at, count):
        if count > 200 or count < 0 or at+count*128 > len(packed):
            raise ValueError("内嵌 CXC 表长异常")
        records = [list(struct.unpack_from("<d4i", packed, at+128*i)) for i in range(count)]
        return [row for row in records if row[0] or row[1] or row[4]]
    runs = rows(612, body)
    collar = rows(612+(body+right_body)*128, neck)
    flags = {i:struct.unpack_from("<i",packed,i)[0] for i in (28,32,36,176)}
    result = {
        "字节": size, "存在": True, "sha256": digest(packed),
        "开针": cast_on, "左肩留针": left, "右肩留针": right, "中央": center, "废纱转": waste,
        "罗纹转": rib_turns, "罗纹/排列/领型/空转_原始值": list(flags.values()),
        "左身": runs, "左领": collar,
        "左身总转": sum(r[0]*r[2] for r in runs),
        "左领总转": sum(r[0]*r[2] for r in collar),
    }
    if expected_dir:
        matches = []
        for candidate in expected_dir.glob("*.CXC"):
            if candidate.read_bytes() == packed:
                matches.append(candidate.name)
        result["逐字节匹配的外部CXC"] = matches
    return result


def log_entries(data):
    pos = field(data, "COMPILEINFO")
    end = data.index(tag("COMPILESTITCH"), pos)
    records = []
    section = data[pos:end]
    for match in re.finditer(b"\xff\xfe\xff", section):
        i = match.end()
        if i >= len(section):
            continue
        n = section[i]
        if n == 255:
            if i + 3 > len(section):
                continue
            n, = struct.unpack_from("<H", section, i+1)
            i += 2
        if i+1+2*n > len(section):
            continue
        text = section[i+1:i+1+2*n].decode("utf-16-le", errors="replace")
        if text and "\ufffd" not in text:
            records.append(text)
    return records


def inspect(path, cxc_dir=None):
    raw = path.read_bytes()
    data = contents(raw)
    width, height, source = grid(data, "KNIT")
    fw, fh, function = grid(data, "FUNC_LINE")
    pw, ph, pattern = grid(data, "PAT")
    source_profile = nonzero_profile(source)
    compiled_profile = nonzero_profile(pattern)
    ends = []
    for y, (x, row) in sorted(function.items()):
        i = 107-x  # 原生 L222 段标头位于 FUNC_LINE 字节列107，108为其值。
        if 0 <= i < len(row)-1 and row[i] == 222 and row[i+1]:
            ends.append({"画板行": y, "值": row[i+1]})
    end_on_last = bool(source_profile["起末画板行"] and
                       any(e["画板行"] == source_profile["起末画板行"][-1] and e["值"] == 1 for e in ends))
    log = log_entries(data)
    machine = struct.unpack_from("<18i", data, field(data, "MACHINE"))
    details = {"文件": str(path.resolve()), "sha256": digest(raw), "文件字节": len(raw),
               "机器字段": {"针床英寸": machine[5], "针号": machine[6], "系统数": machine[9]},
               "源画板": [width, height], "源织格": source_profile, "功能线已记录行": len(function),
               "L222非零值": ends, "末行结束点值1": end_on_last, "内嵌CXC": embedded(data, cxc_dir),
               "已存PAT_视图宽高": [pw,ph], "已存PAT非零行": compiled_profile["非零行"],
               "已存PAT非零格数": compiled_profile["非零格数"], "已存编译信息": log,
               "记录含错误或警告字样": [entry for entry in log if any(word in entry for word in
                                           ("错误", "警告", "危险", "未回", "失败"))]}
    hcd = path.with_suffix(".HCD")
    if hcd.exists():
        payload = hcd.read_bytes()
        details["同名HCD"] = {"字节":len(payload), "sha256":digest(payload)}
    else:
        details["同名HCD"] = None
    return details


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pds", type=Path, nargs="+")
    parser.add_argument("--cxc-dir", type=Path)
    parser.add_argument("--json", type=Path, help="报告输出；省略时输出到标准输出")
    opts = parser.parse_args()
    if opts.json and opts.json.suffix.lower() != ".json":
        parser.error("报告扩展名须为 .json")
    reports = [inspect(path, opts.cxc_dir) for path in opts.pds]
    output = json.dumps(reports, ensure_ascii=False, indent=2)
    if opts.json:
        opts.json.write_text(output+"\n", encoding="utf-8")
    else:
        print(output)
