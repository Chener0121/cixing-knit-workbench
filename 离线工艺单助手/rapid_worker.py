"""在独立的 RapidOCR Python 环境内辨识本地图像；标准输出为 UTF-8 JSON。"""

import sys


def deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.getnameinfo",
                 "socket.gethostbyname", "socket.gethostbyaddr", "socket.sendto", "socket.sendmsg"}:
        raise PermissionError("离线 OCR 禁止联网或域名查询")


if __name__ == "__main__":
    sys.addaudithook(deny_network)

import contextlib
import json
import math
import os
from importlib.metadata import version
from pathlib import Path
from time import perf_counter


def recognize_local(image_path):
    import cv2
    import onnxruntime as ort
    import rapidocr
    from PIL import Image, ImageOps
    from rapidocr import RapidOCR
    from rapidocr.utils.download_file import DownloadFile

    from ocr_engine import _raw_box

    def refuse_download(*args, **kwargs):
        raise RuntimeError("离线 OCR 所需模型、字典或字体缺失，已停止识别。")

    # 软件自带识别模型中包含汉字字典。显式指定所有本地模型，同时关闭包内下载入口。
    DownloadFile.run = staticmethod(refuse_download)
    ort.disable_telemetry_events()
    cv2.setNumThreads(1)
    model_dir = Path(rapidocr.__file__).parent / "models"
    models = {"Det": "PP-OCRv6_det_small.onnx",
              "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
              "Rec": "PP-OCRv6_rec_small.onnx"}
    params = {"Global.log_level": "error", "Global.return_word_box": True,
              "Global.max_side_len": 2200, "Det.limit_type": "max", "Det.limit_side_len": 1920,
              "EngineConfig.onnxruntime.intra_op_num_threads": 4,
              "EngineConfig.onnxruntime.inter_op_num_threads": 1}
    for role, filename in models.items():
        local = model_dir / filename
        if not local.is_file():
            raise RuntimeError(f"缺少本地模型 {filename}")
        params[f"{role}.model_path"] = str(local)
    fonts = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
    for filename in ("msyh.ttc", "simsun.ttc", "arial.ttf"):
        if (fonts / filename).is_file():
            params["Global.font_path"] = str(fonts / filename)
            break

    with Image.open(image_path) as source:
        width, height = source.size
        orientation = source.getexif().get(274, 1)
        upright = ImageOps.exif_transpose(source)
        if "A" in upright.getbands() or "transparency" in upright.info:
            rgba = upright.convert("RGBA")
            upright = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba)
        upright = upright.convert("RGB")
    uw, uh = upright.size
    began = perf_counter()
    engine = RapidOCR(params=params)
    results = engine(upright)
    if not results.txts:
        raise RuntimeError("RapidOCR 在图片中没有识别到文字。")

    def make_item(text, confidence, quad):
        xs, ys = zip(*quad)
        upright_box = [max(0, math.floor(min(xs))), max(0, math.floor(min(ys))),
                       min(uw, math.ceil(max(xs))), min(uh, math.ceil(max(ys)))]
        return {"text": str(text), "confidence": float(confidence),
                "upright_box": upright_box, "box": _raw_box(upright_box, orientation, width, height)}

    lines = []
    for index, (text, score, quad) in enumerate(zip(results.txts, results.scores, results.boxes)):
        line = make_item(text, score, quad)
        line["raw_text"] = str(text)
        line["words"] = [make_item(word, prob, points) for word, prob, points in results.word_results[index]
                         if points is not None and word]
        lines.append(line)
    return {"engine": "RapidOCR", "engine_version": version("rapidocr"), "runtime": "ONNX Runtime CPU",
            "runtime_version": ort.__version__, "models": models, "language": "zh-Hans",
            "width": width, "height": height, "exif_orientation": orientation,
            "upright_width": uw, "upright_height": uh, "text_angle": None,
            "inference_seconds": round(perf_counter() - began, 3), "lines": lines}


if __name__ == "__main__":
    try:
        with contextlib.redirect_stdout(sys.stderr):
            answer = recognize_local(sys.argv[1])
        print(json.dumps(answer, ensure_ascii=False, allow_nan=False))
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
