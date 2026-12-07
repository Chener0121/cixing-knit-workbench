"""从有出处的部件与编辑表建议轮廓。闭区间每转一段，坐标允许整体平移。"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from itertools import groupby
from pathlib import Path
from statistics import median
from uuid import uuid4


def new_piece(name="新部件"):
    return dict(id="p_" + uuid4().hex, name=name, quantity=None, cast_on=None, turns=None,
                geometry_type="points", contour_text="", evidence=[], notes=[], issues=[],
                assumptions=[], needs_review=True, confirmed=False, status="待复核")


def _norm(value):
    return unicodedata.normalize("NFKC", "" if value is None else str(value)).strip()


def _number(value, label):
    data = _norm(value)
    if not re.fullmatch(r"[+-]?\d{1,8}", data):
        raise ValueError(label + "须填整数。")
    return int(data)


def _positive_or_none(value):
    data = _norm(value)
    return int(data) if re.fullmatch(r"[1-9]\d{0,7}", data) else None


def _lerp(a, b, index, length):
    # 有理数最近整数，正好半针时向坐标增大方向取整。整体平移不会改变针形。
    return (2 * ((length - index) * a + index * b) + length) // (2 * length)


def _line_rows(l0, r0, l1, r1, n):
    if n == 1:
        if (l0, r0) != (l1, r1):
            raise ValueError("一转的段只能有一对边界。")
        return [(l0, r0)]
    return [(_lerp(l0, l1, i, n-1), _lerp(r0, r1, i, n-1)) for i in range(n)]


def _parse_geometry(piece):
    if not str(piece.get("name") or "").strip():
        raise ValueError("请填写部件名称。")
    mode = piece.get("geometry_type")
    if mode not in ("points", "runs", "intervals"):
        raise ValueError("请选择控制点 points、连续段 runs 或多针区 intervals。")
    text = _norm(piece.get("contour_text"))
    if not text:
        raise ValueError("还没有轮廓。可按原图标边，或逐段填写左右针位。")
    rows = []
    previous = None
    for index, line in enumerate(re.split(r"[;\n]+", text), 1):
        if not line.strip():
            continue
        tokens = re.split(r"(?:\s*[,，、]\s*|\s+)", line.strip())
        if mode=="intervals" and (len(tokens)<3 or len(tokens)%2!=1):
            raise ValueError(f"多针区第{index}行需要转数和一对或多对左右端点。")
        if mode!="intervals" and len(tokens) not in ((3,) if mode == "points" else (3, 5)):
            raise ValueError(f"轮廓第{index}行列数不合。")
        nums = [_number(token, f"轮廓第{index}行") for token in tokens]
        n, left, right = nums[:3]
        end_left, end_right = nums[-2:]
        if min(right-left, end_right-end_left) < 0:
            raise ValueError(f"轮廓第{index}行的右界小于左界。")
        if n < 1 or n > 2048:
            raise ValueError(f"第{index}行的转号／转数须在1到2048之间。")
        if mode=="intervals":
            ends=tuple(nums[1:])
            if any(r<l for l,r in zip(ends[::2],ends[1::2])):
                raise ValueError(f"第{index}行有反向针区。")
            if any(l<=r+1 for r,l in zip(ends[1::2],ends[2::2])):
                raise ValueError(f"第{index}行的针区须从左到右，每两区之间至少留一枚空针。")
            if len(rows)+n>2048:
                raise ValueError("轮廓高于当前原生画板的2048行。")
            rows.extend([ends]*n)
        elif mode == "runs":
            if len(rows) + n > 2048:
                raise ValueError("轮廓高于当前原生画板的2048行。")
            rows.extend(_line_rows(left, right, end_left, end_right, n))
        elif previous is None:
            if n != 1:
                raise ValueError("第一个控制点须从第1转开始。")
            rows.append((left, right))
        else:
            turn, l0, r0 = previous
            if n <= turn:
                raise ValueError("控制点的转号须严格递增。")
            rows.extend(_line_rows(l0, r0, left, right, n-turn+1)[1:])
        previous = (n, left, right)
    if not rows:
        raise ValueError("请填写至少一个有效的轮廓段。")
    return rows


def review_piece(piece, *, accept=False, max_needles=None):
    """预览不抛输入错误；确认时重新按当前输入验证，任何数值冲突都会拒绝。"""
    result = dict(piece, spans=[], errors=[], confirmed=False, needs_review=True, status="待复核")
    try:
        rows = _parse_geometry(piece)
        counts=[sum(r-l+1 for l,r in zip(row[::2],row[1::2])) for row in rows]
        cast = counts[0]
        height = len(rows)
        for key, label, actual in (("cast_on", "起针", cast), ("turns", "轮廓转数", height)):
            if piece.get(key) is not None and str(piece[key]).strip():
                expected = _number(piece[key], label)
                if expected != actual:
                    raise ValueError(f"{label}填了{expected}，按轮廓算得{actual}。")
        origin = min(row[0] for row in rows)
        width = max(row[-1] for row in rows) - origin + 1
        if max_needles is not None and width > _number(max_needles, "针床跨针"):
            raise ValueError(f"轮廓整体跨{width}针，超出所选针床的{max_needles}针。")
        if piece.get("quantity") is not None and str(piece["quantity"]).strip():
            if _number(piece["quantity"], "数量") <= 0:
                raise ValueError("部件数量须大于零。")
        result.update(spans=[[n-origin for n in row] for row in rows], origin_left=origin,
                      width=width, max_active_width=max(counts),
                      cast_on=cast, turns=height, needs_review=not accept, confirmed=bool(accept),
                      status="已确认" if accept else "待复核")
    except ValueError as exc:
        if accept:
            raise
        result["errors"] = [str(exc)]
    return result


def materialize(piece, *, confirmed=False, max_needles=None):
    if confirmed is not True:
        raise ValueError("请先确认这件部件的边界、范围和待核项。")
    return review_piece(piece, accept=True, max_needles=max_needles)


def _compressed(rows):
    return "\n".join(f"{sum(1 for _ in group)},{left},{right}"
                     for (left, right), group in groupby(rows))


def _events(sequence, name):
    from shape_horizontal import EDGEEVENT, _decode, _edited_sequence, flat
    expected_delta, total = _edited_sequence(sequence, name)
    events = defaultdict(int)
    turn = 0
    after_plain = False
    for token in re.split(r"[;；\n]+", sequence):
        token = flat(token).replace("−", "-").replace("–", "-")
        if not token:
            continue
        jump = EDGEEVENT.fullmatch(token)
        if jump:
            events[turn] += int(jump[2]) * (1 if "加" in token else -1)
            continue
        step = _decode({"text": token})
        interval = step.get("interval", step.get("turns"))
        if int(interval) != interval:
            raise ValueError(name + "含半转，整转轮廓不能唯一表示。")
        n = int(interval)
        if step["kind"] == "平织":
            turn += n
            after_plain = True
            continue
        if n * (step["repeats"] - int(after_plain)) + turn > 2048:
            raise ValueError(name + "的总转数超出原生画板。")
        for i in range(step["repeats"]):
            if i or not after_plain:
                turn += n
            events[turn] += step["delta"]
        after_plain = False
    if total != turn or sum(events.values()) != expected_delta or not 1 <= turn <= 2048:
        raise ValueError(name + "动作与总转数不合。")
    return turn, events


def _box(row):
    b = row.get("upright_box", row.get("box"))
    if isinstance(b, (tuple, list)) and len(b) == 4 and all(isinstance(v, (int,float)) for v in b):
        return list(b)
    return None


def _edge_position(field):
    xs = [(b[0]+b[2])/2 for r in field.get("evidence", []) if (b := _box(r))]
    if not xs:
        raise ValueError("缺少两条边在原图上的位置，需人工标出左右。")
    return median(xs)


def _edge_outline(p, prefix, values, fields):
    get = lambda key: values.get(prefix+"_"+key, "")
    cast, top, total = p["cast_on"], _positive_or_none(get("top_width")), p["turns"]
    if not cast or not top or not total:
        raise ValueError("缺少有效起针、图顶针数或身段总转数。")
    lanes = []
    for side, name in (("neck", "领边"), ("outer", "脚边／夹边")):
        key = side+"_edge_sequence"
        turns, events = _events(get(key), name)
        if turns != total:
            raise ValueError(f"{name}动作累计{turns}转，与填写的{total}转不合。")
        lanes.append((_edge_position(fields.get(prefix+"_"+key, {})), name, events))
    lanes.sort(key=lambda item: item[0])
    if lanes[0][0] == lanes[1][0]:
        raise ValueError("两边位置重叠，左、右归属须核实。")
    stage_pairs = []
    for segment in re.split(r"[;；\n]+", _norm(get("stages"))):
        m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", segment)
        if not m or min(map(int, m.groups())) < 1:
            raise ValueError("阶段栏缺少可核实的“转数/针数”。")
        stage_pairs.append(tuple(map(int, m.groups())))
    if sum(n for n, _ in stage_pairs) != total:
        raise ValueError("阶段转数之和与总转数不合。")
    left, right = 0, cast-1
    le, revents = lanes[0][2], lanes[1][2]
    if le.get(0) or revents.get(0):
        raise ValueError("首转前有集中动作，起针定位须人工核实。")
    rows = []
    for turn in range(1, total+1):
        if left > right:
            raise ValueError(f"第{turn}转有效针区为空。")
        rows.append((left, right))
        left -= le.get(turn, 0)
        right += revents.get(turn, 0)
    if right-left+1 != top:
        raise ValueError(f"两边末针合计{right-left+1}针，与图顶{top}针不合。")
    if (left, right) != rows[-1]:
        raise ValueError("末转后还有边界变化，需标明末行有效针位。")
    pos = 0
    compare = []
    for n, printed in stage_pairs:
        logical = max(r-l+1 for l, r in rows[pos:pos+n])
        compare.append((logical, printed))
        pos += n
    if any(a != b for a, b in compare):
        shown = "、".join(f"{a}/{b}" for a, b in compare)
        p["issues"].append(f"各阶段动作所得最大有效针数／纸单标宽依次为{shown}。两种标注口径未核明；采用此稿即选用动作净边界。")
    p["geometry_type"], p["contour_text"] = "runs", _compressed(rows)
    p["notes"].append(f"依两条边的原图横坐标取左为{lanes[0][1]}、右为{lanes[1][1]}。起{cast}针、末{top}针，共{total}转。")
    p["assumptions"].append("平织后第一动作记于该段末转，变化从下一转生效。停针、套针、集中加落按净有效边界表示；针床、纱嘴与分两行操作另核。")


def _rectangle(raster, box):
    """找实际包含标注的横框。顶部须有一条长线、两侧有竖线、底部有横线。"""
    import numpy as np
    if raster is None or not box:
        return None
    h, w = raster.shape
    x0, y0, x1, y1 = box
    cx, cy = round((x0+x1)/2), round((y0+y1)/2)
    if not (0 <= cx < w and 0 <= cy < h):
        return None
    top0 = max(0, cy - round(.085*h))
    bottom1 = min(h-1, cy + round(.08*h))
    min_span, max_span = max(22, .033*w), .65*w
    candidates = []
    for top in range(top0, cy+1):
        indices = np.flatnonzero(raster[top])
        for run in np.split(indices, np.where(np.diff(indices)>3)[0]+1):
            if not len(run):
                continue
            left, right = int(run[0]), int(run[-1])
            if not (min_span <= right-left <= max_span and left <= cx <= right):
                continue
            if not (left - .02*w <= x0 and x1 <= right + .02*w):
                continue
            for bottom in range(max(cy+1, top+max(5, round(.004*h))), bottom1+1):
                outer = raster[top+1:bottom]
                if not all(np.any(outer[:,max(0,x-3):x+4], axis=1).mean() >= .83 for x in (left,right)):
                    continue
                # 工艺文字可能盖住底线的一半。其余可见长线须连续，且须到一端。
                line = np.any(raster[max(top+1,bottom-1):bottom+2,left:right+1], axis=0)
                end = len(line)
                core = max(10, int(end*.35))
                if max(line[:core].mean(), line[-core:].mean()) < .90 or line.mean() < .40:
                    continue
                candidates.append((abs((top+bottom)/2-cy) + .08*(bottom-top),
                                   [left, top, right, bottom]))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][1]


def _load_raster(draft):
    path = draft.get("image") or draft.get("image_path") or draft.get("source_path")
    if not path or not Path(path).is_file():
        return None
    import numpy as np
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        return np.asarray(ImageOps.exif_transpose(im).convert("L")) < 238


def _region(ink, x, y):
    """按逐行连续白区洪泛。触及裁切区边界即证明没有在图内闭合。"""
    from bisect import bisect_right
    import numpy as np
    h,w=ink.shape
    if not (0<x<w-1 and 0<y<h-1) or ink[y,x]:
        return None
    bounds={}
    def intervals(row):
        if row not in bounds:
            changes=np.flatnonzero(np.diff(ink[row].astype('int8'), prepend=1, append=1))
            bounds[row]=(changes[::2].tolist(),(changes[1::2]-1).tolist())
        return bounds[row]
    starts,ends=intervals(y)
    todo=[(y,bisect_right(starts,x)-1)]
    visited=set()
    shape=defaultdict(list)
    while todo:
        row,i=todo.pop()
        if (row,i) in visited:
            continue
        visited.add((row,i))
        starts,ends=intervals(row)
        l,r=starts[i],ends[i]
        if row in (0,h-1) or l==0 or r==w-1:
            return None
        shape[row].append((l,r))
        for near in (row-1,row+1):
            ns,ne=intervals(near)
            j=bisect_right(ne,l-1)
            while j<len(ns) and ns[j]<=r:
                if (near,j) not in visited:
                    todo.append((near,j))
                j+=1
    return shape


def _bases(ink, box):
    import numpy as np
    h,w=ink.shape
    x,y,_,_=box
    found=[]
    for line in range(max(0,round(y-.115*h)),min(h,round(y+.008*h))):
        dots=np.flatnonzero(ink[line])
        for run in np.split(dots,np.where(np.diff(dots)>3)[0]+1):
            if not len(run):
                continue
            l,r=int(run[0]),int(run[-1])
            if .047*w < r-l < .51*w and abs(x-l)<min(.07*w,.43*(r-l)) and r>x+.025*w:
                if not any(abs(l-a)<4 and abs(r-b)<4 and abs(line-y0)<4 for a,b,y0 in found):
                    found.append((l,r,line))
    return sorted(found,key=lambda b:abs(y-b[2]))


def _numeric_labels(rows,pattern):
    found=[]
    for row in rows:
        box=_box(row)
        m=re.fullmatch(pattern,_norm(row.get("text")).replace(" ",""))
        if box and m:
            found.append((int(m[1]),(box[0]+box[2])/2,(box[1]+box[3])/2,row))
    return found


def _printed_outline(raster, opening, declared, raw, rib_turns, rib_evidence):
    """框内白区必须闭合、底边必须吻合起针线；顶部独立标针另校横向比例。"""
    import numpy as np
    from PIL import Image,ImageFilter
    h,w=raster.shape
    totals=_numeric_labels(raw,r"(?:(?:整|衫|袖|裤)?身)?(?:总|共)([1-9]\d{0,3})转?")
    tops=_numeric_labels(raw,r"([1-9]\d{0,3})(?:针|支)")
    if not tops or (not totals and not declared):
        return None
    count=opening["cast"]
    for left,right,base in _bases(raster,opening["box"]):
        span=right-left
        pad_x=max(round(w*.07),round(span*.95))
        x0,x1=max(0,left-pad_x),min(w,right+pad_x+1)
        y0,y1=max(0,base-round(.85*h)),min(h,base+round(.14*h))
        cropped=raster[y0:y1,x0:x1]
        for grow in (0,1,2,3):
            mask=cropped if not grow else np.asarray(Image.fromarray(cropped).convert("L").filter(ImageFilter.MaxFilter(2*grow+1)))>0
            sx=(left+right)//2-x0
            sy=base-y0-grow-3
            shape=_region(mask,sx,sy)
            if not shape:
                continue
            top_y=min(shape);bot_y=max(shape)
            if bot_y-top_y < .12*h or abs((bot_y+y0+grow+1)-base)>4:
                continue
            top=top_y+y0-grow-1
            bottom=sorted(shape[bot_y])
            if max(abs(bottom[0][0]+x0-grow-1-left),abs(bottom[-1][1]+x0+grow+1-right))>max(4,.055*span):
                continue
            near_totals=[z for z in totals if left-.25*span<z[1]<right+max(.15*w,.65*span)
                         and top-.24*h<z[2]<top+.025*h]
            if declared:
                turns=declared
                matching=[z for z in near_totals if z[0]==turns]
                if not matching:
                    continue
            else:
                if len({z[0] for z in near_totals})!=1:
                    continue
                turns=near_totals[0][0]
                matching=near_totals
            if not 2<=turns<=2048:
                continue
            # 顶部针宽从未膨胀的印线读取，避免把补线的像素当成实际针。
            inner=sorted(shape[top_y])
            tl=inner[0][0]+x0; tr=inner[-1][1]+x0
            line_options=[]
            for yy in range(max(0,top-grow-2),min(h,top+grow+3)):
                xx=np.flatnonzero(raster[yy,max(0,tl-3*grow-6):min(w,tr+3*grow+7)])+max(0,tl-3*grow-6)
                for run in np.split(xx,np.where(np.diff(xx)>2)[0]+1):
                    if len(run)>2 and run[0]<=((tl+tr)/2)+1<=run[-1]+1:
                        line_options.append((abs(yy-top),-len(run),int(run[0]),int(run[-1])))
            if not line_options:
                continue
            _,_,a,b=min(line_options)
            measured=1+round((b-a)*(count-1)/span)
            marks=[z for z in tops if left-.65*span<z[1]<right+.50*span and top-.16*h<z[2]<top+.018*h
                   and abs(z[0]-measured)<=max(2,round(2.4*count/span))]
            if len({z[0] for z in marks})!=1:
                continue
            end_count=marks[0][0]
            # 每转只能一个有效区。顶部两侧之间有连续开领缺口时不可填平。
            split_rows=0
            bounds={}
            for yy,fragments in shape.items():
                sections=sorted(fragments)
                l,r=sections[0][0],sections[-1][1]
                bounds[yy]=(l+x0-grow-1,r+x0+grow+1)
                if yy < top_y+(bot_y-top_y)*.48:
                    if any(k-j>max(7,.10*span) and j-l>.035*span and r-k>.035*span
                           and np.count_nonzero(~mask[yy,j+1:k])>max(5,.075*span)
                           for (_,j),(k,_) in zip(sections,sections[1:])):
                        split_rows+=1
            if split_rows>max(2,.012*(bot_y-top_y)):
                continue
            coords=[]
            for turn in range(turns):
                yy=round(bot_y-(bot_y-top_y)*turn/(turns-1))
                l,r=bounds[yy]
                coords.append((round((l-left)*(count-1)/span),round((r-left)*(count-1)/span)))
            coords[0]=(0,count-1)
            end_left=round((a-left)*(count-1)/span)
            coords[-1]=(end_left,end_left+end_count-1)
            min_x=min(l for l,_ in bounds.values())
            max_x=max(r for _,r in bounds.values())
            if max_x-min_x>span*3.4 or max_x-min_x<span*.94:
                continue
            proof=[matching[0][3],marks[0][3],
                   dict(text="纸面异形外缘与起针横线",box=[min_x,top,max_x,base],origin="原图闭合区域"),
                   dict(text="标定针数的整段起针线",box=[left,base-1,right,base+1],origin="原图检测")]
            added=0
            if rib_turns and rib_evidence:
                for rib_grow in range(grow,4):
                    rib_mask=mask if rib_grow==grow else np.asarray(Image.fromarray(cropped).convert("L").filter(ImageFilter.MaxFilter(2*rib_grow+1)))>0
                    other=_region(rib_mask,sx,base-y0+rib_grow+3)
                    if not other:
                        continue
                    yt,yb=min(other)+y0-rib_grow-1,max(other)+y0+rib_grow+1
                    cl=min(l for z in other.values() for l,_ in z)+x0-rib_grow-1
                    cr=max(r for z in other.values() for _,r in z)+x0+rib_grow+1
                    anchor_boxes=[b for row in rib_evidence if (b:=_box(row))]
                    near=any(yt-.004*h< (b[1]+b[3])/2 <yb+.020*h and
                             left-.025*w < (b[0]+b[2])/2 <right+.025*w for b in anchor_boxes)
                    if near and abs(yt-base)<=4 and .005*h<yb-yt<.10*h and max(abs(cl-left),abs(cr-right))<=max(4,.035*span):
                        added=rib_turns
                        proof.append(dict(text="与身段起针横线相接的等宽边口图框",box=[cl,yt,cr,yb],origin="原图闭合区域"))
                        break
            if len(coords)+added>2048:
                continue
            return dict(rows=[(0,count-1)]*added+coords,turns=turns,rib=added,measured=measured,
                        end=end_count,grow=grow,proof=proof)
    return None


def _unique(rows):
    output = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text", ""))
        box = _box(row)
        key = text, tuple(box or [])
        if key not in seen:
            seen.add(key)
            output.append(dict(row, text=text, box=box))
    return output


def _simple_turns(text):
    norm = _norm(text).replace(" ", "")
    # 将“1*129转”读为1×1、29转。组织只消耗一个完整的数字对。
    norm = re.sub(r"[1-3][xX*×][1-3]", "", norm)
    hits = re.findall(r"(?<![\d.])([1-9]\d*)转", norm)
    return int(hits[0]) if len(hits) == 1 else None


def _raw_opening(row):
    t = _norm(row.get("text")).replace(" ", "")
    # 部件名与本行的起针数直接相邻。重量表和量度表单独列名不能成件。
    m = re.fullmatch(r"(?:[（(](\d+)(?:条|片|只|个)[)）])?([\u3400-\u9fff]{1,14})"
                     r"(?:\[(?:左[右左]|两侧)?(\d+)(?:条|片|只|个)\])?[:：]?"
                     r"(?:起针|开针?|起)([1-9]\d{0,3})(?:针|支)(.*)", t)
    if not m:
        return None
    return m[2], int(m[4]), _positive_or_none(m[1] or m[3])


def _plain_clause(p, line, all_rows, has_shaping=False):
    """部件名、起针、唯一平织段均须来自同一完整句。输出只覆盖本行。"""
    opening=_raw_opening(line)
    if not opening or has_shaping or p.get("contour_text"):
        return False
    name,source_cast,_=opening
    t=_norm(line.get("text")).replace(" ","")
    match=re.search(r"(?:起针|开针?|起)(\d+)(?:针|支)[,、;:。]?平织([1-9]\d{0,3})转[。.]?$",t)
    if not match or source_cast!=int(match[1]) or p.get("cast_on")!=source_cast:
        return False
    turns=int(match[2])
    if turns>2048 or (p.get("turns") is not None and p["turns"]!=turns):
        return False
    box=_box(line)
    more=re.compile(r"收针|放针|减针|加针|平收|挑孔|分领|平织|罗纹|提花|收[肩领]|打花|圆筒|间纱|\d+[-+]\d+[-*×x+]\d+")
    for other in all_rows:
        if _norm(other.get("text")).replace(" ","")==t:
            continue
        ot=_norm(other.get("text")).replace(" ","")
        raw=_raw_opening(other)
        if raw and raw[0]!=name:
            continue
        ob=_box(other)
        same_name=ot.startswith(name) or (raw and raw[0]==name)
        continuation=bool(box and ob and abs(ob[0]-box[0])<max(8,.18*(box[2]-box[0]))
                          and -2<=ob[1]-box[3]<=1.6*(box[3]-box[1]))
        if (same_name or continuation) and more.search(ot):
            return False
    p.update(turns=turns,geometry_type="runs",contour_text=f"{turns},0,{source_cast-1}",scope="原文独立平织段")
    p["evidence"]=_unique(p["evidence"]+[line])
    p["notes"].append(f"本行明确起{source_cast}针、连续平织{turns}转，范围为该平织段。")
    p["assumptions"].append("图中以连续等宽针区表示；需另行确定纱嘴、针床和起落纱。")
    return True


def _suggest_strip(p, turn_field, listed, raster, annotation_rows, require_dimensions):
    rows = turn_field.get("evidence", []) if turn_field else []
    if not listed or not rows:
        return False
    rect = None
    dimrow = None
    for r in rows:
        box = _box(r)
        if not box:
            continue
        if not require_dimensions:
            rect = _rectangle(raster, box)
        if rect:
            break
        # 有些纸把组织文字放在框下方，并在框右侧直接印“转数/针数”。
        # 只有另一个独立数值标注与当前编辑表完全吻合，才向上寻找邻框。
        for row in annotation_rows:
            dbox = _box(row)
            t=_norm(row.get("text"))
            m=re.fullmatch(r"(?:1\s+)?(\d+)\s*/\s*(\d+)",t)
            if not (m and dbox and (int(m[1]),int(m[2]))==(listed,p["cast_on"])):
                continue
            cy=(dbox[1]+dbox[3])/2
            if abs(cy-(box[1]+box[3])/2)>1.75*(box[3]-box[1]) or dbox[0]<=box[0]:
                continue
            found=_rectangle(raster,[box[0],cy-1,box[2],cy+1])
            if found and abs(found[2]-dbox[0])<=max(.018*raster.shape[1],dbox[2]-dbox[0]):
                rect, dimrow=found,row
                break
        if rect:break
    if not rect:
        return False
    p["turns"] = listed
    p["geometry_type"], p["contour_text"] = "runs", f"{listed},0,{p['cast_on']-1}"
    p["evidence"].append({"text":"转数标注所在的等宽闭合轮廓框","box":rect,"origin":"原图检测"})
    if dimrow:p["evidence"]=_unique(p["evidence"]+[dimrow])
    p["scope"]="图框内等宽段"
    if require_dimensions:
        p["name"]+="（图内组织段）"
    p["notes"].append(f"建议范围仅含图框标注的{listed}转等宽段。")
    p["assumptions"].append("按本部件纸面开针数作图框净宽。开底、圆筒、收尾、纱嘴及具体组织仍依工艺另做。")
    return True


def suggest_pieces(draft, ocr=None):
    """按已编辑数值与原稿证据列出实际部件。不使用文件标识或纸单类别分派。"""
    fields = {f["key"]:f for f in draft.get("fields", []) if isinstance(f,dict) and f.get("key")}
    values = {k:f.get("value") for k,f in fields.items()}
    values.update(draft.get("values") or {})
    ocr = ocr or draft.get("ocr") or {}
    raw_rows = ocr.get("lines", []) if isinstance(ocr,dict) else []
    annotation_rows = _unique(raw_rows + [r for f in fields.values() for r in f.get("evidence",[])])
    proposals = []
    seen = set()
    source_boxes = set()
    raster = None
    loaded_image = False
    openings = [(key, key[:-8], False) for key in fields if key.endswith("_cast_on")]
    openings += [(key, key, True) for key in fields if re.fullmatch(r"extra_cast_\d+",key)]
    for key, prefix, extra in openings:
        f = fields[key]
        proof = _unique(f.get("evidence", []))
        name = re.sub(r"(?:横织)?(?:起针|开针)(?:数)?$", "", str(f.get("label", ""))).strip()
        if not name:
            continue
        name_key = _norm(name)
        if not proof and not _norm(values.get(key)):
            continue
        anchored = {tuple(b) for row in proof if (b := _box(row))}
        if anchored & source_boxes or (extra and not anchored and name_key in seen):
            continue
        seen.add(name_key)
        source_boxes.update(anchored)
        get = lambda suffix: values.get(prefix+"_"+suffix)
        nearby = ""
        if extra:
            nearby = "extra_rib_" + key.rsplit("_",1)[-1]
            items = [key, nearby]
        else:
            items = [k for k in fields if k.startswith(prefix+"_")]
            for alias in fields:
                if re.fullmatch(r"extra_cast_\d+",alias):
                    aboxes={tuple(b) for r in fields[alias].get("evidence",[]) if (b:=_box(r))}
                    if anchored & aboxes:
                        nearby="extra_rib_"+alias.rsplit("_",1)[-1]
                        items.extend((alias,nearby))
                        break
        p = new_piece(name)
        p.update(id=prefix, cast_on=_positive_or_none(values.get(key)),
                 gauge=_positive_or_none(get("gauge")),
                 turns=_positive_or_none(get("body_turns")), quantity=_positive_or_none(get("quantity")),
                 evidence=_unique([r for k in items for r in fields.get(k,{}).get("evidence",[])]))
        for row in proof:
            opening = _raw_opening(row)
            if opening and p["quantity"] is None:
                p["quantity"] = opening[2]
        has_shaping=any(get(k) for k in ("stages","actions_original","arm_groups","neck_edge_sequence",
                                        "outer_edge_sequence","rib_turns","start","finish","process"))
        explicit=any(_plain_clause(p,row,annotation_rows,has_shaping) for row in proof)
        if explicit:
            pass
        elif get("neck_edge_sequence") or get("outer_edge_sequence"):
            try:
                _edge_outline(p,prefix,values,fields)
            except ValueError as exc:
                p["issues"].append(str(exc))
        elif p["cast_on"]:
            turn_key = prefix+"_turns" if values.get(prefix+"_turns") else nearby
            listed = _simple_turns(values.get(turn_key)) if turn_key==nearby else _positive_or_none(values.get(turn_key))
            # “前片2 邻近组织/转数”只描述边口，即使罗纹确实画了闭合框。
            # 对有完整衣片名称的栏目，必须在大轮廓中定位身总转与开针线。
            main_piece = bool(re.search(r"(?:[前后袖裤帽](?:片|幅|身|子)|裤腿|衣身)[-\d左右]*$",name))
            if listed and not p["turns"]:
                if not loaded_image:
                    raster = _load_raster(draft)
                    loaded_image = True
                if not _suggest_strip(p, fields.get(turn_key), listed, raster, annotation_rows, main_piece):
                    p["notes"].append(f"图内标有{listed}转，未找到独立等宽图框。请按原图补边界。")
            if not p["contour_text"]:
                if not loaded_image:
                    raster=_load_raster(draft)
                    loaded_image=True
                cast_boxes=[b for r in proof if (b:=_box(r))]
                rib_key=nearby if extra else prefix+"_rib_turns"
                rib=listed if extra else _positive_or_none(values.get(rib_key))
                traced=None
                if raster is not None and cast_boxes:
                    traced=_printed_outline(raster,dict(box=cast_boxes[0],cast=p["cast_on"]),
                                            p["turns"],annotation_rows,rib,fields.get(rib_key,{}).get("evidence",[]))
                if traced:
                    p.update(geometry_type="runs",contour_text=_compressed(traced["rows"]),turns=len(traced["rows"]))
                    p["evidence"]=_unique(p["evidence"]+traced["proof"])
                    p["notes"].append(f"原图轮廓标定：身段{traced['turns']}转；图顶印线量得约{traced['measured']}针，按纸面{traced['end']}针对齐。")
                    if traced["rib"]:
                        p["notes"].append(f"另有与身段相接的等宽边口{traced['rib']}转，已计入轮廓总转数。")
                        org="".join(_norm(values.get(k)) for k in (prefix+"_rib_structure",prefix+"_rib_original",rib_key))
                        org+="".join(row.get("text","") for row in fields.get(rib_key,{}).get("evidence",[]))
                        specific=re.search(r"珠地|鱼鳞|斜|扭|间色|搬花|提花",org)
                        if "罗纹" in org and not specific and re.search(r"(?<!\d)1\s*[×xX*]\s*1",org):
                            p["f4_rib_turns"]=traced["rib"]
                            p["f4_rib_in_outline"]=True
                    else:
                        p["issues"].append("建议仅含纸面身段；边口转数或独立横框未同时核明。")
                    p["assumptions"].append(f"按原图外缘和独立针数标注估算每转针位；闭线检测半径{traced['grow']}像素。请复核斜边、拐角及文字遮挡处。")
                else:
                    p["issues"].append("尚未从本部件的边线或逐边工艺确定每转针位，请按原图标点或填写逐段边界。")
                    if extra and listed:
                        p["notes"].append(f"邻近的{listed}转是局部组织标注，整片总转数需另核。")
        else:
            p["issues"].append("本部件开针未读清，请核对原图。")
        for suffix in ("start","process","finish"):
            val = get(suffix)
            if val and (suffix=="process" or not get("process")):
                p["notes"].append("工序原文 "+str(val))
        proposals.append(p)
    for row in raw_rows:
        opening = _raw_opening(row)
        if not opening:
            continue
        name, cast, quantity = opening
        b = _box(row)
        if (b and tuple(b) in source_boxes) or _norm(name) in seen:
            continue
        p = new_piece(name)
        p.update(id="ocr_" + str(len(proposals)+1), cast_on=cast, quantity=quantity, evidence=_unique([row]))
        if not _plain_clause(p,row,annotation_rows):
            p["issues"].append("本行可定位起针，请补录本部件总转数与逐段左右边界。")
        seen.add(_norm(name))
        proposals.append(p)
    return proposals
