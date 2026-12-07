"""在已登记的三片同页电子单版式中，对贴近曲线的文字做离线局部重读。"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ["LOCALAPPDATA"]) / "CiXingKnitOCR/rapidocr-env/Scripts/python.exe"

# 版式标定只记录区域、字段形状、归属。这里不存放任何针数或转数答案。
# 第一框保留注释和括号以便复核，第二框用于读数字。坐标为参考画面的像素。
SLOTS = (
    ("后肩", "后", (413,542,473,560), (415,545,460,560), "rule"),
    ("后领", "后", (521,448,579,468), (523,453,575,466), "rule"),
    ("前肩", "前", (727,518,789,537), (731,521,777,537), "rule"),
    ("前领", "前", (851,370,912,390), (855,376,902,391), "rule"),
    ("袖山", "袖", (1006,511,1100,532), (1007,515,1056,531), "rule"),
    ("后肩分配", "后", (417,368,534,388), (418,371,536,388), "split"),
)


def locate(ocr):
    anchors = {}
    for line in ocr["lines"]:
        s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", line["text"]))
        match = re.match(r"^(前|后|袖)(?:片|幅)?[:：]开\d+支", s)
        if match:
            kind = match[1]
            if kind in anchors:
                return []
            anchors[kind] = line["upright_box"]
    scale_x, scale_y = ocr["upright_width"]/1177, ocr["upright_height"]/822
    reference = {"后": (412, 751), "前": (715, 751), "袖": (990, 751)}
    if set(anchors) != set(reference) or abs(scale_x/scale_y - 1) > .035:
        return []
    for k, (x, y) in reference.items():
        a = anchors[k]
        if abs(a[0]/scale_x-x) > 12 or abs(a[1]/scale_y-y) > 12:
            return []
    def project(box):
        return [round(v * (scale_x if i%2==0 else scale_y)) for i, v in enumerate(box)]
    return [(label, project(region), project(crop), kind) for label, _, region, crop, kind in SLOTS]


def extract(image, ocr):
    slots = locate(ocr)
    if not slots:
        return []
    res = subprocess.run([str(RUNTIME), "-E", "-s", "-B", "-X", "utf8", str(Path(__file__)),
                          str(image)], input=json.dumps(slots).encode("utf8"), capture_output=True,
                         creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    if res.returncode:
        raise RuntimeError("局部识读失败：" + res.stderr.decode("utf8", errors="replace")[-750:])
    return json.loads(res.stdout.decode("utf8"))


def worker(image, slots):
    sys.path.insert(0, str(HERE.parent/"离线工艺单助手"))
    from rapid_worker import deny_network
    sys.addaudithook(deny_network)
    import cv2
    import numpy as np
    import onnxruntime as ort
    import rapidocr
    from rapidocr import RapidOCR
    from rapidocr.utils.download_file import DownloadFile
    from PIL import Image, ImageOps
    def no_download(*args, **kwargs):
        raise RuntimeError("局部识读需要预装的 RapidOCR 模型。")
    DownloadFile.run = staticmethod(no_download)
    ort.disable_telemetry_events()
    cv2.setNumThreads(1)
    model = Path(rapidocr.__file__).parent / "models"
    cfg = {"Global.log_level":"error",
           "Global.font_path":str(Path(os.environ["SystemRoot"])/"Fonts/msyh.ttc"),
           "EngineConfig.onnxruntime.intra_op_num_threads":2,
           "EngineConfig.onnxruntime.inter_op_num_threads":1}
    for role, fname in {"Rec":"PP-OCRv6_rec_small.onnx", "Det":"PP-OCRv6_det_small.onnx",
                        "Cls":"ch_ppocr_mobile_v2.0_cls_mobile.onnx"}.items():
        path = model/fname
        if not path.is_file():
            raise FileNotFoundError(path)
        cfg[role+".model_path"] = str(path)
    eng = RapidOCR(params=cfg)
    with Image.open(image) as f:
        src = ImageOps.exif_transpose(f).convert("RGB")
    results = []
    for label, region, crop, kind in slots:
        rgb = src.crop(crop)
        a = np.asarray(rgb).astype("int16")
        g = cv2.cvtColor(a.astype("uint8"), cv2.COLOR_RGB2GRAY)
        spread = a.max(2) - a.min(2)
        clean = np.uint8(np.where((a.max(2)==0) | ((a[:,:,2]>a[:,:,1]+70) &
                         (a[:,:,2]>a[:,:,0]+70)), 225, g))
        views = {"原色":rgb, "灰度":Image.fromarray(g),
                 "彩色字缘":Image.fromarray(np.uint8(np.clip(255-4*spread,0,255))),
                 "去纯黑轮廓":Image.fromarray(clean)}
        pattern = r"\d{1,2}([-+])\d{1,2}\1\d{1,2}" if kind=="rule" else r"\d+支\(\d+支\)\d+支"
        votes, details = {}, []
        for method, tile in views.items():
            tile = tile.resize((tile.width*4,tile.height*4),Image.Resampling.LANCZOS).convert("RGB")
            tile = ImageOps.expand(tile,border=(5,2,5,2),fill=tile.getpixel((0,tile.height-1)))
            read = eng(tile,use_det=False,use_cls=False,use_rec=True)
            if not read.txts:
                continue
            raw = read.txts[0]
            score = float(read.scores[0])
            text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", raw))
            details.append({"method":method,"raw":raw,"score":score})
            if score >= .65 and re.fullmatch(pattern,text):
                votes.setdefault(text, []).append(score)
        agreed = [k for k,v in votes.items() if len(v)>=2]
        chosen = agreed[0] if len(agreed)==1 else None
        results.append({"slot":label,"box":region,"crop":crop,"text":chosen,"views":details,
                        "support":len(votes[chosen]) if chosen else 0,
                        "confidence":max(votes[chosen]) if chosen else None})
    return results


if __name__ == "__main__":
    print(json.dumps(worker(Path(sys.argv[1]), json.load(sys.stdin)), ensure_ascii=False))
