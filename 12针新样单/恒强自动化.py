"""使用恒强 HQPDS16 的 12 针新画板加载 CXC 并另存 PDS，可从已保存画板启动新建向导。"""

import argparse
import ctypes
from ctypes import wintypes
from decimal import Decimal, InvalidOperation
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

import pythoncom
import pywintypes
import win32con
import win32event
import win32gui as gui
import win32process


# HQPDS16 本机公开菜单资源：HxPDS.exe 的 File / Flat Machine，
# HengJi.dll 的 Load CXC 菜单以及 Craft Bill 对话框。
CRAFT_BILL, SAVE_AS, LOAD_WITH_PARAMS = 42900, 57604, 42938
FILE_NEW = 57600
NEEDLES, TURNS, STRUCTURE, LOAD_BUTTON = 3155, 3149, 3143, 3172
OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
U = ctypes.WinDLL("user32", use_last_error=True)
K = ctypes.WinDLL("kernel32", use_last_error=True)
U.SendMessageTimeoutW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
U.SendMessageTimeoutW.restype = wintypes.LPARAM
K.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
K.OpenProcess.restype = wintypes.HANDLE
K.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
K.CloseHandle.argtypes = [wintypes.HANDLE]


def managed_message(hwnd, msg, wparam=0, lparam=0):
    result = ctypes.c_size_t()
    if not U.SendMessageTimeoutW(hwnd, msg, wparam, lparam, 2, 1200, ctypes.byref(result)):
        raise RuntimeError(f"控件 0x{hwnd:X} 未响应，已停止。")
    return result.value


def control_text(hwnd):
    buf = ctypes.create_unicode_buffer(2048)
    managed_message(hwnd, win32con.WM_GETTEXT, len(buf), ctypes.addressof(buf))
    return buf.value


def process_exe(pid):
    handle = K.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(2048)
        n = wintypes.DWORD(len(buf))
        return buf.value if K.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(n)) else ""
    finally:
        K.CloseHandle(handle)


def windows(parent=None):
    result = []
    def collect(hwnd, _):
        result.append(hwnd)
        return True
    if parent is None:
        gui.EnumWindows(collect, None)
    else:
        gui.EnumChildWindows(parent, collect, None)
    return result


def roots():
    candidates = []
    for hwnd in windows():
        title = gui.GetWindowText(hwnd)
        if not title.lower().startswith("hqpds") or not gui.IsWindowVisible(hwnd) or gui.GetWindow(hwnd, win32con.GW_OWNER):
            continue
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        exe = process_exe(pid)
        if Path(exe).name.lower() == "hxpds.exe":
            candidates.append((hwnd,pid,title,exe))
    return candidates


def dialogs(pid):
    return [h for h in windows() if gui.IsWindowVisible(h) and gui.GetClassName(h)=="#32770"
            and win32process.GetWindowThreadProcessId(h)[1]==pid]


def describe(pid):
    lines = []
    for dlg in dialogs(pid):
        labels = []
        for h in windows(dlg):
            if gui.IsWindowVisible(h) and gui.GetClassName(h) in ("Button","Static"):
                txt = control_text(h).strip()
                if txt: labels.append(txt[:100])
        lines.append(gui.GetWindowText(dlg)+" ["+" / ".join(labels[:12])+"]")
    return "；".join(lines) or "当前无标准对话框"


def wait_for(check, what, pid, timeout=12):
    deadline = time.monotonic()+timeout
    while time.monotonic()<deadline:
        found = check()
        if found:
            return found
        time.sleep(.12)
    raise RuntimeError(f"等候「{what}」超时。{describe(pid)}")


def child_id(parent, cid):
    for h in windows(parent):
        if gui.GetDlgCtrlID(h)==cid and gui.IsWindowVisible(h):
            return h
    return None


def wrap_accessible(ptr):
    try:
        return pythoncom.ObjectFromAddress(ptr.value,pythoncom.IID_IDispatch)
    finally:
        vtable=ctypes.cast(ptr,ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong,ctypes.c_void_p)(vtable[2])(ptr)


def accessible(hwnd):
    oleacc=ctypes.OleDLL("oleacc")
    iid=(ctypes.c_ubyte*16).from_buffer_copy(uuid.UUID("618736e0-3c3d-11cf-810c-00aa00389b71").bytes_le)
    ptr=ctypes.c_void_p()
    oleacc.AccessibleObjectFromWindow.argtypes=[wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p)]
    hr=oleacc.AccessibleObjectFromWindow(hwnd,0xfffffffc,ctypes.byref(iid),ctypes.byref(ptr))
    if hr!=0 or not ptr: raise RuntimeError("控件未提供 MSAA 可访问对象。")
    return wrap_accessible(ptr)


