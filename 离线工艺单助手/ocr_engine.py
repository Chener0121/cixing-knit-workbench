"""离线简体中文 OCR。box 基于原始图像，upright_box 基于 EXIF 摆正后的图像。"""

import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps


def _prepare(image):
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba)
    gray = image.convert("L")
    small_size = tuple(max(1, n // 16) for n in gray.size)
    background = gray.resize(small_size, Image.Resampling.BILINEAR)
    background = background.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(2))
    background = background.resize(gray.size, Image.Resampling.BILINEAR)
    gray = ImageChops.subtract(gray, background, offset=235)
    gray = ImageOps.autocontrast(gray, cutoff=(0.2, 0.2))
    scale = min(2, 3400 / max(gray.size))
    size = tuple(max(1, round(n * scale)) for n in gray.size)
    working = gray.resize(size, Image.Resampling.LANCZOS)
    # 第二次重采样抑制局部对比增强放大的 JPEG 噪点。
    output_scale = min(1.5, 3200 / max(gray.size))
    size = tuple(max(1, round(n * output_scale)) for n in gray.size)
    return working.resize(size, Image.Resampling.LANCZOS)


def _run_windows(image_path):
    powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    helper = Path(__file__).with_name("windows_ocr.ps1")
    if not powershell.is_file() or not helper.is_file():
        raise RuntimeError("离线 OCR 需要 Windows PowerShell 和同目录的 windows_ocr.ps1。")
    args = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(helper), "-InputPath", str(image_path)]
    try:
        result = subprocess.run(args, capture_output=True, timeout=100, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Windows 中文 OCR 超时。") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Windows 中文 OCR 识别失败。{detail}")
    return json.loads(result.stdout.decode("utf-8-sig"))


def _raw_box(box, orientation, width, height):
    def point(u, v):
        if orientation == 2:
            return width - u, v
        if orientation == 3:
            return width - u, height - v
        if orientation == 4:
            return u, height - v
        if orientation == 5:
            return v, u
        if orientation == 6:
            return v, height - u
        if orientation == 7:
            return width - v, height - u
        if orientation == 8:
            return width - v, u
        return u, v

    x0, y0 = point(box[0], box[1])
    x1, y1 = point(box[2], box[3])
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def _join_boundaries(text):
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text).strip()


def recognize(image_path: str) -> dict:
    """识别本地图片，失败抛出异常；Windows OCR 不提供置信度分数。"""
    with Image.open(image_path) as original:
        width, height = original.size
        orientation = original.getexif().get(274, 1)
        upright = ImageOps.exif_transpose(original)
        uw, uh = upright.size
        prepared = _prepare(upright)
    with tempfile.TemporaryDirectory(prefix="cixing_ocr_") as tmp:
        stage = Path(tmp) / "page.png"
        prepared.save(stage)
        result = _run_windows(stage)
    pw, ph = prepared.size

    def in_upright(box):
        return [max(0, math.floor(box[0] * uw / pw)), max(0, math.floor(box[1] * uh / ph)),
                min(uw, math.ceil(box[2] * uw / pw)), min(uh, math.ceil(box[3] * uh / ph))]

    lines = []
    for item in result["lines"]:
        words = []
        for word in item["words"]:
            box = in_upright(word["box"])
            words.append({"text": word["text"], "upright_box": box,
                          "box": _raw_box(box, orientation, width, height), "confidence": None})
        if not words:
            continue
        boxes = [word["upright_box"] for word in words]
        union = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                 max(b[2] for b in boxes), max(b[3] for b in boxes)]
        lines.append({"text": _join_boundaries(item["text"]), "raw_text": item["text"],
                      "box": _raw_box(union, orientation, width, height), "upright_box": union,
                      "confidence": None, "words": words})
    if not lines:
        raise RuntimeError("Windows 中文 OCR 在图片中没有识别到文字。")
    return {"engine": "Windows.Media.Ocr", "language": result["language"], "width": width, "height": height,
            "upright_width": uw, "upright_height": uh, "exif_orientation": orientation,
            "text_angle": result.get("angle"), "lines": lines}
