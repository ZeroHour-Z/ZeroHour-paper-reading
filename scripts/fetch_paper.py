#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch paper PDF, LaTeX source, figures, outline, metadata, and official code."""

import argparse
import datetime
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

UA = "ZeroHour-paper-reading/0.1 (academic paper reader)"
NEW_ID = r"\d{4}\.\d{4,5}(?:v\d+)?"
OLD_ID = r"[a-z][a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?"
ARXIV_RE = re.compile(rf"(?<![\d.])({NEW_ID}|{OLD_ID})(?!\d)")

GREEK = {
    "π": "pi", "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta",
    "ε": "epsilon", "λ": "lambda", "μ": "mu", "σ": "sigma", "τ": "tau",
    "φ": "phi", "ω": "omega", "θ": "theta", "rho": "rho", "ρ": "rho",
}
STOP = {
    "a", "an", "the", "of", "for", "and", "to", "in", "on", "with", "via",
    "from", "by", "is", "are", "towards", "toward", "at", "as", "its",
    "using", "we", "our",
}

VERB_ENVS = r"verbatim|Verbatim|lstlisting|minted|alltt"
INPUT_RE = re.compile(
    r"\\(?:input|include|subfile)\s*\{([^}]+)\}"
    r"|\\(?:sub)?import\s*\{([^}]*)\}\s*\{([^}]+)\}"
    r"|\\input\s+([^\s{}\\]+)"
)
DEF_RE = re.compile(
    r"\\(?:(?:re)?newcommand|providecommand|DeclareRobustCommand|DeclareMathOperator)\*?|\\def\s*(?=\\)"
)
EQ_ENVS = r"equation|align|gather|multline|eqnarray|flalign"
URL_RE = re.compile(r'https?://[^\s<>"\'{}|\\^`\[\]]+')
SKIP_OWNERS = {"sponsors", "features", "orgs", "topics", "settings", "marketplace", "about", "login"}


def log(msg):
    print(msg, flush=True)


