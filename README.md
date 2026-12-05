<div align="right">

**中文** · [English](README_EN.md)

</div>

# copisteria-score-to-mscz

[![License: MIT](https://img.shields.io/badge/License-MIT-0f766e.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-2563eb.svg)](pyproject.toml)
[![Local Core: $0 API](https://img.shields.io/badge/Local_Core-%240_API-16a34a.svg)](#工作流程)
[![Outputs: MusicXML · MSCZ · PDF · MIDI](https://img.shields.io/badge/Outputs-MusicXML_%C2%B7_MSCZ_%C2%B7_PDF_%C2%B7_MIDI-1f2329.svg)](#你会得到什么)

**把印刷五线谱 PDF 转成可编辑的 MusicXML、MuseScore 4（`.mscz`）、PDF 与 MIDI，并自动生成离线光学擦除核对页与高危小节精读包。**

识别、编译器级结构修复、MuseScore 显示层精修与渲染全部在本地完成（**纯本地核心零外部 API 成本**）。项目的目标是交付一份**可靠、可审计、能直接编辑的乐谱版本**，并把人工或 AI 助手的核对精力精准聚焦在真正可疑的少数小节上。

---

## 核心特性

- **编译器级不动点管线（MIT · 轻依赖）**：61 个机械 pass + 1 个只读分析 pass，全部声明所有权与单调指标，运行到不动点收敛 + 只读 verifier（1,500+ 项自动化测试，严格守恒发声音符，不凭猜测改音高）；核心包仅依赖 `pillow` 和 `numpy`。
- **MuseScore 4 `.mscx` 显示层深度修复**：在 MusicXML 导入之后直接修复显示层真实缺陷——隐藏休止符、填充声部、意大利语速度对象、`cresc. ----` 虚线样式、SMuFL 速度音符码位（避免 `♩` 印成字母）以及八度线回放一致；语义权威 `score.musicxml` 永远不截断。
- **离线交互式光学擦除核对页（`review-viewer.html`）**：无需后端服务与外部 CDN，双击浏览器即可离线打开，提供**双页并排同步高亮**、**整页光学擦除 / 红青差异叠合**与**单小节自动对齐光学擦除**（即使系统换行不同也能按小节线 1:1 叠合），支持一键勾出疑难小节导出 `triage-selection.json`。
- **只修 5%–10% 标红小节的增量精修闭环**：`review.py` 默认把超拍、verifier 违规、置信度标红与符头计数异常小节自动打成 `review/triage/` 精读包（每小节含高清原图 + 渲染对照 + XML 上下文），配合 20 种受限 notation patch 与强制拍值守恒的 `measure-replace`，大幅节省精校时间与成本。
- **多格式与多声部导出**：支持 `--export-midi` 导出 MIDI、`--export-parts` 拆分独立分谱、`--concert-score` 生成实音 C 谱，以及通过显式 `--part-map` 对齐跨页省行（休止隐藏谱表）的多声部总谱。

---

## 识别核心：[copisteria](https://github.com/kobimusic/copisteria)

本项目从 **[copisteria](https://github.com/kobimusic/copisteria)**（KobiMusic，Apache-2.0）的逐页识别结果开始。copisteria 面向真实扫描谱，将页面图像转成 MusicXML：符号检测器识别 270 类记号，evidence transformer 再结合整页上下文判断音高、声部、onset、节奏、调号和拍号。除 MusicXML 外，它还输出每个符号的阅读证据和可检查的 HTML 页面。

上游的 [OMR-NED benchmark](https://github.com/kobimusic/copisteria#benchmark) 报告了以下真实扫描集结果；数字是**错误率，越低越好**：

| 系统                  | 弦乐四重奏（252 页） | 艺术歌曲（55 页） | 钢琴谱（112 页） |
| --------------------- | -------------------: | ----------------: | ---------------: |
| **copista-28m** |       **8.6%** |   **16.9%** |  **31.5%** |
| copista-2m            |                11.1% |             17.0% |            34.3% |
| Audiveris 5.11        |                66.9% |             51.8% |            62.6% |

上游还报告 copista-28m 在五个数据集合计 735 页上的错误率为 11.3%。这些数字描述的是 **copisteria 本身及上游评测口径**，不是本项目修复后的准确率。

本项目的职责是承接这些逐页草稿：在进程内挂载非侵入式运行时 Hook（不修改上游源码），完成整谱合并、结构与显示层修复、生成 `.mscz` / PDF / MIDI / 分谱，并提供逐小节与光学擦除核对材料。如果只需要原始 OMR 或研究识别模型，可以直接使用 copisteria。

---

## 先看效果：OMR 草稿之后发生了什么

下面是示例乐谱 m16–18，依次放入原谱、OMR 原始 MusicXML 和修复后 MusicXML。两份 XML 都由 MuseScore 直接渲染；原谱在此处跨页，因此第一组包含两条谱表。

![原谱、OMR 原始 MusicXML 与修复后 MusicXML 的单行对照](docs/images/demo-omr-xml.png)

这个片段主要展示**连梁分组和局部排版的整理**，例如 m16/m18 低音按拍重排连梁分组，清理 m17 末的冗余跨页谱号，并恢复 m18 的圆滑线。它不是识别准确率的证明；原谱与结果之间的音高、声部等差异仍需人工核对。小节时值、连线和 MuseScore 导入后的结构由报告与 review 工具另行检查。

它**不会凭猜测改音高**。标题、速度和谱面补充信息通过带证据的 facts 或受限 patch 注入。

---

## 对照原谱，而不是盲信识别结果

交付时默认生成两份互补的核对入口：

- **`review-viewer.html`**（离线交互式网页）：双击打开，支持**双页并排同步高亮**、**整页光学擦除 / 透明度 / 红青差异叠合**、**单小节自动对齐光学擦除**，以及点击优先级列表快速跳转并导出待修小节 `triage-selection.json`。
- **`review-sheets.pdf`**（适合打印与归档）：左侧是最终交付乐谱（优先使用 `score.mscz`，无 `.mscz` 时退回修复后的 `score.musicxml`）按原扫描页分页渲染的结果，右侧是原始扫描；同一小节使用相同编号和颜色，优先标出值得人工检查的位置。

![逐页小节对照图：左侧渲染，右侧原始扫描](docs/images/demo-3-final.png)

- 红色、黄色表示不同的核对优先级，不代表系统已经判定错误。
- `≠` 表示小节时值不符；未着色也不等于已经证明正确。
- `review/confidence/` 提供符号级热图；`review/triage/` 自动为 P0/P1 高危小节打包高清切片、五色谱线引导图与 XML 上下文。

---

## 你会得到什么

| 文件 / 目录                                                  | 用途                                                                                                  |
| ------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------- |
| `score.mscz`                                               | 经显示层修复的 MuseScore 4 乐谱，可直接播放、编辑、重排版                                             |
| `score.musicxml`                                           | 合并、修复后的未截断语义主文件，可导入任意制谱软件                                                    |
| `score.pdf`                                                | 交付乐谱的渲染件                                                                                      |
| `review-viewer.html`                                       | **离线交互式光学擦除核对页**（双页并排 / 整页与单小节擦除 / 导出待修清单）                      |
| `review-sheets.pdf`                                        | 全部页面的逐小节对照 PDF                                                                              |
| `review/triage/`                                           | 存在高危/标红小节时自动生成的定向精读包（高清原图 + 五色谱线引导 + XML 上下文）                       |
| `known-defects.md`                                         | 由报告生成的“已知缺陷表”（unresolved、未识别符头、推测延音线、截断、findings），交付说明可直接引用     |
| `score.mid` / `parts/` / `score-concert.musicxml`      | 可选导出：MIDI、独立分谱包、实音 C 谱（`--export-midi` / `--export-parts` / `--concert-score`） |
| `report.json` / `review-report.json` / `delivery.json` | 修复轨迹、只读校验结果、页覆盖、符头审计和阻断项                                                      |
| `work/copisteria/`                                         | 逐页 OMR 原始输出，保留用于完整审计追溯                                                               |

完整交付还保留 `mechanical/` 机械基线和必要的 `forced-truncation/` 可编辑副本，便于对比改动。截断副本不是语义主文件；具体分工见 [`references/delivery.md`](references/delivery.md)。

---

## 工作流程

```text
PDF
  → copisteria 逐页识别 + scorepipe 非侵入式运行时 Hook（谱表/音位护栏、跨谱表快速连梁、三连音、双音震音）
  → 逐页 MusicXML + 符号置信度（可选 --part-map 对齐跨页省行总谱）
  → scorepipe 结构不动点修复（合并、声部、时值、连梁、跨页延音/圆滑线）
  → facts / 受限 notation patch / 拍值守恒 measure-replace（可选、带证据、可追溯）
  → MusicXML 语义主文件（可选 --concert-score / --export-parts）
  → MuseScore 4：.mscz 显示层不动点修复 + score.pdf（可选 --export-midi）
  → 只读校验 + review-sheets.pdf + review-viewer.html + review/triage/ 高危小节精读包
```

运行时 Hook（`scorepipe/omr_hooks/`）在进程内非侵入式挂载，不修改上游 `copisteria` 源码，需要对照原生输出时可用 `--no-omr-hooks` 关闭。修复阶段重复运行到不动点，再由独立只读校验器检查结果；命令成功退出并不等于可以跳过渲染核对。

---

## 快速开始

### 1. 准备依赖与环境诊断

- **Python 3.10+**：运行本项目。
- **[copisteria](https://github.com/kobimusic/copisteria) 与模型权重**：负责 OMR；按上游文档准备独立 Python 环境。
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

`env.local.json` 只保存本机工具路径，已被 Git 忽略，不要提交；后续运行 `convert.py`、`review.py`、`review_sheet.py` 会自动读取它。路径配置详见 [`references/environment.md`](references/environment.md)。

### 2. 从 PDF 生成本地初稿（$0 外部成本）

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" \
  --title "标题" --composer "作曲"
```

这一步完成逐页 OMR、合并修复和渲染。有 NVIDIA GPU 可加 `--device cuda` 提速，低配环境可用 `--detector 2m`，局部试跑可加 `--range 1-2`；需要同时导出 MIDI、分谱或实音总谱时可加 `--export-midi --export-parts --concert-score`。生成的 `out/score/score.mscz` 可以立即打开，但仍是待复核初稿。

### 3. 生成核对页、高危分诊包与交付目录

如果还没有逐页 facts，先生成机械基线、光学擦除核对页与高危小节分诊包：

```bash
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --skip-facts --title "标题" --composer "作曲" --outdir "review/score"
```

双击打开 `review/score/review-viewer.html`（或 `review-sheets.pdf`）核对，并查看自动生成的 `review/score/review/triage/manifest.json`（只打包高危/标红小节的高清原图与五色谱线引导图）。`--skip-facts` 表示不读取逐页 agent facts，命令行显式传入的标题、作曲等 credits 仍会注入；这一版不能描述为“已完成完整人工复核”。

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

- 面向**印刷五线谱**，稳定主力场景为**单 `<part>` 乐谱**（双谱表钢琴谱与单行旋律）。
- **多 `<part>` 乐谱（实验性）**：已支持声乐 + 钢琴艺术歌曲、小型室内乐与乐队总谱的整谱合并、显式 `--part-map` 跨页省行休止补全、逐声部修复/截断、实音 C 谱与分谱拆分、单谱表架子鼓 GM 鼓键与镲片 `x` 符头自动映射，以及 `facts.json` 的 `parts` 乐器音色注入；复杂打击乐连音与中文乐器标签仍需结合 `review-viewer.html` / `review-sheets.pdf` 人工复核。手写谱、简谱、六线谱不属于已验证场景。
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
