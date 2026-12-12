#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Crop a region from an image or PDF page using normalized 0-1 coordinates."""

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True

try:
    import fitz
except ImportError:
    sys.exit("需要 PyMuPDF：pip install pymupdf")


def draw_grid_on_page(page, step=0.1):
    width, height = page.rect.width, page.rect.height
    count = round(1 / step)
    for k in range(1, count):
        frac = k * step
        x, y = width * frac, height * frac
        major = abs(frac * 10 - round(frac * 10)) < 1e-6
        line_w, alpha = (0.5, 0.6) if major else (0.3, 0.35)
        fontsize = 7 if major else 6
        label = f"{frac:.2f}".rstrip("0").rstrip(".")

        page.draw_line((x, 0), (x, height), color=(1, 0, 0), width=line_w, stroke_opacity=alpha)
        page.draw_line((0, y), (width, y), color=(1, 0, 0), width=line_w, stroke_opacity=alpha)
        page.insert_text((x + 2, 9), label, fontsize=fontsize, color=(1, 0, 0))
        page.insert_text((2, y - 2), label, fontsize=fontsize, color=(1, 0, 0))


def main():
    parser = argparse.ArgumentParser(description="Crop an image or PDF page by normalized 0-1 box")
    parser.add_argument("src", help="Image file or paper.pdf")
    parser.add_argument("box", nargs="*", type=float, help="x0 y0 x1 y1 in [0, 1]")
    parser.add_argument("--page", type=int, help="1-based PDF page number")
    parser.add_argument("--grid", action="store_true", help="Overlay coordinate grid")
    parser.add_argument("--step", type=float, default=0.1, help="Grid step size")
    parser.add_argument("--dpi", type=int, help="PDF render DPI (default 220, or 110 with --grid)")
    parser.add_argument("-o", "--out", help="Output PNG path")
    args = parser.parse_intermixed_args()

    src = Path(args.src)
    if args.box and len(args.box) != 4:
        sys.exit("坐标要四个数：x0 y0 x1 y1")

    x0, y0, x1, y1 = args.box if args.box else (0.0, 0.0, 1.0, 1.0)
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        sys.exit("坐标要满足 0 ≤ x0 < x1 ≤ 1、0 ≤ y0 < y1 ≤ 1")

    if src.suffix.lower() == ".pdf":
        if not args.page:
            sys.exit("PDF 要给 --page")
        doc = fitz.open(str(src))
        page = doc[args.page - 1]
        if args.grid:
            draw_grid_on_page(page, args.step)

        width, height = page.rect.width, page.rect.height
        clip = fitz.Rect(x0 * width, y0 * height, x1 * width, y1 * height)
        dpi = args.dpi or (110 if args.grid else 220)

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from extract_figures import figures_dir

        fig_dir = figures_dir(src.parent)
        suffix = "-grid" if args.grid else ""
        default_out = (fig_dir if fig_dir.is_dir() else src.parent) / f"page-{args.page:02d}{suffix}.png"
        out = Path(args.out) if args.out else default_out
        page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), clip=clip, alpha=False).save(str(out))
    else:
        doc = fitz.open(str(src))
        page = doc[0]
        width, height = page.rect.width, page.rect.height
        if args.grid:
            pdf = fitz.open()
            grid_page = pdf.new_page(width=width, height=height)
            grid_page.insert_image(grid_page.rect, filename=str(src))
            draw_grid_on_page(grid_page, args.step)
            page = grid_page

        clip = fitz.Rect(x0 * width, y0 * height, x1 * width, y1 * height)
        tag = "-grid" if args.grid else "-crop"
        out = Path(args.out) if args.out else src.with_name(src.stem + tag + ".png")
        zoom = max(1.0, min(3.0, 900 / max(clip.width, 1)))
        page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False).save(str(out))

    print(out)


if __name__ == "__main__":
    main()