def http_get(urls, timeout=120, tries=2):
    if isinstance(urls, str):
        urls = [urls]
    last = None
    for url in urls:
        for i in range(tries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read(), resp.geturl()
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(1.5 * (i + 1))
    raise last


def parse_target(target):
    p = Path(os.path.expanduser(target))
    if p.is_dir():
        return {"kind": "dir", "path": p.resolve()}
    if p.is_file() and p.suffix.lower() == ".pdf":
        m = ARXIV_RE.search(p.name)
        return {"kind": "local-pdf", "path": p.resolve(), "arxiv": m.group(1) if m else None}

    m = ARXIV_RE.search(target)
    if m and (
        "arxiv" in target.lower()
        or "huggingface.co/papers" in target
        or "alphaxiv" in target
        or "papers.cool" in target
        or re.fullmatch(r"\s*(arXiv:)?" + m.group(1) + r"\s*", target, re.I)
    ):
        return {"kind": "arxiv", "arxiv": m.group(1)}
    if target.startswith(("http://", "https://")):
        return {"kind": "url-pdf", "url": target}
    sys.exit(f"认不出这个输入：{target}（要 arXiv ID / 链接 / PDF 路径 / 已有目录）")


def tidy_title(title):
    def inline(match):
        text = match.group(1)
        for k, v in {
            "\\pi": "π", "\\alpha": "α", "\\beta": "β",
            "\\lambda": "λ", "\\mu": "μ", "\\tau": "τ",
        }.items():
            text = text.replace(k, v)
        return re.sub(r"[_^{}\\]", "", text)

    return " ".join(re.sub(r"\$([^$]*)\$", inline, title).split())


def slugify(title, fallback):
    if not title:
        return fallback.replace("/", "-")
    text = "".join(GREEK.get(c, c) for c in title)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    head, _, rest = text.partition(":")

    def words(s):
        return [w for w in re.split(r"[^A-Za-z0-9]+", s.lower()) if w and w not in STOP]

    if rest and len(head.split()) <= 3:
        name = []
        for w in words(head):
            if w.isdigit() and name:
                name[-1] += w
            else:
                name.append(w)
        parts = ["-".join(name)] + words(rest)[:3]
    else:
        parts = words(text)[:5]
    slug = "-".join(p for p in parts if p)[:60].strip("-")
    return slug or fallback.replace("/", "-")


def pick_dest(args, slug):
    if args.dest:
        return Path(os.path.expanduser(args.dest)).resolve()
    if args.root:
        return (Path(os.path.expanduser(args.root)) / slug).resolve()
    if Path("related_work").is_dir():
        return (Path("related_work") / slug).resolve()
    if os.environ.get("PAPERS_DIR"):
        return (Path(os.path.expanduser(os.environ["PAPERS_DIR"])) / slug).resolve()
    return (Path("papers") / slug).resolve()


def arxiv_meta(aid):
    try:
        xml, _ = http_get(
            [
                f"https://export.arxiv.org/api/query?id_list={aid}",
                f"http://export.arxiv.org/api/query?id_list={aid}",
            ],
            timeout=40,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"  ⚠ arXiv API 没连上（{exc}），元数据从 PDF 里凑")
        return {}

    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    try:
        entry = ET.fromstring(xml).find("a:entry", ns)
    except ET.ParseError:
        return {}
    if entry is None:
        return {}

    def txt(tag):
        return " ".join((entry.findtext(tag, default="", namespaces=ns) or "").split())

    id_url = txt("a:id")
    if "arxiv.org/abs/" not in id_url:
        return {}
    ver = re.search(r"v(\d+)$", id_url)
    return {
        "arxiv_id": aid.split("v")[0] if re.match(NEW_ID, aid) else re.sub(r"v\d+$", "", aid),
        "version": f"v{ver.group(1)}" if ver else "",
        "title": tidy_title(txt("a:title")),
        "authors": [
            " ".join(a.findtext("a:name", default="", namespaces=ns).split())
            for a in entry.findall("a:author", ns)
        ],
        "published": txt("a:published")[:10],
        "updated": txt("a:updated")[:10],
        "abstract": txt("a:summary"),
        "comment": txt("x:comment"),
        "journal_ref": txt("x:journal_ref"),
        "categories": [c.get("term") for c in entry.findall("a:category", ns)],
        "abs_url": f"https://arxiv.org/abs/{aid}",
    }


def hf_paper(aid):
    try:
        raw, _ = http_get(f"https://huggingface.co/api/papers/{aid.split('v')[0]}", timeout=12, tries=1)
        data = json.loads(raw)
        return {"github": data.get("githubRepo") or "", "project": data.get("projectPage") or ""}
    except Exception:  # noqa: BLE001
        return {}


def safe_extract(raw, dest):
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
        for member in tf.getmembers():
            target = (dest / member.name).resolve()
            # Guard against symlinks, device files, and path traversal.
            if member.issym() or member.islnk() or member.isdev() or not str(target).startswith(str(root)):
                continue
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with tf.extractfile(member) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)


def fetch_source(aid, src_dir):
    try:
        data, _ = http_get(
            [f"https://arxiv.org/e-print/{aid}", f"https://export.arxiv.org/e-print/{aid}"],
            timeout=240,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"  ⚠ 源码没下下来（{exc}）")
        return "failed"

    if data[:4] == b"%PDF":
        return "pdf-only"

    raw = data
    if data[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(data)
        except OSError:
            pass

    try:
        safe_extract(raw, src_dir)
        if any(src_dir.rglob("*.tex")):
            return "tar"
    except tarfile.TarError:
        pass

    if raw[:4] == b"%PDF":
        return "pdf-only"

    text = raw.decode("utf-8", errors="replace")
    if "\\documentclass" in text or "\\begin{document}" in text:
        src_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "main.tex").write_text(text, encoding="utf-8")
        return "single-tex"
    return "failed"


def arxiv_id_from_pdf(pdf):
    try:
        import fitz

        with fitz.open(str(pdf)) as doc:
            m = re.search(r"arXiv:\s*(" + NEW_ID + ")", doc[0].get_text())
            return m.group(1) if m else None
    except Exception:  # noqa: BLE001
        return None


def title_from_pdf(pdf):
    try:
        import fitz

        with fitz.open(str(pdf)) as doc:
            title = (doc.metadata or {}).get("title") or ""
            if len(title) > 12 and not re.search(r"untitled|microsoft word|\.pdf$|\.dvi$|^p\d+$", title, re.I):
                return " ".join(title.split())
            page = doc[0]
            spans = []
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    for sp in line["spans"]:
                        if sp["text"].strip() and sp["bbox"][1] < 0.45 * page.rect.height:
                            spans.append((round(sp["size"], 1), sp["bbox"][1], sp["text"].strip()))
            if not spans:
                return ""
            max_size = max(x[0] for x in spans)
            words = [x[2] for x in sorted(spans, key=lambda x: x[1]) if x[0] >= max_size - 0.5]
            return " ".join(" ".join(words).split())[:200]
    except Exception:  # noqa: BLE001
        return ""


