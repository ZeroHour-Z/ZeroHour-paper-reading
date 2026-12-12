#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extract figures and tables from paper.pdf and write figures/index.md."""

import argparse
import difflib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.dont_write_bytecode = True

try:
    import fitz
except ImportError:
    sys.exit("需要 PyMuPDF：pip install pymupdf")

NUM = r"([A-Z]?\d+(?:\.\d+)?|S\d+)"
FIG_STRICT = re.compile(r"^\s*(?:Figure|FIGURE|Fig\.|FIG\.|Fig)\s*" + NUM + r"\s*(?:[:.|：]|\s[-–—]\s)")
FIG_LOOSE = re.compile(r"^\s*(?:Figure|FIGURE|Fig\.|FIG\.)\s*" + NUM + r"\b")
TAB_STRICT = re.compile(r"^\s*(?:Table|TABLE|Tab\.)\s*([A-Z]?\d+(?:\.\d+)?|[IVXL]+|S\d+)\s*(?:[:.|：]|\s[-–—]\s|$)")
TAB_LOOSE = re.compile(r"^\s*(?:Table|TABLE)\s*([A-Z]?\d+(?:\.\d+)?|[IVXL]+|S\d+)\b")
HEAD_RE = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[A-Z](?:\.\d+)*\.|[IVX]+\.)\s+[A-Z]")

SEED = 65
GAP = 55
BRIDGE_GAP = 95
MAX_PX = 2400

FORMAT_CMDS = re.compile(
    r"\\(?:textbf|textit|emph|texttt|textsc|textrm|textsf|textnormal|mathrm|mathbf|mathit|bm|"
    r"boldsymbol|xspace|protect|ensuremath|small|large|Large|footnotesize|normalsize|bf|it|rm|sc)\b\*?"
)
GREEK_CMDS = {
    "pi": "π", "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ",
    "epsilon": "ε", "lambda": "λ", "mu": "μ", "sigma": "σ", "tau": "τ",
    "phi": "φ", "omega": "ω", "theta": "θ", "rho": "ρ",
}

MARK = ".kelip-paper-reading"
OLD_MARK = ".paper-reading-agent"


def clean(text):
    return re.sub(r"[\ud800-\udfff]", "", text)


class Line:
    __slots__ = ("rect", "text", "size", "block", "idx", "bold", "gap")

    def __init__(self, rect, text, size, block, idx, bold, gap=0.0):
        self.rect = rect
        self.text = text
        self.size = size
        self.block = block
        self.idx = idx
        self.bold = bold
        self.gap = gap


def is_bold(span):
    return bool(span["flags"] & 16) or bool(re.search(r"Bold|Bd|Medi|Semi|Heavy|Black|\.B$", span["font"]))


def page_lines(page):
    out = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for idx, line in enumerate(block["lines"]):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = clean("".join(s["text"] for s in line["spans"]).strip())
            size = max(s["size"] for s in spans)
            xs = sorted((s["bbox"][0], s["bbox"][2]) for s in spans)
            gap = max([b[0] - a[1] for a, b in zip(xs, xs[1:])], default=0.0)
            out.append(Line(fitz.Rect(line["bbox"]), text, size, block["number"], idx, is_bold(spans[0]), gap))
    return out


def norm_rect(rect):
    r = fitz.Rect(min(rect.x0, rect.x1), min(rect.y0, rect.y1), max(rect.x0, rect.x1), max(rect.y0, rect.y1))
    # Prevent zero-height/width lines (rules, axes) from being treated as empty rects by PyMuPDF.
    if r.height < 0.5:
        r.y1 = r.y0 + 0.5
    if r.width < 0.5:
        r.x1 = r.x0 + 0.5
    return r


def raw_graphics(page):
    rects = [("img", fitz.Rect(info["bbox"])) for info in page.get_image_info()]
    try:
        rects += [("path", fitz.Rect(d["rect"])) for d in page.get_drawings()]
    except Exception:
        pass
    try:
        rects += [("shade", fitz.Rect(bb)) for k, bb in page.get_bboxlog() if k == "fill-shade"]
    except Exception:
        pass
    return rects


