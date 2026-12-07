"""恒强普通非对称身片：1×1起口、单边大身、左右各自平织或每次加减一针。"""
from argparse import Namespace
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import time
import uuid

from shape_cxc import BODY, EMPTY, ROW, STRIDE
from pds_recipe import contents, embedded_recipe, ensure_closed_export, grid


ROOT=Path(__file__).resolve().parent
TEMPLATES={7:"5420966c93be1481fe12c0cbbdfa7be7f64b55830c98dc0c18861c65659c49b8",
           12:"9325b90e092c4fa833088376721aa0a0bfe285f96d9c6e76461fd6cab21a5a89"}
MAX_ROWS=20


def _integer(value, name):
    if type(value) is not int:
        raise ValueError(f"{name}须为整数。")
    return value


def _side(raw, label):
    rows=[]
    for row in raw:
        if not isinstance(row,(tuple,list)) or len(row)!=3:
            raise ValueError(f"{label}工艺行应为 [间隔转数, 每次加减针, 次数]。")
        turns,step,count=(_integer(n,label+"工艺值") for n in row)
        if turns<1 or count<1 or turns*count>1024:
            raise ValueError(f"{label}行的间隔和次数须为正，其乘积不能超过画板转数。")
        if abs(step)>1:
            raise ValueError(f"{label}一笔变化 {step} 针；本普通 F4 档仅验证每侧每次加减 1 针或平织。")
        rows.append([turns,step,count])
    if not 1<=len(rows)<=MAX_ROWS:
        raise ValueError(f"{label}工艺需要 1 至 {MAX_ROWS} 行，当前为 {len(rows)} 行。")
    return rows


def _spans(raw):
    out=[]
    for row in raw:
        if not isinstance(row,(tuple,list)) or len(row)!=2:
            raise ValueError("每转针界须为 [左端, 右端]。")
        left,right=(_integer(v,"针界") for v in row)
        if left>right or len(out)>=1024:
            raise ValueError("针界左右次序错误，或超过 2048 源行画板。")
        out.append([left,right])
    if not out:
        raise ValueError("请提供至少一转大身针界。")
    return out


def _steps(rows):
    result=[]
    for turns,step,count in rows:
        result.extend(([0]*(turns-1)+[step])*count)
    return result


def validate_piece(piece,gauge):
    """核对纸面逐转针界与两侧操作，返回规范数据；未给针界则自 [0,开针-1] 推算。"""
    if type(gauge) is not int or gauge not in TEMPLATES:
        raise ValueError("请选择 H3 三系统 52 英寸 7 针或 12 针试制档。")
    name=piece.get("name")
    if not isinstance(name,str) or not name.strip():
        raise ValueError("请输入部件名称。")
    cast=_integer(piece.get("cast_on"),"起针")
    rib=_integer(piece.get("rib_turns"),"1×1罗纹转数")
    if not (2<=cast<=52*gauge and 1<=rib<=1023):
        raise ValueError("1×1起口至少2针、1转，且须在所选针床和画板范围内。")
    left=_side(piece.get("left_rows") or [],"左身")
    right=_side(piece.get("right_rows") or [],"右身")
    ld,rd=_steps(left),_steps(right)
    turns=len(ld)
    if len(rd)!=turns or (turns+rib)*2>2048:
        raise ValueError("左右身总转数须相等，起口与大身源行须能放入 2048 行画板。")
    if "turns" in piece and piece["turns"]!=turns:
        raise ValueError(f"动作累计 {turns} 转，与已填的大身总转数不符。")
    original=_spans(piece["spans"]) if piece.get("spans") is not None else None
    if original is not None and len(original)!=turns:
        raise ValueError("逐转边界的行数与两侧工艺累计转数不同。")
    lo=original[0][0] if original else 0
    hi=lo+cast-1
    spans=[]
    for t,(dl,dr) in enumerate(zip(ld,rd),1):
        if original and original[t-1]!=[lo,hi]:
            raise ValueError(f"第 {t} 转：工艺得到 [{lo}, {hi}]，与审核针界 {original[t-1]} 不符。")
        spans.append([lo,hi])
        lo-=dl
        hi+=dr
        if hi<lo:
            raise ValueError(f"第 {t} 转结束后两侧边界交叉。")
    if max(hi,max(r for _,r in spans))-min(lo,min(l for l,_ in spans))+1>52*gauge:
        raise ValueError("整片跨针超过所选 52 英寸针床。")
    return dict(name=name.strip(),cast_on=cast,rib_turns=rib,turns=turns,left_rows=left,
                right_rows=right,spans=spans,top_width=hi-lo+1)