def status_accessibility(hwnd):
    """微软 MSAA 的状态栏各分栏名称与值。仅读取公开的 IAccessible 属性。"""
    obj=accessible(hwnd)
    count=obj.Invoke(-5001,0,pythoncom.DISPATCH_PROPERTYGET,True)
    texts=[]
    for child in range(min(256,count)+1):
        for prop in (-5003,-5004):
            try:
                value=obj.Invoke(prop,0,pythoncom.DISPATCH_PROPERTYGET,True,child)
                if isinstance(value,str) and value: texts.append(value)
            except pythoncom.com_error:
                continue
    return texts


def check_machine(hwnd):
    gauge_pattern=r"(?i)(?<![A-Z0-9])H(\d+)\s*[（(]\s*(\d+(?:\.\d+)?)\s*[)）]"
    lines=[]
    for h in windows(hwnd):
        if gui.IsWindowVisible(h) and "status" in gui.GetClassName(h).lower():
            lines.append(control_text(h))
            lines.extend(control_text(k) for k in windows(h) if gui.IsWindowVisible(k))
            try:
                lines.extend(status_accessibility(h))
            except (OSError,RuntimeError,pythoncom.com_error):
                pass
    gauges=set(re.findall(gauge_pattern," ".join(lines)))
    if gauges: return gauges
    # 某些主题使用自绘状态栏，通过其 UI Automation 元素读取可访问文本。
    cmd = r"""
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
    $a = [Windows.Automation.AutomationElement]
    $s = [Windows.Automation.TreeScope]::Descendants
    $r = $a::FromHandle([IntPtr]::new([long]$env:CIXING_UI_WINDOW))
    $type = [Windows.Automation.ControlType]::StatusBar
    $condition = [Windows.Automation.PropertyCondition]::new($a::ControlTypeProperty,$type)
    foreach ($bar in $r.FindAll($s,$condition)) {
      $bar.Current.Name
      foreach ($leaf in $bar.FindAll($s,[Windows.Automation.Condition]::TrueCondition)) {
        $leaf.Current.Name
        $value = $null
        if ($leaf.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$value)) {
          $value.Current.Value
        }
      }
    }
    """
    exe=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    completed=subprocess.run([str(exe),"-NoProfile","-NonInteractive","-Command",cmd],
        capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,
        env={**os.environ,"CIXING_UI_WINDOW":str(hwnd)},timeout=12)
    lines=completed.stdout.decode("utf-8-sig",errors="replace").splitlines()
    return set(re.findall(gauge_pattern," ".join(lines)))


def post_menu(hwnd, cid):
    if not gui.IsWindow(hwnd) or not gui.IsWindowEnabled(hwnd):
        raise RuntimeError("目标窗口已关闭或被模态窗口阻挡。")
    gui.PostMessage(hwnd,win32con.WM_COMMAND,cid,0)


def click(hwnd):
    if not hwnd or not gui.IsWindowEnabled(hwnd) or gui.GetClassName(hwnd)!="Button":
        raise RuntimeError("预期的标准按钮不可用。")
    gui.PostMessage(hwnd,win32con.BM_CLICK,0,0)


def find_craft(pid):
    for d in dialogs(pid):
        if re.search(r"工[艺藝][单單]|Craft Bill",gui.GetWindowText(d),re.I):
            if all(child_id(d,c) for c in (NEEDLES,TURNS,STRUCTURE,LOAD_BUTTON)):
                return d
    return None


def physical_coordinates():
    # 批处理直接导入本模块；在调用 GUI 的线程统一采用物理屏幕坐标。
    # MSAA AccessibleObjectFromPoint 与 MFC 弹出菜单使用物理坐标。
    try:
        set_context=U.SetThreadDpiAwarenessContext
        set_context.argtypes=[ctypes.c_void_p]
        set_context.restype=ctypes.c_void_p
        if not set_context(ctypes.c_void_p(-4)):
            raise ctypes.WinError(ctypes.get_last_error())
    except AttributeError:
        U.SetProcessDPIAware()


def load_popup(craft,pid):
    # MFC 的加载菜单是工艺单所属的弹出窗口，通常不会设置系统菜单活动标志。
    for hwnd in windows():
        if (not gui.IsWindowVisible(hwnd) or gui.GetWindow(hwnd,win32con.GW_OWNER)!=craft or
                win32process.GetWindowThreadProcessId(hwnd)[1]!=pid):
            continue
        try:
            obj=accessible(hwnd)
            name=lambda item: obj.Invoke(-5003,0,pythoncom.DISPATCH_PROPERTYGET,True,item)
            if str(name(2)).replace("&","").strip() in ("同时加载参数","同時載入參數","Load By Parameters"):
                return hwnd
        except (OSError,RuntimeError,pythoncom.com_error):
            continue
    return None


