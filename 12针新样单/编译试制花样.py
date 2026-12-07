"""在恒强 HQPDS16 的活动试制画板执行编译，逐行比对窗口与 PDS 中的编译报告。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import time

from win32con import WM_CLOSE
import pythoncom
import pywintypes
import win32event

import 恒强自动化 as ui
from 核验恒强PDS import inspect


COMPILE = 42809
FILE_SAVE = 57603
LIST_COUNT = 0x1004
MACHINE = {"针床英寸": 52, "针号": 12, "系统数": 3}


def board_matches(hwnd, pds):
    pid=ui.win32process.GetWindowThreadProcessId(hwnd)[1]
    return bool(ui.active_saved_board(hwnd,pid,pds))


def require_trial(data):
    if data["机器字段"] != MACHINE or not data["源织格"]["非零行"]:
        raise ValueError("需要有源织格的 H3 三系统、12 针、52 英寸试制画板。")


def displayed_path(short, full):
    # 本机列表的 MSAA 路径文字恰为 79 个字符，其他报告行必须完整。
    return full.startswith("路径: ") and len(full)>79 and len(short)==79 and short==full[:79]


def full_log(rows, pds, window=False):
    def value(label):
        matches = [m[1].strip() for row in rows
                   if (m := re.fullmatch(re.escape(label) + r"\s*[:：]\s*(.+)", row))]
        if len(matches) != 1:
            raise ValueError(f"编译报告缺少唯一的「{label}」。")
        return matches[0]
    paths=(pds,pds.with_suffix(""))
    path_value=value("路径")
    if Path(path_value) not in paths:
        visible="路径: "+path_value
        if not window or visible not in rows or not any(displayed_path(visible,"路径: "+str(path)) for path in paths):
            raise ValueError("编译报告中的路径与所指定的 PDS 不符。")
    if re.sub(r"\s", "", value("机器类型")) != "3系统12针52英寸":
        raise ValueError("编译报告中的机型与 H3(12) 52 英寸不符。")
    metrics = {label: int(value(label)) for label in ("机头总行数", "花样总行数", "花样宽度")}
    if min(metrics.values()) <= 0:
        raise ValueError("编译报告中的行数或宽度无效。")
    return {**metrics, "编译时间": value("编译时间")}


def hcd_info(path):
    payload = path.read_bytes()
    if (len(payload) < 120 or payload[:4] != b"PDSH" or
            struct.unpack_from("<I", payload, 4)[0] != len(payload) or
            payload[112:118] != "H3\0".encode("utf-16-le")):
        raise ValueError(f"本机 H3 的 HCD 标识、文件长度或机型字样尚未通过核对：{path}")
    return {"路径": str(path), "字节": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


def verify(pds, live_rows=None):
    saved = inspect(pds)
    require_trial(saved)
    rows = saved["已存编译信息"]
    metrics = full_log(rows, pds)
    method="读取已保存报告"
    if live_rows is not None:
        method="窗口报告与保存报告逐行一致"
        if live_rows!=rows:
            differences=[(short,full) for short,full in zip(live_rows,rows) if short!=full]
            if len(live_rows)!=len(rows) or len(differences)!=1 or not displayed_path(*differences[0]):
                raise ValueError("PDS 中的编译信息与本次窗口报告逐行不一致。")
            method=f"活动画板及已保存报告完整路径一致；窗口唯一路径行按其 79 字符显示核对，其他 {len(rows)-1} 行逐行一致"
    if saved["已存PAT非零行"] <= 0:
        raise ValueError("PDS 中未读到已编译的 PAT 花样行。")
    hcd = hcd_info(pds.with_suffix(".HCD"))
    if not saved["同名HCD"] or hcd["sha256"] != saved["同名HCD"]["sha256"]:
        raise ValueError("核对期间 HCD 发生变化。")
    flags = [line for line in rows if re.search("警告|错误|危险|失败|未回|超长", line)]
    return {"PDS": str(pds), "PDS_SHA256": saved["sha256"], "HCD": hcd,
            "核验方式": method,
            **metrics, "待制版师复核": flags, "完整编译报告": rows}


def modal(pid, title):
    matches = [h for h in ui.dialogs(pid) if ui.gui.GetWindowText(h).strip() == title
               and ui.gui.IsWindowEnabled(h)]
    if len(matches) > 1:
        raise RuntimeError(f"当前有多个「{title}」窗口。")
    return matches[0] if matches else None


def live_log(dialog):
    listing = ui.child_id(dialog, 3330)
    if not listing or ui.gui.GetClassName(listing) != "SysListView32":
        raise RuntimeError("报告的原生列表 3330 不可用。")
    count = ui.managed_message(listing, LIST_COUNT)
    if not 0 < count <= 65535:
        raise RuntimeError("报告的行数异常。")
    accessible = ui.accessible(listing)
    rows = []
    for i in range(1, count+1):
        # 原生列表的 accName 为编号，accDescription 为“信息: <本行>”。
        desc = accessible.Invoke(-5005, 0, pythoncom.DISPATCH_PROPERTYGET, True, i)
        value = re.fullmatch(r"\s*信息\s*[:：]\s*(.*)", desc or "", re.S)
        if not value:
            raise RuntimeError(f"无法读取报告第 {i} 行。")
        line=value[1]
        if len(line)==79 and line.startswith("路径: "):
            try:
                alternate=accessible.Invoke(-5004,0,pythoncom.DISPATCH_PROPERTYGET,True,i)
            except pythoncom.com_error:
                alternate=None
            if isinstance(alternate,str) and displayed_path(line,alternate):
                line=alternate
        rows.append(line)
    return rows


def compile_active(pds, hwnd):
    require_trial(inspect(pds))
    hcd = pds.with_suffix(".HCD")
    if os.path.lexists(hcd):
        raise FileExistsError(f"同名 HCD 已存在，可用 --verify-only 复查，或另存新的试制 PDS 后编译：{hcd}")
    targets = [row for row in ui.roots() if (not hwnd or row[0] == hwnd) and board_matches(row[0], pds)]
    if len(targets) != 1:
        raise ValueError("未找到活动画板路径与 --pds 完全一致的唯一恒强窗口。")
    main, pid, _, _ = targets[0]
    mutex = win32event.CreateMutex(None, False, f"Local\\HQPDS_CXC_Export_{pid}")
    if win32event.WaitForSingleObject(mutex, 0) not in (0, 128):
        mutex.Close()
        raise RuntimeError("另一适配器正在使用该恒强实例。")
    try:
        if (not ui.gui.IsWindowEnabled(main) or ui.check_machine(main) != {("3","12")} or
                not board_matches(main, pds) or os.path.lexists(hcd)):
            raise RuntimeError("活动画板、机型、目标 HCD 或模态窗口状态不符。")
        ui.post_menu(main, COMPILE)
        options = ui.wait_for(lambda: modal(pid, "编译选项"), "编译选项", pid, 20)
        button = ui.child_id(options, 1)
        if not button or not re.search("确定|確定|OK", ui.control_text(button), re.I):
            raise RuntimeError("编译选项的确定按钮不可用。")
        # 沿用现场的编译选项；不更改任何检测开关。
        ui.click(button)
        report = ui.wait_for(lambda: modal(pid, "编译信息"), "编译信息", pid, 300)
        rows = live_log(report)
        try:
            if not board_matches(main,pds):
                raise ValueError("报告出现时活动 MDI 画板与指定 PDS 不符。")
            full_log(rows, pds,window=True)
        except ValueError as exc:
            raise RuntimeError(str(exc) + "\n" + "\n".join(rows)) from exc
        ui.wait_for(lambda: hcd.is_file() and hcd.stat().st_size >= 120, "同名 HCD", pid, 20)
        hcd_info(hcd)
        cancel = ui.child_id(report, 2)
        if cancel and re.search("取消|关闭|關閉|Cancel|Close", ui.control_text(cancel), re.I):
            ui.click(cancel)
        else:
            ui.gui.PostMessage(report, WM_CLOSE, 0, 0)
        ui.wait_for(lambda: not modal(pid, "编译信息") and ui.gui.IsWindowEnabled(main),
                    "返回当前试制画板", pid, 15)
        if not board_matches(main, pds):
            raise RuntimeError("编译之后活动画板已改变，已停止保存。")
        ui.post_menu(main, FILE_SAVE)
        deadline = time.monotonic()+20
        while True:
            try:
                return verify(pds, rows)
            except (OSError, ValueError, RuntimeError, pywintypes.error):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.4)
    finally:
        win32event.ReleaseMutex(mutex)
        mutex.Close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pds", type=Path, required=True, help="已保存的本机试制 PDS 完整路径")
    parser.add_argument("--hwnd", type=lambda x: int(x,0), help="可选，锁定同一恒强主窗口的句柄")
    parser.add_argument("--verify-only", action="store_true", help="仅读取已保存的 PDS/HCD，不操作恒强窗口")
    args = parser.parse_args()
    try:
        path = args.pds.resolve(strict=True)
        if path.suffix.lower() != ".pds":
            raise ValueError("请指定 .pds 文件。")
        result = verify(path) if args.verify_only else compile_active(path, args.hwnd)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError, pywintypes.error) as exc:
        parser.exit(1, f"停止：{exc}\n")


if __name__ == "__main__":
    main()
