# Agent 指引

本目录用于分节精读学术论文：先获取本地材料（PDF、LaTeX 源码、裁剪图表、官方代码），再按 `Motivation → Method → Training → Data → Example` 顺序逐步讲解并维护 `精读笔记.md`。

收到论文精读、拆解或讲解请求时：
1. 阅读 `SKILL.md` 并严格按流程执行，不以简短摘要敷衍。
2. 运行 `scripts/fetch_paper.py` 获取材料，检查 `figures/_contact.png` 确认裁图质量。
3. 预读 `outline.md`、`paper.tex` 与关键图表（首次使用前浏览 `references/examples.md`），按 `profile.md` 调整深浅。
4. 涉及图表时直接展示并先说明读法；公式使用代码块 Unicode、符号表与数值算例；每次只讲一部分，结束后确认是否继续。
5. 官方代码仅用于核对实现，不运行脚本、不安装依赖。

运行依赖：Python 3 + PyMuPDF（`pip install pymupdf`）。