class Doc:
    def __init__(self, doc):
        self.doc = doc
        self.lines = {}
        sizes, sample = Counter(), []
        for pno, page in enumerate(doc):
            self.lines[pno] = page_lines(page)
            if pno < 12:
                for ln in self.lines[pno]:
                    sizes[round(ln.size, 1)] += len(ln.text)
                    sample.append(ln)

        self.body = sizes.most_common(1)[0][0] if sizes else 10.0
        width = doc[0].rect.width
        body_lines = [l for l in sample if abs(l.size - self.body) < 0.6 and len(l.text) > 40]
        if body_lines:
            widths = sorted(l.rect.width for l in body_lines)
            self.two_col = widths[len(widths) // 2] < 0.5 * width
            xs0 = sorted(l.rect.x0 for l in body_lines)
            xs1 = sorted(l.rect.x1 for l in body_lines)
            self.left = xs0[max(0, len(xs0) // 20)]
            self.right = xs1[min(len(xs1) - 1, len(xs1) * 19 // 20)]
        else:
            self.two_col = False
            self.left = 0.08 * width
            self.right = 0.92 * width

        self.text_w = self.right - self.left
        self.col_w = self.text_w / 2 if self.two_col else self.text_w
        self.mid = (self.left + self.right) / 2
        self._gcache = {}
        self._detect_margins()

    def _detect_margins(self):
        n_pages = len(self.doc)
        height = self.doc[0].rect.height
        top, bot = defaultdict(set), defaultdict(set)
        imgs = Counter()

        def norm_key(ln):
            txt = ln.text.strip()
            # Only consider text with letters (headers/titles) or pure integer page numbers.
            if sum(c.isalpha() for c in txt) < 3 and not re.fullmatch(r"\d{1,4}", txt):
                return None
            return re.sub(r"\d+", "#", txt)[:60]

        for pno, page in enumerate(self.doc):
            for ln in self.lines[pno]:
                key = norm_key(ln)
                if not key:
                    continue
                if ln.rect.y1 < 0.13 * height:
                    top[key].add(pno)
                elif ln.rect.y0 > 0.87 * height:
                    bot[key].add(pno)
            for info in page.get_image_info():
                imgs[tuple(round(v) for v in info["bbox"])] += 1

        need = max(3, 0.3 * n_pages)

        def typical_y(keys, is_top):
            pos = defaultdict(list)
            for pno in range(n_pages):
                for ln in self.lines[pno]:
                    k = norm_key(ln)
                    in_band = (ln.rect.y1 < 0.13 * height) if is_top else (ln.rect.y0 > 0.87 * height)
                    if k in keys and in_band:
                        pos[k].append((pno, round(ln.rect.y1 if is_top else ln.rect.y0)))
            out = {}
            for k, pairs in pos.items():
                best_y = Counter(y for _, y in pairs).most_common(1)[0][0]
                matched_pages = {p for p, y in pairs if abs(y - best_y) <= 3}
                if len(matched_pages) >= need:
                    out[k] = best_y
            return out

        top_y = typical_y({k for k, ps in top.items() if len(ps) >= need}, True)
        bot_y = typical_y({k for k, ps in bot.items() if len(ps) >= need}, False)

        self.hb, self.ft = {}, {}
        for pno in range(n_pages):
            ys = [l.rect.y1 for l in self.lines[pno] if norm_key(l) in top_y and abs(l.rect.y1 - top_y[norm_key(l)]) <= 3]
            yb = [l.rect.y0 for l in self.lines[pno] if norm_key(l) in bot_y and abs(l.rect.y0 - bot_y[norm_key(l)]) <= 3]
            self.hb[pno] = max(ys) + 8 if ys else 0
            self.ft[pno] = min(yb) - 4 if yb else height
        self.decor = {k for k, c in imgs.items() if c >= need}

    def graphics(self, pno):
        if pno not in self._gcache:
            self._gcache[pno] = self._collect_graphics(pno)
        return self._gcache[pno]

    def _collect_graphics(self, pno):
        page = self.doc[pno]
        width, height = page.rect.width, page.rect.height
        out = []
        for kind, r in raw_graphics(page):
            if abs(r.x1 - r.x0) < 0.5 and abs(r.y1 - r.y0) < 0.5:
                continue
            if kind == "img" and tuple(round(v) for v in r) in self.decor:
                continue
            r = norm_rect(r)
            if r.width > 0.95 * width and r.height > 0.95 * height:
                continue
            if r.y1 <= self.hb[pno] or r.y0 >= self.ft[pno]:
                continue
            r = r & page.rect
            if not r.is_empty:
                out.append(r)
        return out

    def span_for(self, cap, pno=None, up=None):
        width = self.doc[0].rect.width
        full = (max(0.0, self.left - 24), min(width, self.right + 24))
        if not self.two_col:
            if cap.width < 0.7 * self.text_w and (abs(cap.x0 - self.left) < 12) != (abs(cap.x1 - self.right) < 12):
                return max(0.0, cap.x0 - 18), min(width, cap.x1 + 18)
            return full
        if cap.width > 0.62 * self.text_w or (cap.x0 < self.mid - 10 and cap.x1 > self.mid + 10):
            return full
        # Handle two-column figure* with a short single-line caption.
        if pno is not None and up is not None:
            for g in self.graphics(pno):
                if g.x0 < self.mid - 10 and g.x1 > self.mid + 10:
                    if up and g.y0 < cap.y0 and 0 <= cap.y0 - g.y1 <= SEED + 20:
                        return full
                    if not up and g.y1 > cap.y1 and 0 <= g.y0 - cap.y1 <= SEED + 20:
                        return full
        if (cap.x0 + cap.x1) / 2 < self.mid:
            return full[0], self.mid
        return self.mid, full[1]

    def obstacle(self, ln):
        text = ln.text
        if abs(ln.size - self.body) <= 1.0 and ln.rect.width >= 0.6 * self.col_w and len(text) >= 15 and ln.gap < 1.5 * ln.size:
            return True
        if HEAD_RE.match(text) and len(text) < 90 and ln.size >= self.body - 0.5:
            return True
        return ln.size > self.body + 1.5 and len(text.strip()) > 2


def hov(rect, span):
    x0, x1 = span
    return min(rect.x1, x1) - max(rect.x0, x0) > min(10, 0.3 * max(rect.width, 1))


def in_span(rect, span):
    x0, x1 = span
    overlap = min(rect.x1, x1) - max(rect.x0, x0)
    return overlap > 0 and (overlap >= 0.5 * rect.width or overlap >= 0.8 * (x1 - x0))


def union(rects):
    r = fitz.Rect(rects[0])
    for x in rects[1:]:
        r |= x
    return r


def caption_rect(lines, cap_line):
    group = [l for l in lines if l.block == cap_line.block and l.idx >= cap_line.idx]
    rect = union([l.rect for l in group])
    while True:
        nxt = [
            l for l in lines
            if l not in group
            and 0 <= l.rect.y0 - rect.y1 < 0.6 * cap_line.size
            and abs(l.size - cap_line.size) < 0.6
            and min(l.rect.x1, rect.x1) - max(l.rect.x0, rect.x0) > 0
        ]
        if not nxt:
            return rect, group
        for l in nxt:
            group.append(l)
            rect |= l.rect


def grow(graphics, anchor, up, bridge_lines=()):
    ordered = sorted(graphics, key=(lambda g: -g.y1) if up else (lambda g: g.y0))
    if not ordered:
        return None
    first = ordered[0]
    if (anchor - first.y1 if up else first.y0 - anchor) > SEED:
        return None

    selected = [first]
    edge = first.y0 if up else first.y1
    for g in ordered[1:]:
        dist = (edge - g.y1) if up else (g.y0 - edge)
        if dist <= GAP:
            selected.append(g)
            edge = min(edge, g.y0) if up else max(edge, g.y1)
        elif dist <= BRIDGE_GAP:
            lo, hi = (g.y1, edge) if up else (edge, g.y0)
            if any(lo - 4 <= l.rect.y0 and l.rect.y1 <= hi + 4 for l in bridge_lines):
                selected.append(g)
                edge = min(edge, g.y0) if up else max(edge, g.y1)
            else:
                break
        else:
            break
    return union(selected)


def figure_region(doc_info, pno, cap, cap_lines, up, blocked=(), other_caps=()):
    page = doc_info.doc[pno]
    lines = doc_info.lines[pno]
    span = doc_info.span_for(cap, pno=pno, up=up)
    x0, x1 = span

    graphics = []
    for g in doc_info.graphics(pno):
        if not in_span(g, span):
            continue
        g = fitz.Rect(max(g.x0, x0), g.y0, min(g.x1, x1), g.y1)
        if any((g & b).get_area() > 0.3 * max(g.get_area(), 1) for b in blocked):
            continue
        if up and g.y0 < cap.y0 - 2 and g.y1 <= cap.y0 + 6:
            graphics.append(fitz.Rect(g.x0, g.y0, g.x1, min(g.y1, cap.y0 - 0.5)))
        elif not up and g.y1 > cap.y1 + 2 and g.y0 >= cap.y1 - 6:
            graphics.append(fitz.Rect(g.x0, max(g.y0, cap.y1 + 0.5), g.x1, g.y1))

    side = [
        l for l in lines
        if l not in cap_lines
        and hov(l.rect, span)
        and (l.rect.y1 <= cap.y0 + 1 if up else l.rect.y0 >= cap.y1 - 1)
    ]

    obstacles = []
    for line in side:
        if not doc_info.obstacle(line):
            continue
        v_spans = [g for g in graphics if g.y0 < line.rect.y0 - 1 and g.y1 > line.rect.y1 + 1]
        if any(hov(line.rect, (g.x0, g.x1)) for g in v_spans):
            continue
        # Text flanked by left/right plot spines sits inside a subplot frame.
        if any(g.x0 <= line.rect.x0 + 2 for g in v_spans) and any(g.x1 >= line.rect.x1 - 2 for g in v_spans):
            continue
        is_body_or_head = (
            abs(line.size - doc_info.body) <= 1.0
            and line.rect.width >= 0.6 * doc_info.col_w
            and len(line.text) >= 15
            and line.gap < 1.5 * line.size
        ) or bool(HEAD_RE.match(line.text))
        if not is_body_or_head:
            has_above = any(0 <= line.rect.y0 - g.y1 <= 60 for g in graphics)
            has_below = any(0 <= g.y0 - line.rect.y1 <= 60 for g in graphics)
            at_col_left = min(abs(line.rect.x0 - doc_info.left), abs(line.rect.x0 - doc_info.mid)) <= 18
            if (has_above and has_below) or (not at_col_left and any(0 <= g.y0 - line.rect.y1 <= 24 for g in graphics)):
                continue
        obstacles.append(line)

    tabs = [b for b in blocked if in_span(b, span)]
    other = [c for c in other_caps if hov(c, span)]
    non_obst = [l for l in side if l not in obstacles and not any(l.rect.intersects(b) for b in tabs)]

    if up:
        limit = max(
            [o.rect.y1 for o in obstacles]
            + [b.y1 for b in tabs if b.y1 <= cap.y0]
            + [c.y1 for c in other if c.y1 <= cap.y0 + 1],
            default=doc_info.hb[pno],
        )
        clipped = []
        for g in graphics:
            if g.y0 >= limit - 1:
                clipped.append(g)
            elif g.y1 > limit + 4 and (g.y1 - limit) >= 0.7 * max(g.height, 1):
                clipped.append(fitz.Rect(g.x0, limit, g.x1, g.y1))
        graphics = clipped
        bb = grow(graphics, cap.y0, True, [l for l in non_obst if l.rect.y0 >= limit - 1])
    else:
        limit = min(
            [o.rect.y0 for o in obstacles]
            + [b.y0 for b in tabs if b.y0 >= cap.y1]
            + [c.y0 for c in other if c.y0 >= cap.y1 - 1],
            default=doc_info.ft[pno],
        )
        clipped = []
        for g in graphics:
            if g.y1 <= limit + 1:
                clipped.append(g)
            elif g.y0 < limit - 4 and (limit - g.y0) >= 0.7 * max(g.height, 1):
                clipped.append(fitz.Rect(g.x0, g.y0, g.x1, limit))
        graphics = clipped
        bb = grow(graphics, cap.y1, False, [l for l in non_obst if l.rect.y1 <= limit + 1])

    if bb is None:
        return None

    absorbed = set()
    col_left = doc_info.left if x0 < doc_info.mid else doc_info.mid
    for _ in range(4):
        expanded = bb + (-16, -16, 16, 16)
        added = False
        for line in non_obst:
            if id(line) in absorbed or not line.rect.intersects(expanded):
                continue
            if abs(line.size - doc_info.body) < 0.6 and abs(line.rect.x0 - col_left) < 10 and not line.rect.intersects(bb):
                continue
            if (up and line.rect.y0 >= limit - 1) or (not up and line.rect.y1 <= limit + 1):
                bb |= line.rect
                absorbed.add(id(line))
                added = True
        if not added:
            break

    if bb.height < 15 or bb.width < 30:
        return None

    bb = bb + (-8, -8, 8, 8)
    if up:
        bb.y1 = min(bb.y1, cap.y0 - 0.5)
    else:
        bb.y0 = max(bb.y0, cap.y1 + 0.5)
    return bb & page.rect


def table_region(doc_info, pno, cap, cap_lines):
    page = doc_info.doc[pno]
    lines = doc_info.lines[pno]
    span = doc_info.span_for(cap)
    height = page.rect.height
    rules = [g for g in doc_info.graphics(pno) if g.height < 2.5 and g.width > 0.25 * doc_info.col_w and in_span(g, span)]
    other_caps = [l for l in lines if l not in cap_lines and hov(l.rect, span) and match_caption(l)[0]]

    def grab(seq, below):
        group = [seq[0]]
        for r in seq[1:]:
            prev = group[-1]
            lo, hi = (prev.y1, r.y0) if below else (r.y1, prev.y0)
            if hi - lo > 0.8 * height or any(lo <= c.rect.y0 <= hi for c in other_caps):
                break
            if any(
                l not in cap_lines
                and lo - 1 <= l.rect.y0
                and l.rect.y1 <= hi + 1
                and hov(l.rect, (r.x0, r.x1))
                and doc_info.obstacle(l)
                and l.gap < 1.5 * l.size
                for l in lines
            ):
                break
            group.append(r)

        if len(group) < 2:
            return None
        bb = union(group)
        cols = (bb.x0, bb.x1)

        def inside(line):
            return line not in cap_lines and line.rect.x0 >= cols[0] - 10 and line.rect.x1 <= cols[1] + 10

        for line in lines:
            if inside(line) and line.rect.y0 >= bb.y0 - 2 and line.rect.y1 <= bb.y1 + 2:
                bb |= line.rect

        # Booktabs tables with >=3 full-width rules already enclose all rows.
        outer_rule = group[-1]
        if len(group) >= 3 and outer_rule.width >= 0.85 * bb.width:
            return bb if bb.height > 12 else None

        obst_blocks = {l.block for l in lines if doc_info.obstacle(l) and l.gap < 1.5 * l.size}
        rest = [l for l in lines if inside(l) and (l.rect.y0 >= bb.y1 - 1 if below else l.rect.y1 <= bb.y0 + 1)]
        rest.sort(key=(lambda l: l.rect.y0) if below else (lambda l: -l.rect.y1))
        edge = bb.y1 if below else bb.y0
        blobs = [g for g in doc_info.graphics(pno) if g.height > 5 and hov(g, cols)]
        for line in rest:
            dist = (line.rect.y0 - edge) if below else (edge - line.rect.y1)
            if dist > 1.2 * line.size:
                break
            if any(g.intersects(line.rect) for g in blobs):
                break
            if line.block in obst_blocks or line.gap < 1.2 * line.size or match_caption(line)[0]:
                break
            bb |= line.rect
            edge = bb.y1 if below else bb.y0
        return bb if bb.height > 12 else None

    below = sorted([g for g in rules if g.y0 >= cap.y1 - 2], key=lambda g: g.y0)
    above = sorted([g for g in rules if g.y1 <= cap.y0 + 2], key=lambda g: -g.y1)
    gap_b = below[0].y0 - cap.y1 if below else 1e9
    gap_a = cap.y0 - above[0].y1 if above else 1e9

    for seq, is_below, gap in sorted([(below, True, gap_b), (above, False, gap_a)], key=lambda x: x[2]):
        if seq and gap <= 40:
            lo, hi = (cap.y1, seq[0].y0) if is_below else (seq[0].y1, cap.y0)
            if any(lo - 1 <= c.rect.y0 <= hi + 1 for c in other_caps if hov(c.rect, span)):
                continue
            bb = grab(seq, is_below)
            if bb:
                return (bb + (-3, -3, 3, 3)) & page.rect
    return None


def render(page, rect, out, dpi):
    rect = rect or page.rect
    zoom = dpi / 72
    longest = max(rect.width, rect.height) * zoom
    if longest > MAX_PX:
        zoom *= MAX_PX / longest
    page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=rect, alpha=False).save(str(out))


def fname(kind, num):
    stem = "fig" if kind == "figure" else "tab"
    return f"{stem}-{int(num):02d}.png" if num.isdigit() else f"{stem}-{num}.png"


def sort_key(num):
    if num.isdigit():
        return (0, int(num), "")
    m = re.match(r"([A-Z]+)\.?(\d+)", num)
    return (1, int(m.group(2)) if m else 0, m.group(1) if m else num)


def match_caption(ln):
    for kind, strict, loose in (("figure", FIG_STRICT, FIG_LOOSE), ("table", TAB_STRICT, TAB_LOOSE)):
        m = strict.match(ln.text)
        if not m and ln.bold:
            m = loose.match(ln.text)
        if m:
            return kind, m.group(1)
    return None, None


def read_group(text, start):
    depth, idx = 0, start
    while idx < len(text):
        ch = text[idx]
        if ch == "\\":
            idx += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx + 1, text[start + 1:idx]
        idx += 1
    return len(text), text[start + 1:]


def find_cmd_args(text, cmd):
    out = []
    for m in re.finditer(r"\\" + cmd + r"\*?\s*(?:\[[^\]]*\])?\s*\{", text):
        _, arg = read_group(text, m.end() - 1)
        out.append(arg)
    return out


def norm(text):
    text = re.sub(r"\$[^$]*\$", " ", text)
    text = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", " ", text)
    text = re.sub(r"[^0-9a-zA-Z]+", " ", text).lower()
    return " ".join(text.split())[:200]


def simple_macros(lines):
    out = {}
    for line in lines[:400]:
        if line.strip() == "% ==== 正文 ====":
            break
        m = re.match(r"\\(?:(?:re)?newcommand|providecommand|def)\s*\{?(\\[A-Za-z@]+)\}?\s*\{(.*)\}\s*$", line)
        if m and len(m.group(2)) <= 40 and "#" not in m.group(2):
            out[m.group(1)] = m.group(2)
    return out


def tidy_tex(text, macros=None):
    for _ in range(2):
        for k, v in (macros or {}).items():
            text = re.sub(re.escape(k) + r"(?![A-Za-z@])(\s*\{\})?", lambda _m, v=v: v, text)
    text = re.sub(r"\\label\{[^}]*\}|\\footnote\{[^}]*\}", "", text)
    text = FORMAT_CMDS.sub(" ", text)
    text = re.sub(r"\\(" + "|".join(GREEK_CMDS) + r")(?![A-Za-z])", lambda m: GREEK_CMDS[m.group(1)], text)
    text = re.sub(r"\\[ ,;!]|~", " ", text)
    text = re.sub(r"[{}$]|_(?=\w)", "", text)
    return " ".join(text.split())


def latex_sections(lines):
    macros = simple_macros(lines)
    secs, counters, appendix = [], [0, 0, 0], False
    pat = re.compile(r"\\(section|subsection|subsubsection)(\*?)\s*(?:\[[^\]]*\])?\s*\{(.*)")
    for i, line in enumerate(lines, 1):
        if re.match(r"\s*\\appendix\b", line):
            appendix, counters = True, [0, 0, 0]
        m = pat.search(line)
        if not m:
            continue
        lvl = ["section", "subsection", "subsubsection"].index(m.group(1))
        _, title = read_group("{" + m.group(3), 0)
        title = tidy_tex(title, macros)
        num = ""
        if not m.group(2):
            counters[lvl] += 1
            for k in range(lvl + 1, 3):
                counters[k] = 0
            head = chr(64 + counters[0]) if appendix and counters[0] else str(counters[0])
            num = ".".join([head] + [str(c) for c in counters[1:lvl + 1]])
        secs.append((i, num, title))
    return secs


def section_of(secs, lineno):
    cur = None
    for s in secs:
        if s[0] <= lineno:
            cur = s
        else:
            break
    if not cur:
        return "正文开头"
    return (f"§{cur[1]} " if cur[1] else "") + cur[2][:40]


def latex_floats(tex):
    envs = []
    for m in re.finditer(r"\\begin\{(figure\*?|wrapfigure|SCfigure|table\*?|wraptable)\}(.*?)\\end\{\1\}", tex, re.S):
        body = m.group(2)
        caps = find_cmd_args(body, "caption")
        if not caps:
            continue
        envs.append({
            "kind": "table" if "table" in m.group(1) else "figure",
            "caption": caps[-1],
            "labels": re.findall(r"\\label\{([^}]+)\}", body),
            "files": find_cmd_args(body, "includegraphics"),
            "line": tex.count("\n", 0, m.start()) + 1,
        })
    for m in re.finditer(r"\\captionof\{(figure|table)\}\s*\{", tex):
        _, cap = read_group(tex, m.end() - 1)
        tail = tex[m.end():m.end() + 400]
        start = max(0, m.start() - 1500)
        envs.append({
            "kind": m.group(1),
            "caption": cap,
            "labels": re.findall(r"\\label\{([^}]+)\}", tail)[:1],
            "files": find_cmd_args(tex[start:m.start()], "includegraphics")[-4:],
            "line": tex.count("\n", 0, m.start()) + 1,
        })
    envs.sort(key=lambda e: e["line"])
    return envs


def match_latex(items, envs, tex_lines):
    secs = latex_sections(tex_lines)
    for kind in ("figure", "table"):
        its = [it for it in items if it["kind"] == kind]
        evs = [e for e in envs if e["kind"] == kind]
        used = set()
        for it in its:
            cap_norm = norm(re.sub(r"^(?:Figure|Fig\.?|Table|Tab\.?)\s*\S+\s*[:.|：-]?\s*", "", it["caption"], flags=re.I))
            best = (0.0, None)
            for idx, env in enumerate(evs):
                if idx in used:
                    continue
                score = difflib.SequenceMatcher(None, cap_norm, norm(env["caption"])).ratio()
                if score > best[0]:
                    best = (score, idx)
            if best[0] >= 0.45 and best[1] is not None:
                used.add(best[1])
                it["tex"] = evs[best[1]]
    for it in items:
        env = it.get("tex")
        if not env:
            continue
        refs = []
        for lab in env["labels"]:
            pat = re.compile(r"\\(?:[cC]ref|ref|autoref|[fF]igref|[tT]abref|pageref|subref)\*?\{[^}]*?" + re.escape(lab) + r"\s*[,}]")
            for i, line in enumerate(tex_lines, 1):
                if pat.search(line):
                    refs.append(f"{section_of(secs, i)} (L{i})")
        it["label"] = ", ".join(env["labels"])
        it["source_files"] = env["files"]
        it["tex_line"] = env["line"]
        it["refs"] = list(dict.fromkeys(refs))[:6]


def figures_dir(paper_dir):
    d = Path(paper_dir) / "figures"
    if not d.exists() or (d / MARK).exists() or (d / OLD_MARK).exists() or not any(not x.name.startswith(".") for x in d.iterdir()):
        return d
    return Path(paper_dir) / "figures-auto"


def extract(paper_dir, dpi=220, tables=True, quiet=False):
    paper_dir = Path(paper_dir)
    pdf = paper_dir / "paper.pdf"
    if not pdf.exists():
        sys.exit(f"找不到 {pdf}")

    out_dir = figures_dir(paper_dir)
    out_dir.mkdir(exist_ok=True)
    (out_dir / MARK).write_text("Generated by extract_figures.py\n", encoding="utf-8")

    doc = fitz.open(str(pdf))
    doc_info = Doc(doc)
    found = {}

    for pno in range(len(doc)):
        lines = doc_info.lines[pno]
        caps = []
        for ln in lines:
            kind, num = match_caption(ln)
            if not kind or (kind == "table" and not tables):
                continue
            if ln.idx != 0:
                prev = [l for l in lines if l.block == ln.block and l.idx == ln.idx - 1]
                if prev:
                    p = prev[0]
                    tight = ln.rect.y0 - p.rect.y1 < 0.5 * ln.size
                    if doc_info.obstacle(p) and tight and not p.text.rstrip().endswith((".", ":", "。", "：")):
                        continue
            cap, cap_lines = caption_rect(lines, ln)
            caps.append((kind, num, cap, cap_lines))

        regions = {}
        for kind, num, cap, cap_lines in caps:
            if kind == "table":
                regions[(kind, num, id(cap_lines))] = table_region(doc_info, pno, cap, cap_lines)

        blocked = [r for r in regions.values() if r is not None]
        all_caps = [c for _, _, c, _ in caps]
        for kind, num, cap, cap_lines in caps:
            if kind == "figure":
                others = [c for c in all_caps if c is not cap]
                r = figure_region(doc_info, pno, cap, cap_lines, True, blocked, others)
                if r is None:
                    r = figure_region(doc_info, pno, cap, cap_lines, False, blocked, others)
                regions[(kind, num, id(cap_lines))] = r

        keys = list(regions)
        capmap = {(k, n, id(cl)): c for k, n, c, cl in caps}

        def dist(key):
            r, c = regions[key], capmap[key]
            return min(abs(r.y0 - c.y1), abs(c.y0 - r.y1))

        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                ra, rb = regions[a], regions[b]
                if ra is None or rb is None:
                    continue
                inter = (ra & rb).get_area()
                if inter > 0.7 * min(ra.get_area(), rb.get_area()):
                    regions[b if dist(b) > dist(a) else a] = None

        for kind, num, cap, cap_lines in caps:
            region = regions[(kind, num, id(cap_lines))]
            caption = " ".join(l.text for l in cap_lines)
            score = region.get_area() if region else 0
            key = (kind, num)
            if key in found and found[key]["score"] >= score:
                continue
            found[key] = {
                "kind": kind,
                "num": num,
                "page": pno + 1,
                "region": region,
                "caption": caption,
                "score": score,
            }

    items = sorted(found.values(), key=lambda it: (it["kind"] != "figure", sort_key(it["num"])))
    prev_idx = out_dir / "index.json"
    if prev_idx.exists():
        try:
            for it in json.loads(prev_idx.read_text(encoding="utf-8")):
                f = it.get("file")
                if f and (out_dir / Path(f).name).is_file():
                    (out_dir / Path(f).name).unlink()
        except (ValueError, OSError):
            pass

    for it in items:
        page = doc[it["page"] - 1]
        if it["region"] is None and it["kind"] == "table":
            it["file"], it["mode"] = None, "未裁出"
            continue
        name = fname(it["kind"], it["num"])
        render(page, it["region"], out_dir / name, dpi)
        it["file"] = f"{out_dir.name}/{name}"
        it["mode"] = "裁剪" if it["region"] is not None else "整页"
        if it["region"] is not None:
            r = it["region"]
            w, h = page.rect.width, page.rect.height
            it["bbox"] = [round(r.x0 / w, 3), round(r.y0 / h, 3), round(r.x1 / w, 3), round(r.y1 / h, 3)]

    tex_path = paper_dir / "paper.tex"
    if tex_path.exists():
        tex = tex_path.read_text(encoding="utf-8", errors="ignore")
        match_latex(items, latex_floats(tex), tex.split("\n"))

    write_index(out_dir, items, len(doc))
    sheet = contact_sheet(out_dir, items)

    nfig = sum(1 for it in items if it["kind"] == "figure")
    ntab = sum(1 for it in items if it["kind"] == "table" and it.get("file"))
    nfull = sum(1 for it in items if it.get("mode") == "整页")
    if not quiet:
        print(f"  ✓ 图 {nfig} 张、表 {ntab} 张 → {out_dir}/（整页兜底 {nfull} 张）")
        if out_dir.name != "figures":
            print("    figures/ 里已经有你自己的图，自动裁的放在 figures-auto/，没动原来的")
        if sheet:
            print(f"    全部裁剪拼在一张图里检查：{sheet}")
    return items


def write_index(out_dir, items, npages):
    nfig = sum(1 for it in items if it["kind"] == "figure")
    ntab = sum(1 for it in items if it["kind"] == "table")
    lines = [
        "# 图表索引",
        "",
        f"来源 `paper.pdf`（{npages} 页）：图 {nfig} 张、表 {ntab} 张。全部裁剪拼在 `{out_dir.name}/_contact.png`。",
        "",
        f"> 重裁命令：`crop_figure.py paper.pdf --page P --grid`，再 `crop_figure.py paper.pdf --page P x0 y0 x1 y1 -o {out_dir.name}/fig-NN.png`。",
        "",
    ]
    for it in items:
        head = ("图" if it["kind"] == "figure" else "表") + f" {it['num']} · 第 {it['page']} 页"
        if it.get("file"):
            head += f" · `{it['file']}`"
        if it.get("mode") in ("整页", "未裁出"):
            head += f"（{it['mode']}，需要时手动裁）"
        lines.append(f"## {head}")
        lines.append(f"**caption**：{it['caption']}")
        extra = []
        if it.get("label"):
            extra.append(f"label `{it['label']}`")
        if it.get("tex_line"):
            extra.append(f"paper.tex L{it['tex_line']}")
        if it.get("source_files"):
            extra.append("源文件 " + "、".join(f"`{x}`" for x in it["source_files"][:4]))
        if it.get("refs"):
            extra.append("正文引用：" + "；".join(it["refs"]))
        if extra:
            lines.append("· " + " · ".join(extra))
        lines.append("")

    (out_dir / "index.md").write_text("\n".join(lines), encoding="utf-8")
    slim = [{k: v for k, v in it.items() if k not in ("region", "score", "tex")} for it in items]
    (out_dir / "index.json").write_text(json.dumps(slim, ensure_ascii=False, indent=1), encoding="utf-8")


def contact_sheet(out_dir, items, cols=4, cell_w=360, cell_h=250):
    files = [(it, out_dir / Path(it["file"]).name) for it in items if it.get("file")]
    if not files:
        return None
    rows = (len(files) + cols - 1) // cols
    doc = fitz.open()
    page = doc.new_page(width=cols * cell_w, height=rows * (cell_h + 22) + 6)
    for idx, (it, path) in enumerate(files):
        r, c = divmod(idx, cols)
        x0, y0 = c * cell_w, r * (cell_h + 22) + 4
        label = ("Fig " if it["kind"] == "figure" else "Tab ") + it["num"] + f"  p{it['page']}"
        if it.get("mode") == "整页":
            label += "  [full page]"
        page.insert_text((x0 + 6, y0 + 13), label, fontsize=11)
        box = fitz.Rect(x0 + 4, y0 + 18, x0 + cell_w - 4, y0 + 18 + cell_h)
        page.draw_rect(box, color=(0.75, 0.75, 0.75), width=0.6)
        try:
            page.insert_image(box + (2, 2, -2, -2), filename=str(path), keep_proportion=True)
        except Exception:
            pass
    out = out_dir / "_contact.png"
    page.get_pixmap(matrix=fitz.Matrix(1.4, 1.4), alpha=False).save(str(out))
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extract figures and tables from paper.pdf")
    parser.add_argument("paper_dir")
    parser.add_argument("--dpi", type=int, default=220)
    parser.add_argument("--no-tables", action="store_true", help="Extract figures only")
    args = parser.parse_args()
    extract(args.paper_dir, dpi=args.dpi, tables=not args.no_tables)
