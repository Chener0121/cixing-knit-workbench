"""从 TCXWW3033 设计原稿重建四色参考格图。运行方式见同目录的使用说明。"""

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


OUTPUT = Path(__file__).resolve().parent
SOURCE = Path("E:/cixingzb/2399e6e45272b6e7ec584e28dde87f88.jpg")
STEM = "TCXWW3033_前片熊图_180x107"
COLORS = np.array(
    [(56, 219, 0), (244, 247, 246), (7, 10, 13), (175, 201, 204)],
    dtype=np.uint8,
)
GRID = (180, 107)


def extract_grid(source_path):
    with Image.open(source_path) as source:
        if source.size != (3509, 2481):
            raise ValueError("请使用原始 3509 × 2481 像素的设计稿。")
        # 设计图按 1800×1273 的显示坐标标定，实际取色读取原始 JPEG。
        x_scale, y_scale = source.width / 1800, source.height / 1273
        left, right = round(670 * x_scale), round(993 * x_scale)
        top, bottom = round(706 * y_scale), round(1033 * y_scale)
        rgb = np.asarray(source.convert("RGB").crop((left, top, right, bottom)))

    # 两侧补纱色 A，排除袖线、衣片外轮廓、右侧文字和罗纹线条。
    source_rgb = rgb.copy()
    source_rgb[:, : round(702 * x_scale) - left] = COLORS[0]
    source_rgb[:, round(963 * x_scale) - left :] = COLORS[0]
    values = source_rgb.astype(np.int32)

    # 红色引线局部遮挡原图。向周围扩张 3 像素以覆盖 JPEG 彩边，
    # 再从同一列上下最近的可见原像素补齐。
    red, green, blue = values.transpose(2, 0, 1)
    annotation = (red - green > 55) & (red - blue > 55)
    mask = Image.fromarray(annotation.astype(np.uint8) * 255)
    mask = np.asarray(mask.filter(ImageFilter.MaxFilter(7))) != 0
    for column in np.flatnonzero(mask.any(axis=0)):
        missing = np.flatnonzero(mask[:, column])
        visible = np.flatnonzero(~mask[:, column])
        insertion = np.searchsorted(visible, missing)
        above = visible[np.maximum(insertion - 1, 0)]
        below = visible[np.minimum(insertion, len(visible) - 1)]
        nearest = np.where(missing - above <= below - missing, above, below)
        values[missing, column] = values[nearest, column]

    distances = ((values[:, :, None] - COLORS[None, None, :]) ** 2).sum(axis=3)
    labels = np.argmin(distances, axis=2)
    # 按覆盖面积投票，每格只留一种纱色。
    coverage = []
    for index in range(len(COLORS)):
        plane = Image.fromarray(np.uint8(labels == index) * 255)
        coverage.append(np.asarray(plane.resize(GRID, Image.Resampling.BOX)))
    return np.argmax(coverage, axis=0).astype(np.uint8)


def save_outputs(labels):
    indexed = Image.new("P", GRID)
    indexed.putdata(labels.ravel().tolist())
    indexed.putpalette(COLORS.flatten().tolist() + [0] * (256 * 3 - COLORS.size))
    for suffix in (".png", ".bmp"):
        indexed.save(OUTPUT / (STEM + suffix))

    # 供工艺师点数的十格线预览。纵坐标从衣脚向上，横坐标从图面左侧向右。
    cell = 6
    margin_left, margin_top = 34, 22
    width, height = GRID
    canvas_size = (margin_left + width * cell + 12, margin_top + height * cell + 14)
    preview = Image.new("RGB", canvas_size, "white")
    enlarged = indexed.convert("RGB").resize((width * cell, height * cell), Image.Resampling.NEAREST)
    preview.paste(enlarged, (margin_left, margin_top))
    draw = ImageDraw.Draw(preview)
    for needle in range(10, width + 1, 10):
        x = margin_left + needle * cell - 1
        draw.line((x, margin_top, x, margin_top + height * cell - 1), fill=(106, 123, 125))
        draw.text((x, 4), str(needle), anchor="mt", fill="black")
    for row in range(10, height + 1, 10):
        y = margin_top + (height - row) * cell
        draw.line((margin_left, y, margin_left + width * cell - 1, y), fill=(106, 123, 125))
        draw.text((margin_left - 5, y), str(row), anchor="rm", fill="black")
    draw.text((margin_left - 5, margin_top + (height - 1) * cell), "1", anchor="rm", fill="black")
    draw.text((margin_left + 2, 4), "1", anchor="mt", fill="black")
    preview.save(OUTPUT / "TCXWW3033_熊图读格预览.png")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, default=SOURCE, help="TCXWW3033 设计稿 JPG 的路径")
    save_outputs(extract_grid(parser.parse_args().source))