def strip_comments(text):
    text = re.sub(r"\\begin\{comment\}.*?\\end\{comment\}", "", text, flags=re.S)
    out, in_verb = [], False
    for line in text.split("\n"):
        if re.search(r"\\begin\{(" + VERB_ENVS + r")\}", line):
            in_verb = True
        if in_verb:
            out.append(line)
            if re.search(r"\\end\{(" + VERB_ENVS + r")\}", line):
                in_verb = False
            continue
        if re.match(r"\s*%", line):
            continue
        out.append(re.sub(r"(?<!\\)%.*$", "", line))
    return "\n".join(out)


def drop_iffalse(text):
    out, pos = [], 0
    for m in re.finditer(r"\\iffalse\b", text):
        if m.start() < pos:
            continue
        depth, end = 1, m.end()
        for tok in re.finditer(r"\\(if(?!thenelse)[a-zA-Z@]*|fi)\b", text[m.end():]):
            depth += 1 if tok.group(1) != "fi" else -1
            if depth == 0:
                end = m.end() + tok.end()
                break
        else:
            continue
        out.append(text[pos:m.start()])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def flatten(path, root, seen=None, depth=0):
    seen = seen or set()
    if depth > 12 or path in seen:
        return ""
    seen.add(path)
    text = drop_iffalse(strip_comments(path.read_text(encoding="utf-8", errors="ignore")))

    def repl(match):
        if match.group(1):
            name, base = match.group(1).strip(), path.parent
        elif match.group(3):
            name, base = match.group(3).strip(), path.parent / match.group(2).strip()
        else:
            name, base = match.group(4).strip(), path.parent
        for cand in (base / name, root / name, base / (name + ".tex"), root / (name + ".tex")):
            if cand.is_file() and cand.suffix in (".tex", ".bbl", ".tikz", ".pgf", ""):
                if cand.suffix in (".tikz", ".pgf"):
                    return f"% [figure: {cand.relative_to(root)}]"
                return flatten(cand.resolve(), root, seen, depth + 1)
        return match.group(0)

    return INPUT_RE.sub(repl, text)


def find_main_tex(src):
    readme = src / "00README.json"
    if readme.exists():
        try:
            for item in json.loads(readme.read_text()).get("sources", []):
                if item.get("usage") == "toplevel" and (src / item["filename"]).exists():
                    return src / item["filename"]
        except (ValueError, KeyError):
            pass

    cands = []
    for p in src.rglob("*.tex"):
        if ".stale" in p.parts:
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"^\s*\\documentclass", txt, re.M):
            score = (
                (10 if "\\begin{document}" in txt else 0)
                + (3 if p.stem.lower() in ("main", "paper", "ms", "arxiv", "manuscript", "root") else 0)
                + (2 if p.parent == src else 0)
                + min(len(txt) / 20000, 3)
            )
            cands.append((score, str(p)))
    return Path(max(cands)[1]) if cands else None


def macro_defs(text):
    from extract_figures import read_group

    out = []
    for m in DEF_RE.finditer(text):
        i = m.end()
        while i < len(text) and text[i] in " \t\n":
            i += 1
        if i >= len(text):
            break
        if text[i] == "{":
            j, name = read_group(text, i)
            name = name.strip()
        elif text[i] == "\\":
            nm = re.match(r"\\[A-Za-z@]+|\\.", text[i:])
            name, j = nm.group(0), i + nm.end()
        else:
            continue
        if not name.startswith("\\"):
            continue

        k = j
        if m.group(0).startswith("\\def"):
            k += re.match(r"[^{]*", text[k:]).end()
        else:
            for _ in range(2):
                ws = re.match(r"\s*\[[^\]]*\]", text[k:])
                if ws:
                    k += ws.end()
        k += re.match(r"\s*", text[k:]).end()
        if k < len(text) and text[k] == "{":
            end, _ = read_group(text, k)
            out.append((name, " ".join(text[m.start():end].split())))
    return out


