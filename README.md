# ZeroHour-paper-reading

面向 AI Agent 的论文精读 Skill：自动拉取论文原文、LaTeX 源码、图表与官方代码，按固定结构分节拆解，并同步沉淀为本地 Markdown 笔记。

## 精读结构

每次只推进一个部分，结束后确认是否继续：

```
Motivation → Method → Training → Data → Example
```

| 部分 | 核心内容 |
|---|---|
| Motivation | 具体问题场景、现有方案瓶颈、本文核心思路 |
| Method | 总览图解读、接口规格、模块职责与设计取舍 |
| Training | 损失函数（Unicode + 数值手算）、训练阶段与源码对照 |
| Data | 单条样本字段与真实数值、预处理管线、数据规模与来源 |
| Example | 端到端张量信息流 + 具体场景结合代码逐步推演 |

## 设计特点

- **图文同步**：涉及图表时先自行查看并展示给用户，先讲图面结构再拆解机制。
- **公式可读**：统一采用代码块 Unicode、符号表与小数值算例，避免渲染失败的裸 LaTeX。
- **分层解释**：遇到理解卡点时自动切换讲解方式（真数算例 → 小尺寸推演 → 朴素方案反证 → 物理类比对照表）。
- **源码核对**：区分论文描述、代码实现与推断，主动指出代码与论文的差异；仓库只读不运行。

## 快速开始

依赖仅需 Python 3 与 PyMuPDF：

```bash
pip install pymupdf
```

将本目录放入 Agent 的 skills 目录（如 `~/.claude/skills/ZeroHour-paper-reading`）或项目根目录，直接发起请求：

```
精读这篇论文：https://arxiv.org/abs/2512.24762
直接看 Data：一条训练样本具体长什么样？
举个具体例子，结合代码把推理流程走一遍
```

可选：执行 `cp assets/profile-template.md profile.md` 配置个人研究背景与偏好（已加入 `.gitignore`）。

## 本地目录与脚本

默认输出至 `./papers/<slug>/`（若当前目录含 `related_work/` 则自动适配），包含 `paper.pdf`、`source/`、`paper.tex`、`paper.txt`、`outline.md`、`meta.json`、`figures/`、`code/` 与 `精读笔记.md`。

## 文件结构

- `SKILL.md`：核心协议与讲解规范
- `AGENTS.md`：自动加载型 Agent 的简明入口
- `assets/notes-template.md`：精读笔记模板
- `assets/profile-template.md`：用户画像模板
- `references/examples.md`：各部分讲解风格与颗粒度参考
- `scripts/`：`fetch_paper.py` / `extract_figures.py` / `crop_figure.py`