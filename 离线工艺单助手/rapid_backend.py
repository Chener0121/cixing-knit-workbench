"""为离线工艺单助手调用已安装的 RapidOCR 环境。"""

import json
import os
import subprocess
from pathlib import Path


def recognize(image_path: str) -> dict:
    """返回原图及 EXIF 摆正坐标、逐行识别文字和模型实际置信度。"""
    python = Path(os.environ["LOCALAPPDATA"]) / "CiXingKnitOCR/rapidocr-env/Scripts/python.exe"
    worker = Path(__file__).with_name("rapid_worker.py")
    if not python.is_file():
        raise RuntimeError(f"未找到本地 RapidOCR 运行环境：{python}")
    source = Path(image_path).resolve(strict=True)
    args = [str(python), "-E", "-s", "-B", "-X", "utf8", str(worker), str(source)]
    try:
        run = subprocess.run(args, capture_output=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("本地 RapidOCR 识别超过 180 秒。") from exc
    if run.returncode:
        reason = run.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"本地 RapidOCR 识别失败。{reason[-1400:]}")
    return json.loads(run.stdout.decode("utf-8-sig"))