def strip_bib(body):
    body = re.sub(r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}", "", body, flags=re.S)
    body = re.sub(r"\\(?:bibliography|bibliographystyle|addbibresource)\s*\{[^}]*\}", "", body)
    return re.sub(r"\\printbibliography(\[[^\]]*\])?", "", body)


def build_tex(dest):
    src = dest / "source"
    main = find_main_tex(src) if src.is_dir() else None
    if not main:
        return None
    full = flatten(main.resolve(), src.resolve())
    b = full.find("\\begin{document}")
    e = full.rfind("\\end{document}")
    pre, body = (full[:b], full[b + len("\\begin{document}"):e if e > b else None]) if b >= 0 else ("", full)
    body = strip_bib(body)
    body = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", body).strip("\n")

    used, seen = [], set()
    for name, definition in macro_defs(pre):
        if name in seen:
            continue
        if re.search(re.escape(name) + r"(?![A-Za-z@])", body):
            seen.add(name)
            used.append(definition)

    head = [
        f"% Flattened from source/{main.relative_to(src)}",
        f"% ==== Custom macros ({len(used)}) ====",
        *used,
        "% ==== 正文 ====",
    ]
    (dest / "paper.tex").write_text("\n".join(head) + "\n" + body + "\n", encoding="utf-8")
    return {
        "main": str(main.relative_to(dest)),
        "macros": len(used),
        "lines": len(head) + body.count("\n") + 1,
    }


