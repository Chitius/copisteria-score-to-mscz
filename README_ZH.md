<div align="right">

**中文** · [English](README.md)

</div>

# copisteria-score-to-mscz

[![License: MIT](https://img.shields.io/badge/License-MIT-0f766e.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-2563eb.svg)](pyproject.toml)
[![Outputs: MusicXML · MSCZ · PDF · MIDI](https://img.shields.io/badge/Outputs-MusicXML_%C2%B7_MSCZ_%C2%B7_PDF_%C2%B7_MIDI-1f2329.svg)](#你会得到什么)

**把五线谱 PDF 转成可编辑的 MusicXML、MuseScore 4（`.mscz`）、PDF 与 MIDI**，并自动生成带有识别置信度的辅助核对材料。识别与修复使用本地脚本完成，少量精修工作由 AI 完成（**大肥鱼也可轻松驾驭**），只把人工或 AI 助手的精力聚焦在真正可疑的少数小节上。

本项目不要求 AI 逐小节精细校对，不承诺产出完美转换结果，只求 **用性价比最高的方式将转谱结果提升到只差 人类校对/强模型校对 的最后一公里**。

### 立刻开始

如果已经安装了 MuseScore 4，可以在你的 AI 助手（Deepseek Harness, Codex 等）内，复制 **以下提示词直接使用**：

```
使用 https://github.com/Chitius/copisteria-score-to-mscz 这个 Skill 帮我处理 <你的本地乐谱 PDF 文件路径>，做完整全套交付。
```

实测使用 Deepseek V4.1 Flash **处理一份 10 页左右的钢琴谱在约 20\~30 分钟，官方 API 谷价约 1\~2 RMB.**  根据谱面的页数和复杂程度，耗时和成本可能会有所不同。在 AI 完成工作之后，仍然可以继续对话，授权它精修某些问题。

如果你不希望 AI 在疑难小节上反复观察修改，而是更在意转换速度，可以调整对它的要求：

```
使用 https://github.com/Chitius/copisteria-score-to-mscz 这个 Skill 帮我处理 <你的本地乐谱 PDF 文件路径>，如发现疑难错误不用精细修，快速交付即可。
```

在此要求下，使用 Deepseek V4.1 Flash 通常可在 10 分钟以内完成（如果页数较多，仍然可能更久）。

![19 世纪泛黄历史扫描谱 Zarembski《加沃特舞曲》Op. 29 与交付 MuseScore 4 渲染效果并排对照](docs/images/demo-hero.png)

*《加沃特舞曲》Op. 29 的原谱扫描页与转换后 MuseScore 4 的渲染效果对照*

---

## 核心特性

- **编译器风格修复管线**：60+ 个机械修复 pass 运行到不动点收敛 + 只读验证器（严格守恒发声音符，不凭猜测改音高）；
- **MuseScore 4 `.mscx` 显示层深度修复**：在 MusicXML 导入之后直接修复显示层真实缺陷——隐藏休止符、填充声部、意大利语速度对象、`cresc. ----` 虚线样式、SMuFL 速度音符码位以及八度线回放一致等。
- **Agent 只对 5%–10% 的疑难小节做精修**：默认把超拍、verifier 违规、置信度标红与符头计数异常小节自动打成 `review/triage/` 精读包（每小节含高清原图 + 渲染对照 + XML 上下文），配合受限 notation patch 与强制拍值守恒的 `measure-replace`，大幅节省 Agent 精校时间与成本。
- **多格式与多声部导出**：支持导出 MIDI、拆分独立分谱、生成实音 C 谱，以及对齐跨页省行（休止隐藏谱表）的多声部总谱。

---

## 识别核心：[copisteria](https://github.com/kobimusic/copisteria)

本项目从 **[copisteria](https://github.com/kobimusic/copisteria)**（KobiMusic，Apache-2.0）的逐页识别结果开始。

**[copisteria](https://github.com/kobimusic/copisteria)** 面向真实扫描谱，将页面图像转成 MusicXML：符号检测器首先识别 270 类记号，evidence transformer 再结合整页上下文判断音高、声部、onset、节奏、调号和拍号。除 MusicXML 外，它还输出每个符号的阅读证据和可检查的 HTML 页面。

上游的 [OMR-NED benchmark](https://github.com/kobimusic/copisteria#benchmark) 报告了以下真实扫描集结果；数字是**错误率，越低越好**。其中 copista-28m 在五个数据集合计 735 页上的错误率为 11.3%。

| 系统                  | 弦乐四重奏（252 页） | 艺术歌曲（55 页） | 钢琴谱（112 页） |
| --------------------- | -------------------: | ----------------: | ---------------: |
| **copista-28m** |       **8.6%** |   **16.9%** |  **31.5%** |
| copista-2m            |                11.1% |             17.0% |            34.3% |
| Audiveris 5.11        |                66.9% |             51.8% |            62.6% |

> 这些数字描述的是 **copisteria 本身及上游评测口径**。

本项目在 [copisteria](https://github.com/kobimusic/copisteria) 的识别结果基础上完成整谱合并、结构修复、生成`.mscz` / PDF / MIDI / 分谱，并提供校对辅助材料。

### 本项目改进后效果

在四个公开评测集共 **331 页** 上，使用与上游相同的 [`efficient-musicdiff`](https://github.com/guang-yng/efficient-musicdiff/tree/646bef943f58aba093d467900908a3a455e1beed) 整集汇总公式计算 OMR-NED（越低越好；真值符号数完全一致）：

| 评测集                           |    基线 (All ↓) |  改进后 (All ↓) | 基线 (Notes+Rests ↓) | 改进后 (Notes+Rests ↓) |                                         Δ All / Δ NR |
| -------------------------------- | ---------------: | ---------------: | --------------------: | ----------------------: | -----------------------------------------------------: |
| Polish 历史钢琴扫描谱（112 页）  |           31.76% | **28.19%** |                24.98% |        **20.96%** |                             **-3.57 / -4.03 pp** |
| OpenScore Lieder 扫描谱（55 页） |           16.77% | **15.36%** |                12.54% |        **11.06%** |                             **-1.41 / -1.48 pp** |
| OpenScore Lieder 渲染谱（64 页） |           14.52% | **13.84%** |                 9.57% |         **8.72%** |                             **-0.68 / -0.84 pp** |
| Verovio 合成谱（100 页）         |           12.00% | **10.53%** |                 8.80% |         **7.45%** |                             **-1.47 / -1.35 pp** |
| **合计（331 页）**         | **24.07%** | **21.63%** |      **18.59%** |        **15.83%** | **-2.44 / -2.76 pp**（-13,478 / -14,056 次编辑） |

> **口径说明**：
>
> - 本表沿用上游 `efficient-musicdiff@646bef94` 整集汇总公式，覆盖四个完整公开评测集（`btrkeks/polish-scores`、OpenScore Lieder 扫描/渲染及 Verovio 合成集）；
> - 基线与上游报告的 `31.5%` / `16.9%` 误差在 ~0.2 pp 内

---

## OMR 草稿之后发生了什么

以肖邦 Op. 22 第 21-22 小节为例，下图展示了 `扫描原谱`、`copisteria 产出的 MusicXML 渲染效果`、以及 `本项目产出的 MSCZ 渲染结果`（由 MuseScore 4 渲染）。

![肖邦 Op. 22 m21-22 三行对照：原谱、上游 OMR 直出、机械流水线与显示层修复后渲染](docs/images/demo-omr-xml.png)

可以从图中看到，在 copisteria 结果基础上，本项目管线额外进行了以下修复：

- m21 中跨谱表斜穿音符的旋律连音线被干净归位至上方；
- m21 左手缺失的琶音连音线被补齐；
- m22 小节头多余的倚音被清除；
- m22 左手撞音的连音线也已顺畅修正，同时渐强记号保持完好。

此外，标题、速度和谱面补充信息则可通过带证据的 facts 或受限 patch 由 Agent 注入。

---

## 不止钢琴独奏：艺术歌曲与弦乐四重奏

同一套管线也可处理多声部乐谱，下方为贝多芬艺术歌曲（声乐 + 钢琴，CC0）与莫扎特四声部弦乐四重奏（高音/中音/低音谱号，CC0）的实测对照。

![多声部乐谱对照：贝多芬声乐+钢琴艺术歌曲与莫扎特四重奏](docs/images/demo-multipart.png)

---

## 对照原谱，而不是盲信识别结果

交付时生成两份原谱对照校对材料。对照图中 **红色小节 = 识别引擎置信度偏低（建议重点复核）**，**黄色小节 = 识别引擎置信度次低（建议简单检查）**。

- **`review-sheets.pdf`**：左侧是最终交付乐谱按原扫描页分页渲染的结果，右侧是原始 PDF；同一小节使用相同编号和颜色，优先标出值得人工检查的位置。
- **`review-viewer.html`**（简易交互式网页）：支持 **擦除对比（`Page Wipe`）**、**双页并排对比**、**试听（`Play Bar` / `4 Bars`）**和 **语言切换（`EN / 中文`）** 等功能。

![离线核对页动图演示：整页光学擦除（Page Wipe · Curtain Split）、红/黄优先级列表与播放控制](docs/images/demo-review-html.gif)

- 红色、黄色表示不同的核对优先级，不代表系统已经判定错误。
- `≠` 表示小节时值不合法；**未着色也不等于已经证明正确**。

---

## 你会得到什么

| 文件 / 目录                                            | 用途                                                         |
| ------------------------------------------------------ | ------------------------------------------------------------ |
| `score.mscz`                                           | 经显示层修复的 MuseScore 4 乐谱，可直接播放、编辑、重排版    |
| `score.musicxml`                                       | 合并、修复后的未截断语义主文件，可导入任意制谱软件           |
| `score.pdf`                                            | 交付乐谱的渲染件                                             |
| `review-viewer.html`                                   | 离线交互式光学擦除核对页（双页并排 / 整页与单小节擦除 / 导出待修清单） |
| `review-sheets.pdf`                                    | 全部页面的逐小节对照 PDF                                     |
| `review/triage/`                                       | 存在高危/标红小节时自动生成的定向精读包（高清原图 + XML 上下文） |
| `known-defects.md`                                     | 由报告生成的 “已知缺陷表” （unresolved、未识别符头、推测延音线、截断、findings），交付说明可直接引用 |
| `score.mid` / `parts/` / `score-concert.musicxml`      | 可选导出：MIDI、独立分谱包、实音 C 谱（`--export-midi` / `--export-parts` / `--concert-score`） |
| `report.json` / `review-report.json` / `delivery.json` | 修复轨迹、只读校验结果、页覆盖、符头审计和阻断项             |
| `work/copisteria/`                                     | 逐页 OMR 原始输出，保留用于完整审计追溯                      |

完整交付还保留 `mechanical/` 机械基线和必要的 `forced-truncation/` 可编辑副本，便于对比改动。截断副本不是语义主文件；具体分工见 [`references/delivery.md`](references/delivery.md)。

---

## 工作流程

```text
PDF
  → copisteria 逐页识别 + scorepipe 非侵入式运行时 Hook
  → 逐页 MusicXML + 符号置信度
  → scorepipe 谱面结构修复
  → facts / 受限 notation patch / 拍值守恒 measure-replace（可选、带证据、可追溯）
  → MusicXML 交付文件
  → .mscz 显示层修复 + 转谱结果（可选 MIDI 导出）
  → 只读校验 + 辅助校对材料
```

---

## 快速开始

### 1. 准备依赖与环境诊断

- **Python 3.10+**：运行本项目。
- **[copisteria](https://github.com/kobimusic/copisteria) 与模型权重**：负责 OMR；按[环境配置文档](references/environment.md)准备独立 Python 环境。
- **MuseScore 4**：生成 `.mscz`、渲染 PDF 与导出 MIDI。
- **poppler**：提供 `pdfinfo`、`pdftoppm`、`pdfimages`（及矢量 PDF 取证所需的 `pdftotext`、`pdftocairo`）。

`preflight.py` **严格只读**，不会擅自下载模型、安装系统软件或修改原始 PDF；加上 `--doctor` 会按当前操作系统打印缺项的最短安装与配置命令：

```bash
git clone https://github.com/Chitius/copisteria-score-to-mscz.git
cd copisteria-score-to-mscz
python -m pip install -e .

# 诊断环境缺项并给出当前平台的安装提示：
python scripts/preflight.py --doctor

# 当 copisteria 装在独立虚拟环境里时，首次记录路径到 env.local.json：
python scripts/preflight.py \
  --omr-python "path/to/.venv-copisteria/Scripts/python.exe" \
  --repo "path/to/copisteria" \
  --save env.local.json
```

`env.local.json` 只保存本机工具路径（并被 Git 忽略），后续运行 `convert.py`、`review.py`、`review_sheet.py` 会自动读取它。路径配置详见 [`references/environment.md`](references/environment.md)。

### 2. 从 PDF 生成本地初稿

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" \
  --title "标题" --composer "作曲"
```

这一步完成逐页 OMR、合并修复和渲染。

+ 通常用 CPU 即可，如有需要可考虑 `--device cuda` 提速，局部试跑可加 `--range 1-2`；
+ 需要同时导出 MIDI、分谱或实音总谱时可加 `--export-midi --export-parts --concert-score`。
+ 生成的 `out/score/score.mscz` 可以立即打开，但仍是待复核初稿。

### 3. 生成核对页、高危分诊包与交付目录

如果还没有逐页 facts，先生成机械基线、光学擦除核对页与高危小节分诊包：

```bash
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --skip-facts --title "标题" --composer "作曲" --outdir "review/score"
```

打开 `review/score/review-viewer.html`（或 `review-sheets.pdf`）核对，并查看自动生成的 `review/score/review/triage/manifest.json`（只打包高危/标红小节的原图）。`--skip-facts` 表示不读取逐页 agent facts，命令行显式传入的标题、作曲等 credits 仍会注入；这一版不能描述为“已完成完整人工复核”。

若需要做完整证据化复核与增量修补：

```bash
# 1. 准备逐页视觉核对素材
python scripts/agent_facts.py prepare --pdf "score.pdf" --outdir review/facts

# 2. 若在 review-viewer.html 里额外勾选了疑难小节，可按需重打包分诊素材
python scripts/page_probe.py triage --musicxml out/score/score.musicxml \
  --sheets-dir review/score/review/sheets --selection triage-selection.json -o review/triage

# 3. 校验并合并 facts，经人工审阅 accept 后运行正式交付
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --facts-dir "review/facts" --outdir "review/score"
```

只需要 MusicXML 时，也可以直接处理已有逐页目录（多声部省行谱可传 `--part-map part-map.json`）：

```bash
python -m scorepipe.cli "out/score/work/copisteria" -o "out/score/score.musicxml"
```

---

## facts、patch、精准修补与 AI 助手

- **facts**：注入标题、作曲、速度、排练号以及多声部乐器元数据（`parts`：声部名、简称、乐器预设或 GM 音色）等明确事实；每项必须带页码和证据。见 [`references/facts.md`](references/facts.md)。
- **20 种受限 notation patch**：用音符锚点补入证据充分的 `ottava`（8va/8vb/15ma/15mb，含单和弦同拍）、`tuplet`、`chord-normalize`、`clef`、`key`、`pedal`、`wedge`（hairpin）、`dynamic`、`repeat`、`volta`、`fermata`、`navigation`（`segno`/`coda`）、`ornament`（颤音/波音/回音/单音震音）、`glissando`、`arpeggio`（含跨谱表琶音）、`parentheses`（括号音符/变音记号）、`lyric`（歌词音节与连字符）与 `harmony`（和弦标记），支持精确双端 add/replace/remove 的 `tie` / `slur`。见 [`references/notation-patches.md`](references/notation-patches.md)。
- **受控 corrections（含 `measure-replace`）**：支持人工接受后的单音 `pitch`/`octave`/`duration`/`delete`/`add`，以及面向局部严重坍塌小节（如连音拆散跨声部）的 `measure-replace`（单小节单谱表结构化替换，强制通过精确 `Fraction` 拍值守恒校验与自动局部 `divisions` 抬升，无损保留同小节其他谱表，以及和弦标记、数字低音、中段小节线等非音符元素）。
- **AI 助手**：本仓库提供 [`SKILL.md`](SKILL.md)，约束助手按“纯本地初稿 → 仅对标红/分诊小节用高清+五色谱线引导图精准提案 → 人工审阅接受 → 重验交付”流程工作；助手不得把未接受的提案当作最终结果。

---

## 适用范围与限制

- 面向 **印刷五线谱**，稳定主力场景为 **单 `<part>` 乐谱**（双谱表钢琴谱与单行旋律）。
- **多 `<part>` 乐谱（实验性）**：已支持声乐 + 钢琴艺术歌曲、小型室内乐与乐队总谱的整谱合并、跨页省行休止补全、逐声部修复/截断、实音 C 谱与分谱拆分、单谱表架子鼓 GM 鼓键与镲片 `x` 符头自动映射，以及 `facts.json` 的 `parts` 乐器音色注入。
- OMR 仍可能产生八度、加线、声部、休止符和密集和弦错误。结构校验通过不代表音高正确，**人工核对不可省略**。
- PDF 文字层可能错位或乱码，标题、作曲和速度应以页面视觉证据为准。
- 一次处理一份乐谱；没有内建批处理。扫描倾斜、透视或分辨率过低会显著影响识别质量。

---

## 开发与文档

- [`SKILL.md`](SKILL.md)：agent/运维操作契约。
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 与 [`docs/DESIGN.md`](docs/DESIGN.md)：编译器式架构与开发规范。
- [`references/`](references/)：环境、OMR、facts、复核与交付的详细参考。
- 运行测试前先安装开发依赖：`python -m pip install -e ".[dev]"`；然后运行 `python -m pytest tests -q -p no:cacheprovider`。
- 报告问题时，请附上页码/小节号、对应对照页，以及该页的 OMR `reading.json`；不要附带 `env.local.json` 等本机配置。

---

## 许可证与致谢

本项目使用 [MIT 许可证](LICENSE)。

OMR 由 **[copisteria](https://github.com/kobimusic/copisteria)**（KobiMusic，Apache-2.0）完成；本项目负责其后的非侵入式 Hook、合并、编译器级结构与显示层修复、交互式核对与交付。感谢上游作者开放这项工作，署名见 [`NOTICE`](NOTICE)。`.mscz`、PDF 与 MIDI 的导出使用 MuseScore 4，PDF 页面处理与矢量取证使用 poppler。
