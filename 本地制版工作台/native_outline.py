"""从逐转针界生成恒强 H3 几何画板。占针区间为 1，区间之间和以外为空针。"""
import hashlib
import io
import os
import re
import struct
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from pds_recipe import _write_stream, contents, grid, tag


TEMPLATES = {
    7: "9bfcedd4fee47d1a0161632ceb6796e3f68d8c878abab0a396dd6a5cb55c39a7",
    12: "51bb05c02fc7c44335de71b7340eaa8cdb569a4a3e0a5597d60745463c1b35c9",
}
LAYERS = ("KNIT","INTARSIA","FUNC_LINE","JACQUARD","REGION","YARN","STITCH","ADDYARN","FBA","SORT","PAT")
WIDTH, HEIGHT = 1024, 2048
ROW_END = struct.pack("<i", -1)


def _geometry(rows, gauge, rows_per_turn):
    if type(gauge) is not int or gauge not in TEMPLATES:
        raise ValueError("请选择 H3 三系统、52 英寸的 7 针或 12 针几何画板。")
    if type(rows_per_turn) is not int or rows_per_turn not in (1, 2):
        raise ValueError("每转在几何画板上可用 1 行或 2 行表示。")
    turns = []
    for limits in rows:
        turn = len(turns) + 1
        if not isinstance(limits, (tuple, list)) or not limits or len(limits) % 2:
            raise ValueError(f"第 {turn} 转需至少一段闭区间，按 [左1, 右1, 左2, 右2, …] 输入。")
        segments = tuple(zip(limits[::2], limits[1::2]))
        previous_right = None
        for left, right in segments:
            if type(left) is not int or type(right) is not int or left > right:
                raise ValueError(f"第 {turn} 转的每段左右边针须是递增或相等的整数。")
            if previous_right is not None and left <= previous_right + 1:
                raise ValueError(f"第 {turn} 转各段须从左到右排列，段间至少留一枚空针。")
            previous_right = right
        turns.append(segments)
        if len(turns)*rows_per_turn > HEIGHT:
            raise ValueError(f"本片超过 {HEIGHT} 个画板源行，请核对转数与每转行数。")
    if not turns:
        raise ValueError("请至少提供一转针界。")
    origin = min(segments[0][0] for segments in turns)
    span = max(segments[-1][1] for segments in turns)-origin+1
    if span>52*gauge:
        raise ValueError(f"本片跨 {span} 针，超过所选 {gauge} 针 52 英寸档的 {52*gauge} 针。")
    offset = 1-origin
    board = []
    for segments in turns:
        aligned = tuple((left + offset, right + offset) for left, right in segments)
        board.extend([aligned] * rows_per_turn)
    return board,offset


def _position(data, name, start=0):
    marker=tag(name)
    return data.index(marker,start)+len(marker)


def _thumb(bounds):
    right=max(segments[-1][1] for segments in bounds)
    picture=Image.new("RGBA",(right,len(bounds)),"white")
    pen=ImageDraw.Draw(picture)
    for y,segments in enumerate(reversed(bounds)):
        for left,end in segments:
            pen.line((left-1,y,end-1,y),fill=(56,219,0,255))
    target=io.BytesIO()
    picture.save(target,"BMP")
    bmp=target.getvalue()
    return struct.pack("<III",*picture.size,len(bmp))+bmp


def _row_cells(segments):
    origin = segments[0][0]
    cells = bytearray(segments[-1][1] - origin + 1)
    for left, right in segments:
        cells[left-origin:right-origin+1] = b"\x01" * (right-left+1)
    return cells


def _fill_blank(data, bounds):
    start=_position(data,"BITMAP",_position(data,"VIEW_TYPE_KNIT"))
    if data[start:start+4]!=ROW_END:
        raise ValueError("母板已有源针格，请检查模板。")
    records=bytearray()
    for y in range(len(bounds),0,-1):
        segments = bounds[y-1]
        cells = _row_cells(segments)
        records.extend(struct.pack("<iii",HEIGHT-y,segments[0][0],len(cells)))
        records.extend(cells)
    data=data[:start]+records+data[start:]
    pos=_position(data,"THUMB")
    if data[pos:pos+12]!=bytes(12) or not data.startswith(tag("DOCDATA"),pos+12):
        raise ValueError("母板缩略图不是恒强原生空画板。")
    return data[:pos]+_thumb(bounds)+data[pos+12:]