def directed_load_item(craft,pid):
    """从所属菜单工具栏读命名子项的真实矩形，后台和最小化实例同样适用。"""
    popup=load_popup(craft,pid)
    if not popup: return None
    bars=[w for w in windows(popup) if gui.GetClassName(w).startswith("BCGPToolBar:")
          and gui.IsWindowVisible(w) and win32process.GetWindowThreadProcessId(w)[1]==pid]
    for bar in bars:
        acc=accessible(bar)
        item=2
        name=acc.Invoke(-5003,0,pythoncom.DISPATCH_PROPERTYGET,True,item)
        if str(name).replace("&","").strip() not in ("同时加载参数","同時載入參數","Load By Parameters"):
            continue
        role=acc.Invoke(-5006,0,pythoncom.DISPATCH_PROPERTYGET,True,item)
        state=acc.Invoke(-5007,0,pythoncom.DISPATCH_PROPERTYGET,True,item)
        if role!=12 or state&1:
            raise RuntimeError("恒强“同时加载参数”菜单项已禁用或角色不符。")
        # IAccessible.accLocation 返回物理屏幕矩形。MFC 顶层菜单只提供项名，
        # 它的 BCGPToolBar 子窗口才实现该项的 accLocation。
        ref_long=(pythoncom.VT_BYREF|pythoncom.VT_I4,2)
        left,top,width,height=acc.InvokeTypes(-5015,0,pythoncom.DISPATCH_METHOD,
            (pythoncom.VT_VOID,0),(ref_long,ref_long,ref_long,ref_long,(pythoncom.VT_VARIANT,1)),
            None,None,None,None,item)
        point=(left+width//2,top+height//2)
        x0,y0,x1,y1=gui.GetWindowRect(bar)
        if width<=0 or height<=0 or not (x0<=point[0]<x1 and y0<=point[1]<y1):
            raise RuntimeError("恒强加载项未返回所属工具栏内的有效位置。")
        return bar,point
    return None


def filename_edit(dlg):
    # Win32 OPENFILENAME: cmb13 成为文件名输入容器，或 edt1 为文件名编辑控件。
    for ident in (1148,1152):
        host=child_id(dlg,ident)
        if host:
            if gui.GetClassName(host)=="Edit": return host
            edits=[k for k in windows(host) if gui.GetClassName(k)=="Edit" and gui.IsWindowVisible(k)]
            if len(edits)==1: return edits[0]
    if re.search(r"另存[为為]|Save As",gui.GetWindowText(dlg),re.I):
        # Win10/11 原生 IFileSaveDialog 的文件名项；已在本机恒强的 PDS 另存为中确认。
        edits=[k for k in windows(dlg) if gui.GetClassName(k)=="Edit" and gui.IsWindowVisible(k) and gui.GetDlgCtrlID(k)==1001]
        if len(edits)==1: return edits[0]
    return None


def file_dialog(pid, mode, excluded):
    legend = r"另存[为為]|Save As" if mode=="save" else r"打开|打開|载入|加载|載入|載入工藝|Open|Load"
    for d in dialogs(pid):
        if d not in excluded and re.search(legend,gui.GetWindowText(d),re.I) and filename_edit(d):
            if child_id(d,1):
                return d
    return None


def enter_path(dlg, path):
    edit=filename_edit(dlg)
    buf=ctypes.create_unicode_buffer(str(path))
    managed_message(edit,win32con.WM_SETTEXT,0,ctypes.addressof(buf))
    if control_text(edit)!=str(path):
        raise RuntimeError("文件对话框中的路径与目标不一致。")
    # 旧的文件选择框中 Shell 的子控件也可使用 IDOK，仅定位真实确认按钮。
    confirm=[w for w in windows(dlg) if gui.GetDlgCtrlID(w)==1 and
             gui.GetClassName(w)=="Button" and gui.IsWindowVisible(w)]
    if len(confirm)!=1:
        raise RuntimeError("文件窗口未提供唯一的确认按钮。")
    click(confirm[0])


def menu_point(craft, pid):
    """自绘菜单可能不提供 HMENU；只采用 MSAA 整项名称可核实的点。"""
    x0,y0,x1,y1=gui.GetWindowRect(child_id(craft,LOAD_BUTTON))
    ole=ctypes.OleDLL("oleacc")
    class Variant(ctypes.Structure):
        _fields_=[("vt",ctypes.c_ushort),("reserved",ctypes.c_ushort*3),
                  ("data",ctypes.c_ubyte*(16 if ctypes.sizeof(ctypes.c_void_p)==8 else 8))]
    get=ole.AccessibleObjectFromPoint
    get.argtypes=[wintypes.POINT,ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(Variant)]
    for x in (x0+45,x0+18,x0+92):
        for y in [*(y1+i for i in range(8,100,5)),*(y0-i for i in range(8,300,6))]:
            hwnd=gui.WindowFromPoint((x,y))
            if not hwnd or win32process.GetWindowThreadProcessId(hwnd)[1]!=pid:
                continue
            ptr,child=ctypes.c_void_p(),Variant()
            try:
                get(wintypes.POINT(x,y),ctypes.byref(ptr),ctypes.byref(child))
                if not ptr: continue
                obj=wrap_accessible(ptr)
                if child.vt!=3: continue   # VT_I4，CHILDID_SELF 或 MSAA 子项号。
                ident=int.from_bytes(bytes(child.data[:4]),"little",signed=True)
                label=obj.Invoke(-5003,0,pythoncom.DISPATCH_PROPERTYGET,True,ident)
                if label and re.match(r"^(同时加载参数|同時載入參數|Load By Parameters)",str(label).replace("&","").strip(),re.I):
                    return (hwnd,(x,y))
            except (OSError,pythoncom.com_error):
                continue
    return None


class GuiThreadInfo(ctypes.Structure):
    _fields_=[("size",wintypes.DWORD),("flags",wintypes.DWORD),
              *[(k,wintypes.HWND) for k in ("active","focus","capture","menu_owner","move","caret")],
              ("caret_rect",wintypes.RECT)]


def native_menu_active(craft, pid):
    foreground=gui.GetForegroundWindow()
    if not foreground or win32process.GetWindowThreadProcessId(foreground)[1]!=pid: return False
    data=GuiThreadInfo()
    data.size=ctypes.sizeof(data)
    tid=win32process.GetWindowThreadProcessId(craft)[0]
    if not U.GetGUIThreadInfo(tid,ctypes.byref(data)): return False
    owner=data.menu_owner
    return bool(data.flags & (4|16) and owner and (owner==craft or gui.IsChild(craft,owner)))


def choose_second(craft,pid):
    # 现场“加载”菜单第一项仅工艺，第二项同时加载参数。只向所属菜单发键。
    if not native_menu_active(craft,pid): raise RuntimeError("加载菜单焦点已改变。")
    for vk in (win32con.VK_HOME,win32con.VK_DOWN,win32con.VK_RETURN):
        if not native_menu_active(craft,pid): raise RuntimeError("加载菜单意外关闭。")
        gui.PostMessage(craft,win32con.WM_KEYDOWN,vk,1)
        gui.PostMessage(craft,win32con.WM_KEYUP,vk,0xc0000001)
        time.sleep(.08)


def click_menu_point(hwnd, point):
    x,y=gui.ScreenToClient(hwnd,point)
    lp=(x&65535)|((y&65535)<<16)
    for msg,wp in ((win32con.WM_MOUSEMOVE,0),(win32con.WM_LBUTTONDOWN,1),(win32con.WM_LBUTTONUP,0)):
        gui.PostMessage(hwnd,msg,wp,lp)


def open_cxc_dialog(craft, pid):
    physical_coordinates()
    opened=file_dialog(pid,"open",{craft})
    if opened: return opened
    if not load_popup(craft,pid) and not native_menu_active(craft,pid):
        click(child_id(craft,LOAD_BUTTON))
    time.sleep(.25)
    def popup_or_file():
        opened=file_dialog(pid,"open",{craft})
        if opened: return ("file",opened)
        item=directed_load_item(craft,pid)
        if item: return ("item",item)
        for h in windows():
            if (gui.IsWindowVisible(h) and gui.GetClassName(h)=="#32768"
                    and win32process.GetWindowThreadProcessId(h)[1]==pid):
                menu=managed_message(h,0x01E1)  # MN_GETHMENU: 标准弹出菜单的 HMENU
                for idx in range(gui.GetMenuItemCount(menu)):
                    if gui.GetMenuItemID(menu,idx)==LOAD_WITH_PARAMS: return ("menu",(h,menu,idx))
        found=menu_point(craft,pid)
        if found: return ("item",found)
        if native_menu_active(craft,pid): return ("keyboard",None)
        return None
    kind,found=wait_for(popup_or_file,"加载菜单或工艺单文件窗口",pid)
    if kind=="file": return found
    if kind=="keyboard":
        choose_second(craft,pid)
    elif kind=="item":
        click_menu_point(*found)
    else:
        popup,menu,idx=found
        rect=wintypes.RECT()
        U.GetMenuItemRect.argtypes=[wintypes.HWND,wintypes.HMENU,wintypes.UINT,ctypes.POINTER(wintypes.RECT)]
        if not U.GetMenuItemRect(0,menu,idx,ctypes.byref(rect)):
            raise RuntimeError("无法定位“同时加载参数”菜单项。")
        click_menu_point(popup,((rect.left+rect.right)//2,(rect.top+rect.bottom)//2))
    return wait_for(lambda:file_dialog(pid,"open",{craft}),"读取 CXC 文件窗口",pid)


def numeric_field(dlg,cid):
    try: return Decimal(control_text(child_id(dlg,cid)).strip())
    except InvalidOperation: return None


def select_h3(listview):
    """在真实机型列表中选定 H3，再检查原生 SelectionItem 状态。"""
    try:
        obj=accessible(listview)
        count=obj.Invoke(-5001,0,pythoncom.DISPATCH_PROPERTYGET,True)
        ids=[]
        for i in range(1,count+1):
            try:
                if obj.Invoke(-5003,0,pythoncom.DISPATCH_PROPERTYGET,True,i)=="H3": ids.append(i)
            except pythoncom.com_error:
                continue
        if len(ids)==1:
            item=ids[0]
            get_selected=lambda: managed_message(listview,0x100c,-1,2)+1  # LVM_GETNEXTITEM/LVNI_SELECTED
            if get_selected()!=item:
                obj.Invoke(-5014,0,pythoncom.DISPATCH_METHOD,False,3,item)  # accSelect：选中并聚焦
            if get_selected()==item:
                return
    except (OSError,RuntimeError,pythoncom.com_error):
        pass
    cmd=r"""
    $ErrorActionPreference='Stop'
    [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
    Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
    $a=[Windows.Automation.AutomationElement]
    $list=$a::FromHandle([IntPtr]::new([long]$env:CIXING_UI_WINDOW))
    $cond=[Windows.Automation.PropertyCondition]::new($a::ControlTypeProperty,[Windows.Automation.ControlType]::ListItem)
    $rows=$list.FindAll([Windows.Automation.TreeScope]::Descendants,$cond)
    $h3=@($rows | Where-Object { $_.Current.Name.Trim() -match '^H3$' })
    if($h3.Count -ne 1) { throw ('H3 列表匹配数为 '+$h3.Count+'。列表：'+(($rows | ForEach-Object {$_.Current.Name}) -join ', ')) }
    $select=$h3[0].GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern)
    if(-not $select.Current.IsSelected) { $select.Select() }
    if(-not $select.Current.IsSelected) { throw '选择 H3 后复核失败' }
    'H3'
    """
    exe=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    result=subprocess.run([str(exe),"-NoProfile","-NonInteractive","-Command",cmd],capture_output=True,
        env={**os.environ,"CIXING_UI_WINDOW":str(listview)},creationflags=subprocess.CREATE_NO_WINDOW,timeout=12)
    if result.returncode or result.stdout.decode("utf-8-sig",errors="replace").strip()!="H3":
        raise RuntimeError("机型列表未能核定 H3。"+result.stderr.decode("utf-8-sig",errors="replace")[:850])


def set_verified_edit(dlg, cid, wanted):
    h=child_id(dlg,cid)
    if not h or gui.GetClassName(h)!="Edit": raise RuntimeError(f"未找到编辑框 {cid}。")
    if numeric_field(dlg,cid)==wanted: return
    if not gui.IsWindowEnabled(h):
        raise RuntimeError(f"字段 {cid} 当前是 {control_text(h)}，且已禁用。")
    buf=ctypes.create_unicode_buffer(str(wanted))
    managed_message(h,win32con.WM_SETTEXT,0,ctypes.addressof(buf))
    if numeric_field(dlg,cid)!=wanted: raise RuntimeError(f"字段 {cid} 写入 {wanted} 后回读不一致。")


def blank(title):
    return re.fullmatch(r".+?\s*[-–—]\s*\[(HQ-PDS\d+|无标题(?:\s*\d+)?|無標題(?:\s*\d+)?|Untitled(?:\s*\d+)?)\]",title,re.I)


def same_blank_title(first, second):
    a, b = blank(first), blank(second)
    return a is not None and b is not None and a[1].casefold()==b[1].casefold()


def active_blank_child(main, pid, title):
    if (not gui.IsWindow(main) or not same_blank_title(gui.GetWindowText(main), title)
            or not gui.IsWindowEnabled(main) or dialogs(pid)):
        return None
    clients=[h for h in windows(main) if gui.GetClassName(h).casefold()=="mdiclient"
             and gui.IsWindowVisible(h)]
    if len(clients)!=1: return None
    child=managed_message(clients[0],0x0229)  # WM_MDIGETACTIVE
    if (child and gui.IsWindow(child) and gui.GetParent(child)==clients[0]
            and gui.IsWindowVisible(child) and gui.IsWindowEnabled(child)
            and gui.GetWindowText(child).casefold()==blank(title)[1].casefold()
            and win32process.GetWindowThreadProcessId(child)[1]==pid):
        return child
    return None


def open_craft_on_blank(main,pid,title,gauge=12):
    def assert_same_title():
        if not gui.IsWindow(main) or not same_blank_title(gui.GetWindowText(main), title):
            raise RuntimeError("工艺单打开前活动画板发生变化，已停止。")

    # 新建向导关闭后主标题可能先于 MDI 文档就绪。连续观察同一活动子窗口。
    stable_child=None
    stable_since=0
    def ready():
        nonlocal stable_child,stable_since
        assert_same_title()
        child=active_blank_child(main,pid,title)
        if child!=stable_child:
            stable_child,stable_since=child,time.monotonic()
        return child if child and time.monotonic()-stable_since>=.6 else None
    board=wait_for(ready,"同一未命名 MDI 画板就绪、向导已退出",pid)
    for attempt in range(2):
        assert_same_title()
        craft=find_craft(pid)
        if craft: return craft
        if check_machine(main)!={("3",str(gauge))} or active_blank_child(main,pid,title)!=board:
            raise RuntimeError("F4 前画板、机型或对话框状态发生变化。"+describe(pid))
        if attempt:
            print(f"首次 F4 未出现工艺单。同一 H3({gauge}) 空画板仍就绪，重发一次。",flush=True)
        post_menu(main,CRAFT_BILL)
        until=time.monotonic()+10
        while time.monotonic()<until:
            assert_same_title()
            craft=find_craft(pid)
            if craft: return craft
            time.sleep(.15)
    raise RuntimeError("同一画板两次 F4 均未打开工艺单。"+describe(pid))


def create_canvas(main, pid, gauge=12, canvas_height=1024):
    if gauge not in (7,12):
        raise ValueError("只提供已核验的 H3 7针或12针建板参数。")
    if canvas_height not in (1024,2048):
        raise ValueError("画板高度应为 1024 或 2048。")
    before_title=gui.GetWindowText(main)
    def machine_page():
        for d in dialogs(pid):
            listing=child_id(d,3536)
            if listing and gui.GetClassName(listing)=="SysListView32" and child_id(d,1): return d
    machine=machine_page()
    if not machine:
        if not gui.IsWindowEnabled(main):
            raise RuntimeError("新建前主窗口被现有对话框阻挡。"+describe(pid))
        post_menu(main,FILE_NEW)
        machine=wait_for(machine_page,"新建向导的机型列表",pid)
    select_h3(child_id(machine,3536))
    wait_for(lambda:child_id(machine,3026) and child_id(machine,3047),"机型宽度与针距",pid)
    set_verified_edit(machine,3026,52)
    set_verified_edit(machine,3047,gauge)
    def size_page():
        for d in dialogs(pid):
            radio=child_id(d,3049)
            if radio and gui.GetClassName(radio)=="Button" and re.search(r"1024\s*[*x×X]\s*1024",control_text(radio)):
                return d
    if size_page()==machine and control_text(child_id(machine,1)).strip() in ("确定","確定","OK"):
        # 厂商 x64 版将机型及画布放在同一页，已在独立工作桌面核验。
        size=machine
    else:
        click(child_id(machine,1))
        size=wait_for(size_page,"新建向导的画布尺寸",pid)
    radio=child_id(size,3049 if canvas_height==1024 else 3050)
    if not radio or not re.search(rf"1024\s*[*x×X]\s*{canvas_height}",control_text(radio)):
        raise RuntimeError("未找到所选尺寸的画板单选项。")
    if managed_message(radio,win32con.BM_GETCHECK)!=win32con.BST_CHECKED:
        click(radio)
        wait_for(lambda:managed_message(radio,win32con.BM_GETCHECK)==win32con.BST_CHECKED,f"1024×{canvas_height} 已选中",pid)
    click(child_id(size,1))
    wait_for(lambda:gui.IsWindowEnabled(main) and blank(gui.GetWindowText(main)) and gui.GetWindowText(main)!=before_title,
             "新的未命名画板出现",pid)


def active_saved_board(main, pid, path):
    """从实际活动的 MDI 文档严格比对绝对路径；主标题栏会截断长文件名。"""
    expected = str(path.resolve(strict=True))
    clients = [h for h in windows(main) if gui.GetClassName(h).casefold()=="mdiclient"
               and gui.IsWindowVisible(h)]
    if len(clients)!=1:
        return None
    board = managed_message(clients[0], 0x0229)
    if (not board or not gui.IsWindow(board) or gui.GetParent(board)!=clients[0]
            or win32process.GetWindowThreadProcessId(board)[1]!=pid
            or os.path.normcase(gui.GetWindowText(board))!=os.path.normcase(expected)):
        return None
    return board


def close_exported_board(main, pid, path):
    """只关闭本次已落盘并回读的 MDI 文档。用户原先打开的所有画板保留。"""
    if not gui.IsWindowEnabled(main) or dialogs(pid):
        raise RuntimeError("有尚未处理的对话框，已保留导出画板。")
    board = active_saved_board(main,pid,path)
    if not board:
        raise RuntimeError("当前活动画板与刚核验的文件不同，已停止关闭操作。")
    gui.PostMessage(board, win32con.WM_CLOSE, 0, 0)
    wait_for(lambda: not gui.IsWindow(board), "释放本批次已经保存的画板", pid, 12)


def validate_pds(data):
    if len(data)<512 or not data.startswith(OLE_MAGIC): raise ValueError("输出不是完整的 OLE 文件。")
    from 核验恒强PDS import contents
    stream = contents(data)
    if len(stream)<=512 or "hengji.dll".encode("utf-16le") not in stream[:512].lower():
        raise ValueError("无法验证恒强 PDS 的 Contents 数据流。")


def save_native(args):
    physical_coordinates()
    src=args.cxc.resolve(strict=True)
    dest=args.output.absolute()
    if src.suffix.lower()!=".cxc" or not src.is_file() or dest.suffix.lower()!=".pds":
        raise ValueError("输入应为已存在的 .CXC，输出须为新 .pds 文件。")
    if not dest.parent.is_dir() or os.path.lexists(dest):
        raise FileExistsError(f"请使用现有目录内尚未使用的文件名：{dest}")
    if args.needles<1 or not args.turns.is_finite() or args.turns<0:
        raise ValueError("请输入纸单核定的起始针数和罗纹转数。")
    matches=[w for w in roots() if w[2]==args.window_title and (not args.hwnd or w[0]==args.hwnd)]
    if len(matches)!=1:
        raise ValueError("未找到唯一匹配的恒强主窗口。先用 --inspect 查看完整标题和句柄。")
    main,pid,title,exe=matches[0]
    mutex=win32event.CreateMutex(None,False,f"Local\\HQPDS_CXC_Export_{pid}")
    if win32event.WaitForSingleObject(mutex,0) not in (0,128):
        mutex.Close()
        raise RuntimeError("另一个适配器正在使用该恒强实例。请待其结束后再运行。")
    try:
        operate(args,src,dest,main,pid,title)
    finally:
        win32event.ReleaseMutex(mutex)
        mutex.Close()


def operate(args,src,dest,main,pid,title):
    gauge=getattr(args,"gauge",12)
    if gauge not in (7,12):
        raise ValueError("此适配器仅核验过 H3 7针与12针画板。")
    if args.new_canvas:
        create_canvas(main,pid,gauge,getattr(args,"canvas_height",1024))
        title=gui.GetWindowText(main)
    if not blank(title):
        raise ValueError("请在 12 针机型中先建立未命名的临时新画板。")
    craft=find_craft(pid)
    if not gui.IsWindowEnabled(main) and not (craft and gui.IsWindowEnabled(craft)):
        raise RuntimeError("主窗口有待处理的其它弹窗。"+describe(pid))
    gauges=check_machine(main)
    if gauges!={("3",str(gauge))}:
        raise ValueError(f"从恒强状态栏读到的机型为 {sorted(gauges)}，无法确认唯一的 H3({gauge})。")
    print(f"已核对目标 {title}，H3({gauge})，PID {pid}。",flush=True)
    # 互斥同一输出的两个适配器。若原生另存时其它软件抢写，覆盖提示会保留，此脚本不接受。
    lock=dest.with_name(dest.name+".导出中")
    with lock.open("x",encoding="utf-8") as stream:
        stream.write(str(os.getpid()))
    try:
        if not craft:
            craft=open_craft_on_blank(main,pid,title,gauge)
        opened=open_cxc_dialog(craft,pid)
        enter_path(opened,src)
        wait_for(lambda:not gui.IsWindow(opened) or not gui.IsWindowVisible(opened),"工艺单文件载入",pid)
        # 部分版本在载入后重建工艺单；不沿用失效的控件句柄。
        def loaded():
            d=find_craft(pid)
            if not d or not gui.IsWindowEnabled(d): return None
            text=gui.GetWindowText(d)
            if src.stem.casefold() not in text.casefold(): return None
            if numeric_field(d,NEEDLES)!=args.needles or numeric_field(d,TURNS)!=args.turns: return None
            return d
        craft=wait_for(loaded,"复核 CXC 文件名、起始针数、罗纹转数",pid)
        structure=control_text(child_id(craft,STRUCTURE)).strip()
        print(f"工艺单回读 {args.needles} 针、{args.turns} 转，组织 {structure or '见工艺单'}。",flush=True)
        click(child_id(craft,1))
        wait_for(lambda:not find_craft(pid) and gui.IsWindowEnabled(main),"工艺生成并回到画板",pid,30)
        # F4 退出时，MDI 视图仍在刷新原生绘图控件，先让消息队列完成绘制。
        time.sleep(1)
        managed_message(main,0)
        if not gui.IsWindow(main) or os.path.lexists(dest):
            raise RuntimeError("主窗口或目标文件已变化，已停止另存。")
        post_menu(main,SAVE_AS)
        save=wait_for(lambda:file_dialog(pid,"save",set()),"另存为 PDS",pid)
        if os.path.lexists(dest): raise FileExistsError(dest)
        enter_path(save,dest)
        snapshot = None
        changed_at = time.monotonic()
        def saved():
            nonlocal snapshot,changed_at
            if not gui.IsWindow(main):
                raise RuntimeError("恒强在另存 PDS 时退出，未通过文件核验。")
            if not gui.IsWindowEnabled(main) or not dest.is_file(): return False
            if not active_saved_board(main,pid,dest): return False
            stat=dest.stat()
            current=(stat.st_size,stat.st_mtime_ns)
            if current!=snapshot:
                snapshot,changed_at=current,time.monotonic()
                return False
            if time.monotonic()-changed_at<1.5: return False
            try:
                validate_pds(dest.read_bytes())
            except (OSError, ValueError):
                return False
            return True
        wait_for(saved,"恒强写出 OLE/PDS 并关闭另存对话框",pid,30)
        data=dest.read_bytes()
        validate_pds(data)
        if not active_saved_board(main,pid,dest):
            raise RuntimeError("已出现输出文件，但 PDS 存储或新画板标题未通过核对。")
        print(f"已生成 PDS：{dest}（{len(data)} 字节，SHA-256 {hashlib.sha256(data).hexdigest()}）")
    finally:
        lock.unlink(missing_ok=True)


def main():
    physical_coordinates()
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inspect",action="store_true",help="只列出本机恒强窗口，不发送命令")
    ap.add_argument("--window-title",help="--inspect 输出的完整标题；使用 --new-canvas 时可指定已保存的画板")
    ap.add_argument("--hwnd",type=lambda s:int(s,0),help="有同名实例时指定窗口句柄，例如 0x12345")
    ap.add_argument("--new-canvas",action="store_true",help="从匹配的主窗口新建一张 H3(12)、52 英寸、1024×1024 的独立画板")
    ap.add_argument("--cxc",type=Path,help="待加载的原生工艺单")
    ap.add_argument("--needles",type=int,help="预期起始针数")
    ap.add_argument("--turns",type=Decimal,help="预期罗纹转数")
    ap.add_argument("--output",type=Path,help="尚未存在的 PDS 目标路径")
    args=ap.parse_args()
    if args.inspect:
        for h,pid,title,exe in roots():
            print(f"0x{h:X}  PID {pid}  {title}\n    {exe}")
        return
    if any(x is None for x in (args.window_title,args.cxc,args.output,args.needles,args.turns)):
        ap.error("请给出 --window-title、--cxc、--output、--needles 和 --turns。")
    try: save_native(args)
    except (OSError,ValueError,RuntimeError,pywintypes.error,subprocess.TimeoutExpired) as exc:
        ap.exit(1,f"停止：{exc}\n")


if __name__=="__main__":
    main()