def _fit_side(events, turns):
    # 每个动作在其间隔末生效。动态规划选择重复动作，必要时在该组前补平织等待。
    n=len(events)
    plans=[None]*(n+1)
    tail=turns-events[-1][0] if events else turns
    plans[n]=[[tail,0,1]] if tail else []
    for i in range(n-1,-1,-1):
        t,delta=events[i]
        gap=t-(events[i-1][0] if i else 0)
        options={gap}
        if i+1<n and events[i+1][1]==delta:
            options.add(events[i+1][0]-t)
        candidates=[]
        for interval in sorted(options):
            if not 1<=interval<=gap:
                continue
            before=[[gap-interval,0,1]] if gap>interval else []
            j=i
            while j<n and events[j]==(t+(j-i)*interval,delta):
                later=plans[j+1]
                if later is not None and len(before)+1+len(later)<=MAX_ROWS:
                    candidates.append(before+[[interval,delta,j-i+1]]+later)
                j+=1
        if candidates:
            plans[i]=min(candidates,key=len)
    if plans[0] is None:
        raise ValueError("如实表达此侧逐转针界需要超过 F4 的 20 个动作行。")
    return plans[0]


def fit_piece(name,spans,rib_turns,gauge):
    """将普通、连续且可用 20 行表达的两侧针界拟合为 F4，超范围不近似。"""
    spans=_spans(spans)
    events=[[],[]]
    for turn,((l0,r0),(l1,r1)) in enumerate(zip(spans,spans[1:]),1):
        for side,step in enumerate((l0-l1,r1-r0)):
            if abs(step)>1:
                label=("左","右")[side]
                raise ValueError(f"第 {turn} 至 {turn+1} 转{label}侧变化 {step} 针，不属于已验证的逐次单针加减。")
            if step:
                events[side].append((turn,step))
    return validate_piece(dict(name=name,spans=spans,cast_on=spans[0][1]-spans[0][0]+1,rib_turns=rib_turns,
                               left_rows=_fit_side(events[0],len(spans)),right_rows=_fit_side(events[1],len(spans))),gauge)