def build_outline(dest, meta):
    import extract_figures as ef

    out = [f"# 大纲 · {meta.get('title', '')}", ""]
    tex = dest / "paper.tex"
    if tex.exists():
        raw_tex = tex.read_text(encoding="utf-8")
        lines = raw_tex.split("\n")
        secs = ef.latex_sections(lines)
        levels = {}
        for i, line in enumerate(lines, 1):
            mm = re.search(r"\\(section|subsection|subsubsection)\*?\s*[\[{]", line)
            if mm:
                levels[i] = ["section", "subsection", "subsubsection"].index(mm.group(1))
        total = len(lines)
        out.extend(["行号指 `paper.tex`。", ""])

        abs_line = next((i for i, l in enumerate(lines, 1) if "\\begin{abstract}" in l), None)
        if abs_line:
            out.append(f"- L{abs_line} 摘要")
        app_line = next((i for i, l in enumerate(lines, 1) if re.match(r"\s*\\appendix\b", l)), None)

        for k, (i, num, title) in enumerate(secs):
            lvl = levels.get(i, 0)
            end = total
            for j, _, _ in secs[k + 1:]:
                if levels.get(j, 0) <= lvl:
                    end = j - 1
                    break
            if app_line and i > app_line and (k == 0 or secs[k - 1][0] < app_line):
                out.append(f"- L{app_line} —— 附录 ——")
            shown = title or ("（附录开头）" if app_line and i > app_line else "（无标题）")
            out.append(f"{'  ' * lvl}- L{i}–{end} {(num + ' ') if num else ''}{shown}")

        eqs = []
        for m in re.finditer(r"\\begin\{(" + EQ_ENVS + r")(\*?)\}(.*?)\\end\{\1\2\}", raw_tex, re.S):
            ln = raw_tex.count("\n", 0, m.start()) + 1
            content = m.group(3)
            labels = re.findall(r"\\label\{([^}]+)\}", content)
            content = " ".join(re.sub(r"\\label\{[^}]+\}", "", content).split())
            eqs.append((ln, labels, content))
        for m in re.finditer(r"(?m)^\s*\\\[(.*?)\\\]", raw_tex, re.S):
            ln = raw_tex.count("\n", 0, m.start()) + 1
            eqs.append((ln, [], " ".join(m.group(1).split())))
        eqs.sort()

        if eqs:
            out.extend(["", f"## 公式（{len(eqs)} 个）", ""])
            for ln, labels, content in eqs:
                lab = f" `{', '.join(labels)}`" if labels else ""
                prev = content[:110] + ("…" if len(content) > 110 else "")
                out.append(f"- L{ln} {ef.section_of(secs, ln)}{lab}：{prev}")
        out.extend(["", f"图表索引见 `{ef.figures_dir(dest).name}/index.md`。"])
    else:
        out.extend(["无 LaTeX 源码，正文见 `paper.txt`。", ""])
        try:
            import fitz

            with fitz.open(str(dest / "paper.pdf")) as doc:
                toc = doc.get_toc()
            for lvl, title, page in toc:
                out.append(f"{'  ' * (lvl - 1)}- 第 {page} 页 · {title}")
            if not toc:
                out.append("（PDF 无书签，可在 `paper.txt` 中检索章节标题。）")
        except Exception:  # noqa: BLE001
            pass
        out.extend(["", f"图表索引见 `{ef.figures_dir(dest).name}/index.md`。"])

    (dest / "outline.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def build_txt(dest):
    try:
        import fitz
    except ImportError:
        if shutil.which("pdftotext"):
            subprocess.run(["pdftotext", "-layout", str(dest / "paper.pdf"), str(dest / "paper.txt")], check=False)
        return None

    from extract_figures import clean

    parts = []
    with fitz.open(str(dest / "paper.pdf")) as doc:
        n_pages = len(doc)
        for i, page in enumerate(doc, 1):
            text = "\n".join(
                line for line in clean(page.get_text()).split("\n")
                if not line.strip() or line.count("\ufffd") < 0.3 * len(line.strip())
            )
            parts.append(f"\n===== 第 {i} 页 =====\n" + text)
    (dest / "paper.txt").write_text("".join(parts), encoding="utf-8")
    return n_pages


def norm_url(url):
    url = url.rstrip(".,;:)]}>'\"")
    url = re.sub(r"#.*$", "", url)
    return url.rstrip("/")


def classify(url):
    m = re.search(r"github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)", url)
    if m:
        owner, repo = m.group(1), re.sub(r"\.git$", "", m.group(2))
        if owner.lower() in SKIP_OWNERS or repo.lower().endswith(".github.io"):
            return None, None
        return "code", f"https://github.com/{owner}/{repo}"
    if re.search(r"huggingface\.co/(?!papers)", url):
        return "hf", url
    if ".github.io" in url or "sites.google.com" in url or re.search(r"project|page|website", url, re.I):
        return "project", url
    return "other", url


def collect_links(dest, meta, hf):
    scores = defaultdict(lambda: {"score": 0, "from": []})

    def add(url, weight, src, hint=""):
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        kind, clean_url = classify(norm_url(url))
        if kind == "other" and re.search(r"project|website|videos|homepage", hint, re.I):
            kind = "project"
        if not kind or re.search(r"arxiv\.org|doi\.org|creativecommons", clean_url or ""):
            return
        if kind == "other" and src in ("arXiv 备注", "摘要", "HF Papers"):
            kind = "project"
        entry = scores[(kind, clean_url)]
        entry["score"] += weight
        if src not in entry["from"]:
            entry["from"].append(src)

    for u in URL_RE.findall(meta.get("comment", "")):
        add(u, 5, "arXiv 备注")
    for u in URL_RE.findall(meta.get("abstract", "")):
        add(u, 5, "摘要")
    if hf.get("github"):
        add(hf["github"], 6, "HF Papers")
    if hf.get("project"):
        add(hf["project"], 4, "HF Papers")

    try:
        import fitz

        with fitz.open(str(dest / "paper.pdf")) as doc:
            for pno, page in enumerate(doc):
                first = pno < 2
                for link in page.get_links():
                    if link.get("uri"):
                        add(link["uri"], 4 if first else 0.5, "首页链接" if first else "正文链接")
                if first:
                    for u in URL_RE.findall(page.get_text()):
                        add(u, 3, "首页文字")
    except Exception:  # noqa: BLE001
        pass

    tex = dest / "paper.tex"
    if tex.exists():
        for line in tex.read_text(encoding="utf-8", errors="ignore").split("\n"):
            if re.search(r"code|github|release|available|project|website|open[- ]?source", line, re.I):
                for u in set(re.findall(r"\\(?:url|href)\{([^}]+)\}", line) + URL_RE.findall(line)):
                    add(u, 2, "正文提到", hint=line)

    merged = {}
    for (kind, url), item in scores.items():
        if url in merged and merged[url][0] == "project":
            merged[url][1]["score"] += item["score"]
            continue
        if url in merged and kind == "project":
            item["score"] += merged[url][1]["score"]
        merged[url] = (kind, item)

    out = defaultdict(list)
    for url, (kind, item) in sorted(merged.items(), key=lambda kv: -kv[1][1]["score"]):
        if kind == "other" and item["score"] < 2:
            continue
        out[kind].append({"url": url, "score": round(item["score"], 1), "from": item["from"]})
    return dict(out)


def code_from_project_page(url):
    try:
        raw, _ = http_get(url, timeout=15, tries=1)
    except Exception:  # noqa: BLE001
        return None
    counts = defaultdict(int)
    for u in URL_RE.findall(raw.decode("utf-8", errors="ignore")):
        kind, normalized = classify(norm_url(u))
        if kind == "code":
            counts[normalized] += 1
    return max(counts, key=counts.get) if counts else None


def clone(url, code_dir):
    if code_dir.exists() and any(code_dir.iterdir()):
        return "exists"
    if not shutil.which("git"):
        return "no-git"
    code_dir.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    try:
        res = subprocess.run(
            ["git", "clone", "--depth", "1", "--single-branch", url, str(code_dir)],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        return "ok" if res.returncode == 0 else "failed: " + res.stderr.strip().split("\n")[-1][:160]
    except subprocess.TimeoutExpired:
        shutil.rmtree(code_dir, ignore_errors=True)
        return "timeout"


def main():
    parser = argparse.ArgumentParser(description="Fetch paper materials for local reading")
    parser.add_argument("target", help="arXiv ID, URL, local PDF, or existing paper directory")
    parser.add_argument("--dest", help="Exact destination directory")
    parser.add_argument("--root", help="Parent directory for auto-generated slug folder")
    parser.add_argument("--slug", help="Override directory slug")
    parser.add_argument("--code-dir", help="Target directory for cloned code")
    parser.add_argument("--no-clone", action="store_true", help="Discover links without cloning code")
    parser.add_argument("--code", help="Explicit official code repository URL")
    parser.add_argument("--dpi", type=int, default=220, help="Figure extraction DPI")
    args = parser.parse_args()

    target = parse_target(args.target)
    aid = target.get("arxiv")
    dest = target["path"] if target["kind"] == "dir" else None
    if dest and not aid:
        mj = dest / "meta.json"
        if mj.exists():
            aid = json.loads(mj.read_text(encoding="utf-8")).get("arxiv_id")
        elif (dest / "paper.pdf").exists():
            aid = arxiv_id_from_pdf(dest / "paper.pdf")

    tmp_pdf = None
    if target["kind"] in ("url-pdf", "local-pdf"):
        if target["kind"] == "url-pdf":
            data, _ = http_get(target["url"], timeout=180)
            if data[:4] != b"%PDF":
                sys.exit("  ✗ 链接返回的不是 PDF，请提供 PDF 直链或本地文件。")
            tmp_pdf = Path(tempfile.mkstemp(suffix=".pdf")[1])
            tmp_pdf.write_bytes(data)
        else:
            tmp_pdf = target["path"]
        aid = aid or arxiv_id_from_pdf(tmp_pdf)

    meta = arxiv_meta(aid) if aid else {}
    if not meta.get("title"):
        pdf_for_title = tmp_pdf or (dest / "paper.pdf" if dest else None)
        if pdf_for_title and Path(pdf_for_title).exists():
            meta["title"] = title_from_pdf(pdf_for_title)

    if dest is None:
        fallback = aid or (Path(target["path"]).stem if target.get("path") else Path(target.get("url", "paper")).stem)
        dest = pick_dest(args, args.slug or slugify(meta.get("title", ""), fallback))
    dest.mkdir(parents=True, exist_ok=True)

    shown = (re.sub(r"v\d+$", "", aid) + meta.get("version", "")) if aid and meta.get("version") else aid
    log(f"▸ {shown + ' · ' if aid else ''}{meta.get('title', '')}".rstrip(" ·"))
    if meta.get("authors"):
        authors = meta["authors"]
        suffix = f" 等 {len(authors)} 人" if len(authors) > 4 else ""
        jref = f" · {meta['journal_ref']}" if meta.get("journal_ref") else ""
        comment = f" · {meta['comment'][:80]}" if meta.get("comment") else ""
        log(f"  {', '.join(authors[:4])}{suffix} · {meta.get('published', '')}{jref}{comment}")
    log(f"  → {dest}")

    pdf = dest / "paper.pdf"
    if not pdf.exists() or pdf.stat().st_size < 1000:
        if tmp_pdf:
            shutil.copy(tmp_pdf, pdf)
            if target["kind"] == "url-pdf":
                Path(tmp_pdf).unlink(missing_ok=True)
        elif aid:
            data, _ = http_get(
                [f"https://arxiv.org/pdf/{aid}", f"https://export.arxiv.org/pdf/{aid}"],
                timeout=240,
            )
            if data[:4] != b"%PDF":
                sys.exit("  ✗ arXiv 返回的不是 PDF，请稍后重试")
            pdf.write_bytes(data)
        else:
            sys.exit(f"  ✗ {dest} 中缺少 paper.pdf")

    try:
        import fitz  # noqa: F401
    except ImportError:
        sys.exit("  ✗ 需要 PyMuPDF：pip install pymupdf")

    npages = build_txt(dest)
    log(f"  ✓ paper.pdf（{npages} 页）+ paper.txt")

    src = dest / "source"
    tex_info = None
    if aid and not (src.is_dir() and any(src.rglob("*.tex"))):
        if fetch_source(aid, src) == "pdf-only":
            log("  · arXiv 仅有 PDF，无 LaTeX 源码")
    if src.is_dir() and any(src.rglob("*.tex")):
        tex_info = build_tex(dest)
        if tex_info:
            log(
                f"  ✓ LaTeX → source/，paper.tex（{tex_info['lines']} 行，"
                f"主文件 {tex_info['main']}，宏 {tex_info['macros']} 个）"
            )

    meta.setdefault("title", "")
    build_outline(dest, meta)

    hf = hf_paper(aid) if aid else {}
    links = collect_links(dest, meta, hf)
    code = [c for c in links.get("code", []) if c["score"] >= 3]
    official, official_from = (code[0]["url"], "、".join(code[0]["from"])) if code else (None, None)
    if args.code:
        official = args.code.rstrip("/").removesuffix(".git")
        official_from = "--code 手动指定"

    old_meta = dest / "meta.json"
    if not official and old_meta.exists():
        prev = json.loads(old_meta.read_text(encoding="utf-8"))
        official, official_from = prev.get("official_code"), prev.get("official_code_from")
    if not official:
        for p in links.get("project", [])[:2]:
            found = code_from_project_page(p["url"])
            if found:
                official, official_from = found, f"项目页 {p['url']}"
                links.setdefault("code", []).insert(0, {"url": found, "score": 3, "from": ["项目页"]})
                break

    code_dir, clone_state = None, None
    if official:
        repo = official.rstrip("/").split("/")[-1]
        if args.code_dir:
            code_dir = Path(os.path.expanduser(args.code_dir)).resolve()
        elif Path("复现").is_dir():
            code_dir = (Path("复现") / repo.lower() / "code").resolve()
        else:
            code_dir = dest / "code"
        if not args.no_clone:
            clone_state = clone(official, code_dir)
        elif code_dir.exists() and any(code_dir.iterdir()):
            clone_state = "exists"

    meta.update({
        "pdf_pages": npages,
        "has_latex": bool(tex_info),
        "main_tex": tex_info["main"] if tex_info else None,
        "links": links,
        "official_code": official,
        "official_code_from": official_from,
        "code_dir": str(code_dir) if code_dir and clone_state in ("ok", "exists") else None,
        "fetched": datetime.date.today().isoformat(),
    })
    if aid and not meta.get("arxiv_id"):
        meta["arxiv_id"] = aid
    (dest / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    import extract_figures

    items = extract_figures.extract(dest, dpi=args.dpi, quiet=True)
    nfig = sum(1 for it in items if it["kind"] == "figure")
    ntab = sum(1 for it in items if it["kind"] == "table" and it.get("file"))
    nfull = sum(1 for it in items if it.get("mode") == "整页")
    fd = extract_figures.figures_dir(dest).name
    log(f"  ✓ 图 {nfig} 张、表 {ntab} 张 → {fd}/（整页兜底 {nfull} 张）· {fd}/_contact.png")
    if fd != "figures":
        log("    （原 figures/ 已保留，自动裁图输出至 figures-auto/）")
    log(f"  ✓ outline.md · meta.json · {fd}/index.md")

    if official:
        state_map = {
            "ok": f"已浅克隆到 {code_dir}",
            "exists": f"已在 {code_dir}",
            None: "未克隆（--no-clone）",
        }
        state = state_map.get(clone_state, f"克隆失败（{clone_state}）")
        log(f"  代码：{official}（{official_from}）→ {state}")
    else:
        log("  代码：未自动发现官方仓库，可检索后用 --code 补充")
    for p in links.get("project", [])[:2]:
        log(f"  项目页：{p['url']}")


if __name__ == "__main__":
    main()
