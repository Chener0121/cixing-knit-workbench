"""把用户在原图上圈的单片边界换算成每转的左右针位。"""
from itertools import groupby
import math

from PIL import Image, ImageDraw, ImageOps


def paper_view(path, points=()):
    if not path:
        return None
    with Image.open(path) as image:
        paper=ImageOps.exif_transpose(image).convert("RGB")
    paper.thumbnail((1500,1250))
    draw=ImageDraw.Draw(paper)
    if len(points)>1:
        draw.line([tuple(p) for p in points], fill="#09695c", width=3)
    for i,(x,y) in enumerate(points,1):
        draw.ellipse((x-4,y-4,x+4,y+4), fill="#a02015", outline="white")
        draw.text((x+6,y-10),str(i),fill="#8d160d",stroke_width=1,stroke_fill="white")
    return paper


def trace_runs(points, cast, turns):
    if not cast or not turns or not 1<=cast<=624 or not 1<=turns<=1024:
        raise ValueError("先填写这片的起针数（1–624）和总转数（每转两行，最多1024转）。")
    if len(points)<4 or len(set(map(tuple,points)))!=len(points):
        raise ValueError("先点起针线的左端、右端，再沿外边缘绕一圈，至少四个不同的点。终点不用重复点起点。")
    x0,y0=points[0]
    dx,dy=points[1][0]-x0, points[1][1]-y0
    length=math.hypot(dx,dy)
    if length<5:
        raise ValueError("起针线两端太近，请放大原图或重新点选。")
    poly=[(((x-x0)*dx+(y-y0)*dy)/length, ((x-x0)*dy-(y-y0)*dx)/length) for x,y in points]
    height=max(y for x,y in poly)
    if height<3 or min(y for x,y in poly)<-1:
        raise ValueError("起针线需位于下边缘，先点左端再点右端，其余边界应位于线上方。")
    edges=list(zip(poly,poly[1:]+poly[:1]))
    def cross(a,b,c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    for i,(a,b) in enumerate(edges):
        for j in range(i+2,len(edges)):
            if i==0 and j==len(edges)-1:
                continue
            c,d=edges[j]
            if cross(a,b,c)*cross(a,b,d)<0 and cross(c,d,a)*cross(c,d,b)<0:
                raise ValueError("轮廓边线相交，请沿衣片边缘依次点选。")
    spans=[]
    for row in range(turns):
        y=(row+.5)*height/turns
        xs=sorted(a[0]+(y-a[1])*(b[0]-a[0])/(b[1]-a[1]) for a,b in edges
                  if min(a[1],b[1])<=y<max(a[1],b[1]))
        if len(xs)%2:
            raise ValueError(f"第 {row+1} 转的原图边线未闭合，请核对标点。")
        occupied=[]
        for a,b in zip(xs[::2],xs[1::2]):
            left=math.ceil(a*cast/length-.5-1e-9)
            right=math.ceil(b*cast/length-.5-1e-9)-1
            if right<left:
                continue
            if occupied and left<=occupied[-1]+1:
                occupied[-1]=right
            else:
                occupied.extend([left,right])
        if not occupied:
            raise ValueError(f"第 {row+1} 转换算后不足一针，请核对顶部和起针线。")
        spans.append(tuple(occupied))
    if sum(r-l+1 for l,r in zip(spans[0][::2],spans[0][1::2]))!=cast:
        raise ValueError("第一转换算宽度与起针数不符，请核对起针线两端和总转数。")
    return "\n".join(",".join(map(str,(sum(1 for _ in items),*edges))) for edges,items in groupby(spans))


def swatch(spans):
    if not spans:
        return None
    left=min(row[0] for row in spans)
    width=max(row[-1] for row in spans)-left+1
    im=Image.new("RGB",(width,len(spans)),"#f4f6f5")
    draw=ImageDraw.Draw(im)
    for r,row in enumerate(spans):
        y=im.height-1-r
        for a,b in zip(row[::2],row[1::2]):
            draw.line((a-left,y,b-left,y),fill="#266c61" if r else "#bd6329")
    factor=min(540/im.width,290/im.height)
    thumbnail=im.resize((max(1,round(im.width*factor)),max(1,round(im.height*factor))),Image.Resampling.NEAREST)
    return ImageOps.expand(thumbnail,border=5,fill="#f4f6f5")