def _payload(piece,gauge):
    path=ROOT/"原生模板"/f"H3_{gauge}G_非对称1x1_普通身.CXC"
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=TEMPLATES[gauge] or len(raw)!=15726:
        raise ValueError("非对称 F4 原生模板与实测版本不一致。")
    data=bytearray(raw)
    if struct.unpack_from("<i",data,44)[0]!=0 or struct.unpack_from("<4i",data,356)!=(20,20,12,12):
        raise ValueError("模板对称设置或工艺表容量不一致。")
    top=piece["top_width"]
    struct.pack_into("<4i",data,4,piece["cast_on"],top//2,top-top//2,0)
    struct.pack_into("<f",data,24,piece["rib_turns"])
    for side,key in enumerate(("left_rows","right_rows")):
        for i in range(MAX_ROWS):
            pos=BODY+(side*MAX_ROWS+i)*STRIDE
            if ROW.unpack_from(data,pos)!=EMPTY:
                raise ValueError("模板含有此前身片的动作。")
            if i<len(piece[key]):
                turns,step,count=piece[key][i]
                ROW.pack_into(data,pos,turns,step,count,0,0)
    return bytes(data)


def write_piece_cxc(piece,cxc_path,gauge):
    piece=validate_piece(piece,gauge)
    raw=_payload(piece,gauge)
    target=Path(cxc_path).resolve()
    if target.suffix.lower()!=".cxc":
        raise ValueError("工艺输出须为 .CXC 文件。")
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        temp=Path(work)/"piece.CXC"
        temp.write_bytes(raw)
        if temp.read_bytes()!=raw:
            raise OSError("CXC 落盘校验失败。")
        os.rename(temp,target)
    return {"path":str(target),"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),"gauge":gauge,
            "turns":piece["turns"],"cast_on":piece["cast_on"],"rib_turns":piece["rib_turns"],
            "left_rows":piece["left_rows"],"right_rows":piece["right_rows"]}


def _body_grid(path,piece):
    _,_,knit=grid(contents(path.read_bytes()),"KNIT")
    spans=piece["spans"];cast=piece["cast_on"]
    def row(y):
        x,color=knit.get(y,(0,b""))
        return x+len(color)-len(color.lstrip(b"\0")),color.strip(b"\0")
    # 两个已核验原生模板的 1×1 过单行含前、后床色码 1/2，此后即为成形大身。
    starts=[y+1 for y in knit if (lambda s:len(s)==cast and set(s)=={1,2})(row(y)[1])]
    for start in sorted(starts):
        origin,codes=row(start)
        if not codes or 1 not in codes:
            continue
        offset=origin-spans[0][0]
        digest=hashlib.sha256()
        for i in range(2*len(spans)):
            y=start+i
            x,code=row(y)
            left,right=spans[i//2]
            # 1 为单边正文；边缘可有恒强的加收/移针色码。内区须全为普通 1 号编织。
            if (x!=left+offset or len(code)!=right-left+1 or not all(code)
                    or any(v!=1 for v in code[1:-1])):
                break
            digest.update(struct.pack("<III",y,x,len(code))+code)
        else:
            return {"body_first_row":start,"body_last_row":start+2*len(spans)-1,
                    "body_grid_verified":True,"body_grid_sha256":digest.hexdigest(),"body_x_offset":offset}
    raise ValueError("恒强生成的大身未逐格匹配给定的两侧针界及普通单边正文，已停止交付。")


def _reopen(adapter,main,pid,path,piece):
    if not adapter.gui.IsWindowEnabled(main) or adapter.dialogs(pid):
        raise RuntimeError("重开验证前恒强有待处理的窗口。")
    adapter.post_menu(main,57601)
    opened=adapter.wait_for(lambda:adapter.file_dialog(pid,"open",set()),"打开本批刚关闭的 PDS",pid)
    adapter.enter_path(opened,path)
    time.sleep(3.5)
    adapter.wait_for(lambda:adapter.gui.IsWindowEnabled(main) and adapter.active_saved_board(main,pid,path),
                     "重开同一路径",pid)
    adapter.post_menu(main,adapter.CRAFT_BILL)
    craft=adapter.wait_for(lambda:adapter.find_craft(pid),"重开 PDS 的 F4",pid)
    try:
        if (adapter.numeric_field(craft,3155)!=piece["cast_on"] or adapter.numeric_field(craft,3149)!=piece["rib_turns"]
                or adapter.managed_message(adapter.child_id(craft,3164),240)!=0):
            raise ValueError("重开 F4 的开针、罗纹或大身对称设置不符。")
        tabs=adapter.accessible(adapter.child_id(craft,200))
        for title,grid_id,key in (("左身",201,"left_rows"),("右身",202,"right_rows")):
            size=tabs.Invoke(-5001,0,adapter.pythoncom.DISPATCH_PROPERTYGET,True)
            ids=[i for i in range(1,size+1) if tabs.Invoke(-5003,0,adapter.pythoncom.DISPATCH_PROPERTYGET,True,i)==title]
            if len(ids)!=1:
                raise ValueError(f"未找到唯一{title}工艺页签。")
            tabs.Invoke(-5018,0,adapter.pythoncom.DISPATCH_METHOD,True,ids[0])
            panel=adapter.wait_for(lambda:adapter.child_id(craft,grid_id),title+"页签生效",pid)
            values=[]
            for item in adapter.status_accessibility(panel):
                cells=[s.strip() for s in item.split(",")]
                if len(cells)>=6 and cells[0].isdecimal():
                    values.append(tuple(float(x) for x in cells[1:6]))
            expected=[(t,d,k,0,0) for t,d,k in piece[key]]+[EMPTY]*(MAX_ROWS-len(piece[key]))
            if values!=expected:
                raise ValueError(f"重新打开 PDS 后，F4 的{title}动作回读与原 CXC 不同。")
    finally:
        # F4 读表也可能使 MDI 文档显示已改动。仅关闭这个精确匹配的自有副本。
        if adapter.find_craft(pid)==craft and adapter.gui.IsWindowEnabled(craft):
            adapter.click(adapter.child_id(craft,2))
            adapter.wait_for(lambda:not adapter.find_craft(pid) and adapter.gui.IsWindowEnabled(main),"离开验证 F4",pid)
        board=adapter.active_saved_board(main,pid,path)
        if board and adapter.gui.IsWindowEnabled(main) and not adapter.dialogs(pid):
            adapter.gui.PostMessage(board,adapter.win32con.WM_CLOSE,0,0)
            def closed():
                for dlg in adapter.dialogs(pid):
                    text=adapter.child_id(dlg,65535)
                    no=adapter.child_id(dlg,7)
                    if (no and text and adapter.control_text(text).strip() in {
                            f"是否保存对 {path.name} 的修改?",f"是否保存对 {path} 的修改?"}):
                        adapter.click(no)
                return not adapter.gui.IsWindow(board)
            adapter.wait_for(closed,"释放刚重开核对的画板",pid)


def expand_piece(piece,cxc_path,pds_output,gauge):
    """在首选恒强中展开、关板内嵌、逐格检查，再从最终 PDS 自身打开 F4 核对两侧。"""
    import cad_batch
    import 恒强自动化 as adapter
    from 核验恒强PDS import inspect
    piece=validate_piece(piece,gauge)
    cxc=Path(cxc_path).resolve(strict=True)
    raw=cxc.read_bytes()
    if cxc.suffix.lower()!=".cxc" or _payload(piece,gauge)!=raw:
        raise ValueError("CXC 与本次已审核的两侧工艺、开针或罗纹内容不符。")
    output=Path(pds_output).resolve()
    if output.suffix.lower()!=".pds" or output.exists():
        raise ValueError("请选择尚不存在的 .PDS 输出文件。")
    output.parent.mkdir(parents=True,exist_ok=True)
    adapter.physical_coordinates()
    exe=cad_batch.identify_exe(cad_batch.OFFICIAL_EXE)
    with cad_batch.mutex(r"Local\Cixing_HQ16_ThreePieces_"+cad_batch.OFFICIAL_SHA[:16]):
        (main,pid,_,_),started=cad_batch.open_official(adapter,exe)
        with cad_batch.mutex(fr"Local\HQPDS_CXC_Export_{pid}"):
            # 旧版 Windows 文件对话框会把最后打开的目录留作 CAD 当前目录，不能占用调用方的临时批次。
            work=Path(tempfile.gettempdir())/"cixing-f4-native-session"
            work.mkdir(exist_ok=True)
            temp=work/("F4_"+uuid.uuid4().hex+".pds")
            cad_batch.ensure_available(adapter,main,pid,started)
            adapter.save_native(Namespace(cxc=cxc,output=temp,window_title=adapter.gui.GetWindowText(main),
                                hwnd=main,new_canvas=True,gauge=gauge,needles=piece["cast_on"],
                                turns=Decimal(piece["rib_turns"]),canvas_height=2048))
            adapter.close_exported_board(main,pid,temp)
            embedding=ensure_closed_export(temp,cxc)
            if embedded_recipe(temp)!=raw:
                raise OSError("本片内嵌工艺与审核 CXC 不符。")
            check=inspect(temp)
            if check["机器字段"]!={"针床英寸":52,"针号":gauge,"系统数":3}:
                raise ValueError("落盘机型与已确认机型不同。")
            body=_body_grid(temp,piece)
            digest=hashlib.sha256(temp.read_bytes()).hexdigest()
            _reopen(adapter,main,pid,temp,piece)
            if hashlib.sha256(temp.read_bytes()).hexdigest()!=digest:
                raise OSError("F4 重开核对后文件指纹发生变化。")
            with tempfile.TemporaryDirectory(dir=output.parent) as private:
                publish=Path(private)/"衣片.pds"
                publish.write_bytes(temp.read_bytes())
                if hashlib.sha256(publish.read_bytes()).hexdigest()!=digest:
                    raise OSError("最终批次文件复制后指纹不同。")
                os.rename(publish,output)
            temp.unlink()
    return {**body,"path":str(output),"bytes":output.stat().st_size,"sha256":digest,"gauge":gauge,
            "turns":piece["turns"],"cast_on":piece["cast_on"],"rib_turns":piece["rib_turns"],
            "left_rows":piece["left_rows"],"right_rows":piece["right_rows"],
            "embedded_recipe_verified":True,"recipe_bytes":embedding["recipe_bytes"],
            "cxc_sha256":embedding["cxc_sha256"],"native_f4_reopened":True,
            "scope":"普通1×1起口、独立左右加减一针或平织的单边身片；机型、纱线及上机工艺须另行核对。"}
