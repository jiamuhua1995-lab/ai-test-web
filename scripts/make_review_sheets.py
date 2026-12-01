#!/usr/bin/env python3
"""给每个「用例 × 模型」拼一张审阅图，供人或多模态模型判断生成部分是否合理。

一张审阅图包含：
  上排：原图 | 结果全图（画出原图边界，边界外就是模型生成的部分）
  下排：三处接缝放大（取扩得最多的三条边，橙线标出边界位置）

只看全图会漏掉接缝处的纹理断裂，只看接缝又判断不了语义，所以两者拼在一起。

    python3 scripts/make_review_sheets.py --calib        # 只生成 12 张校准集
    python3 scripts/make_review_sheets.py --all          # 全部 90 张
    python3 scripts/make_review_sheets.py --model 火山   # 指定模型

输出到 review/sheets/sheet_NN.jpg，并写一份 review/sheets_index.json 记录
每张图对应的用例和模型（文件名用序号，避免中文路径在各环节里出岔子）。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "public" / "data"
OUT_DIR = ROOT / "review" / "sheets"
INDEX_PATH = ROOT / "review" / "sheets_index.json"

PANEL_W = 430          # 上排每个面板宽度
PANEL_MAX_H = 900      # 上排最大高度
DETAIL = 430           # 下排每个放大块边长
PAD = 14
LABEL_H = 26
HEAD_H = 56
BG = (22, 27, 34)
FG = (230, 237, 243)
DIM = (150, 165, 180)
MARK = (255, 176, 32)

# 校准集：覆盖 5 个分类、两家厂商、阿里四种场景，并包含两家都跑过的那张图
CALIB: list[tuple[str, str]] = [
    ("001_动漫", "火山"),
    ("018_动物", "火山"),
    ("025_风景", "火山"),
    ("035_静物", "火山"),
    ("045_人像", "火山"),
    ("018_动物", "wanx2.1-A居中等比"),
    ("018_动物", "wanx2.1-D非居中扩图"),
    ("01_人像_影像杂志02-124", "wanx2.1-A居中等比"),
    ("03_动漫_影像杂志02-86", "wanx2.1-B上下扩图"),
    ("07_静物_影像杂志02-16", "wanx2.1-C左右扩图"),
    ("09_风景_影像杂志02-120", "wanx2.1-D非居中扩图"),
    ("10_风景_影像杂志02-117", "wanx2.1-B上下扩图"),
]


def font(size: int) -> ImageFont.FreeTypeFont:
    for p in (
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Songti.ttc",
    ):
        try:
            return ImageFont.truetype(p, size, index=0)
        except Exception:
            continue
    return ImageFont.load_default()


def fit(im: Image.Image, box_w: int, box_h: int) -> Image.Image:
    scale = min(box_w / im.width, box_h / im.height)
    return im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)


def dashed_rect(draw: ImageDraw.ImageDraw, box, color, width=2, dash=9) -> None:
    x0, y0, x1, y1 = box
    for x in range(int(x0), int(x1), dash * 2):
        draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=width)
        draw.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=width)
    for y in range(int(y0), int(y1), dash * 2):
        draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=width)
        draw.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=width)


def seam_sides(frame: list[float]) -> list[tuple[str, float]]:
    """按扩图幅度排序的边：(边名, 该边扩出的比例)"""
    fx, fy, fw, fh = frame
    sides = {
        "上": fy,
        "下": 1.0 - (fy + fh),
        "左": fx,
        "右": 1.0 - (fx + fw),
    }
    return sorted(
        ((k, v) for k, v in sides.items() if v > 0.015),
        key=lambda kv: -kv[1],
    )


def seam_crop(result: Image.Image, frame: list[float], side: str) -> Image.Image:
    """截取跨越某条边界的方块，并在边界处画线"""
    rw, rh = result.size
    fx, fy, fw, fh = frame
    x0, y0 = fx * rw, fy * rh
    x1, y1 = (fx + fw) * rw, (fy + fh) * rh

    size = max(120, min(rw, rh) * 0.26)
    if side == "上":
        cx, cy = (x0 + x1) / 2, y0
    elif side == "下":
        cx, cy = (x0 + x1) / 2, y1
    elif side == "左":
        cx, cy = x0, (y0 + y1) / 2
    else:
        cx, cy = x1, (y0 + y1) / 2

    half = size / 2
    left = max(0, min(rw - size, cx - half))
    top = max(0, min(rh - size, cy - half))
    crop = result.crop((round(left), round(top), round(left + size), round(top + size))).convert("RGB")
    crop = crop.resize((DETAIL, DETAIL), Image.LANCZOS)

    d = ImageDraw.Draw(crop)
    k = DETAIL / size
    if side in ("上", "下"):
        y = (cy - top) * k
        for x in range(0, DETAIL, 16):
            d.line([(x, y), (x + 8, y)], fill=MARK, width=2)
    else:
        x = (cx - left) * k
        for y in range(0, DETAIL, 16):
            d.line([(x, y), (x, y + 8)], fill=MARK, width=2)
    return crop


def build_sheet(case: dict, result: dict, model_name: str) -> Image.Image:
    original = Image.open(DATA / case["original"]).convert("RGB")
    res = Image.open(DATA / result["file"]).convert("RGB")
    frame = result.get("frame") or [0.0, 0.0, 1.0, 1.0]

    o_fit = fit(original, PANEL_W, PANEL_MAX_H)
    r_fit = fit(res, PANEL_W, PANEL_MAX_H)
    top_h = max(o_fit.height, r_fit.height)

    sides = seam_sides(frame)[:3]
    details = [(name, seam_crop(res, frame, name), ratio) for name, ratio in sides]

    sheet_w = PAD * 4 + PANEL_W * 3
    rows_h = top_h + LABEL_H
    detail_h = (DETAIL + LABEL_H) if details else 0
    sheet_h = HEAD_H + rows_h + (PAD + detail_h if details else 0) + PAD

    sheet = Image.new("RGB", (sheet_w, sheet_h), BG)
    d = ImageDraw.Draw(sheet)
    f_head = font(19)
    f_lab = font(15)
    f_dim = font(13)

    # 顶部信息条
    inner_w = frame[2] * res.width
    keep = inner_w / original.width if original.width else 0
    d.text((PAD, 10), f"{case['name']}    模型：{model_name}", font=f_head, fill=FG)
    d.text(
        (PAD, 33),
        f"原图 {original.width}×{original.height}   结果 {res.width}×{res.height}   "
        f"原图内容被缩放到 {keep * 100:.0f}%   扩出的边：{'、'.join(f'{n} {r * 100:.0f}%' for n, r in sides) or '无'}",
        font=f_dim,
        fill=DIM,
    )

    # 上排
    y = HEAD_H
    d.text((PAD, y), "原图", font=f_lab, fill=FG)
    sheet.paste(o_fit, (PAD, y + LABEL_H))

    x2 = PAD * 2 + PANEL_W
    d.text((x2, y), "结果（橙框内是原图，框外为模型生成）", font=f_lab, fill=MARK)
    sheet.paste(r_fit, (x2, y + LABEL_H))
    fx, fy, fw, fh = frame
    dashed_rect(
        d,
        (
            x2 + fx * r_fit.width,
            y + LABEL_H + fy * r_fit.height,
            x2 + (fx + fw) * r_fit.width,
            y + LABEL_H + (fy + fh) * r_fit.height,
        ),
        MARK,
    )

    # 下排：接缝放大
    if details:
        dy = HEAD_H + rows_h + PAD
        for i, (name, crop, ratio) in enumerate(details):
            dx = PAD + i * (DETAIL + PAD)
            d.text((dx, dy), f"接缝放大 · {name}边（橙线=边界，外侧为生成区）", font=f_lab, fill=FG)
            sheet.paste(crop, (dx, dy + LABEL_H))

    return sheet


def main() -> None:
    ap = argparse.ArgumentParser(description="生成扩图审阅图")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--calib", action="store_true")
    ap.add_argument("--model", default=None, help="只生成某个模型 id")
    ap.add_argument("--case", default=None, help="只生成某个用例 id")
    args = ap.parse_args()

    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    names = {m["id"]: m["name"] for m in manifest["models"]}
    cases = {c["id"]: c for c in manifest["cases"]}

    pairs: list[tuple[str, str]] = []
    if args.calib:
        pairs = CALIB
    else:
        for c in manifest["cases"]:
            if args.case and c["id"] != args.case:
                continue
            for r in c["results"]:
                if args.model and r["model"] != args.model:
                    continue
                pairs.append((c["id"], r["model"]))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for old in OUT_DIR.glob("sheet_*.jpg"):
        old.unlink()

    index = []
    n = 0
    for case_id, model_id in pairs:
        case = cases.get(case_id)
        if not case:
            print(f"跳过：找不到用例 {case_id}")
            continue
        result = next((r for r in case["results"] if r["model"] == model_id), None)
        if not result:
            print(f"跳过：{case_id} 没有 {model_id} 的结果")
            continue

        n += 1
        sheet = build_sheet(case, result, names.get(model_id, model_id))
        name = f"sheet_{n:02d}.jpg"
        sheet.save(OUT_DIR / name, "JPEG", quality=92)
        index.append(
            {
                "sheet": name,
                "case": case_id,
                "case_name": case["name"],
                "category": case.get("category", ""),
                "model": model_id,
                "model_name": names.get(model_id, model_id),
                "frame": result.get("frame"),
            }
        )
        print(f"{name}  {case['name']}  ×  {names.get(model_id, model_id)}")

    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n共 {n} 张，输出到 {OUT_DIR}")


if __name__ == "__main__":
    main()