def _verify(path, bounds, offset, gauge, rows_per_turn):
    raw=path.read_bytes()
    data=contents(raw)
    machine=_position(data,"MACHINE")
    inches,given_gauge=struct.unpack_from("<2I",data,machine+20)
    systems,=struct.unpack_from("<I",data,machine+36)
    if (inches,given_gauge,systems)!=(52,gauge,3):
        raise ValueError("PDS 回读的机型与所选 H3 三系统针距不符。")
    if struct.unpack_from("<I",data,_position(data,"CXC"))[0] or not data.startswith(
            struct.pack("<4I",12,0,0,0),_position(data,"COMPILEINFO")):
        raise ValueError("几何源画板中出现了不属于本片的工艺单或编译记录。")
    width,height,actual=grid(data,"KNIT")
    if (width,height)!=(WIDTH,HEIGHT):
        raise ValueError("PDS 针格画板宽高与母板不符。")
    digest=hashlib.sha256()
    knit=hashlib.sha256()
    cells=0
    for y,segments in enumerate(bounds,1):
        x,values=actual.pop(y,(0,b""))
        occupied=values.strip(b"\0")
        real_left=x+len(values)-len(values.lstrip(b"\0"))
        if real_left!=segments[0][0] or occupied!=_row_cells(segments):
            raise ValueError(f"第 {y} 个源行的占针区间或空针与给定轮廓不同。")
        for run in re.finditer(b"\x01+",occupied):
            digest.update(struct.pack("<III",y,real_left+run.start(),real_left+run.end()-1))
        knit.update(struct.pack("<III",y,real_left,len(occupied))+occupied)
        cells+=occupied.count(1)
    if any(any(values) for _,values in actual.values()):
        raise ValueError("几何轮廓以外还存在非零针格。")
    for layer in LAYERS[1:]:
        _,_,layer_rows=grid(data,layer)
        if any(any(values) for _,values in layer_rows.values()):
            raise ValueError(f"几何画板的 {layer} 辅助页含非目标数据。")
    return {"path":str(path),"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw),
            "gauge":gauge,"inches":inches,"systems":systems,"turns":len(bounds)//rows_per_turn,
            "board_rows":len(bounds),"rows_per_turn":rows_per_turn,"x_offset":offset,
            "span_needles":max(segments[-1][1] for segments in bounds),"occupied_cells":cells,
            "row_bounds_sha256":digest.hexdigest(),"knit_sha256":knit.hexdigest(),
            "non_target_cells":0,"editable_grid":True,"has_embedded_cxc":False,
            "scope":"恒强针格几何画板；每行1号色码表示占针范围。编织工艺和功能线待制版。"}


def verify_outline_pds(path, rows, gauge, *, rows_per_turn=1):
    """逐个源行核对完整针界、针格及辅助页。返回实际读回的摘要。"""
    bounds,offset=_geometry(rows,gauge,rows_per_turn)
    return _verify(Path(path).resolve(strict=True),bounds,offset,gauge,rows_per_turn)


def write_outline_pds(rows, output_path, gauge, *, rows_per_turn=1):
    """每转允许多个闭区间，如 [-4,-1,2,5]。全片整体平移并保留段间空针。"""
    bounds,offset=_geometry(rows,gauge,rows_per_turn)
    output=Path(output_path).resolve()
    if output.suffix.lower()!=".pds":
        raise ValueError("输出文件必须使用 .pds 扩展名。")
    if output.exists():
        raise FileExistsError(f"目标已存在：{output}")
    template=Path(__file__).resolve().parent/"原生模板"/f"H3_{gauge}G_52_空画板.pds"
    original=template.read_bytes()
    if hashlib.sha256(original).hexdigest()!=TEMPLATES[gauge]:
        raise ValueError("恒强原生空画板与已验证模板不一致。")
    expected=_fill_blank(contents(original),bounds)
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        temp=Path(work)/"轮廓.pds"
        temp.write_bytes(original)
        _write_stream(temp,expected)
        if contents(temp.read_bytes())!=expected:
            raise OSError("复合文档回读内容与准备写入的源画板不符。")
        report=_verify(temp,bounds,offset,gauge,rows_per_turn)
        os.rename(temp,output)  # 在 Windows 上，遇到并发创建的同名文件会报错。
    report["path"]=str(output)
    return report
