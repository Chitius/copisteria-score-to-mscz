---
name: copisteria-score-to-mscz
description: >
  将印刷乐谱 PDF 转为经过核查的 MusicXML/MuseScore（.mscz）交付物。当用户要求
  “PDF 转 MusicXML”“PDF 转 MIDI”“OMR”“识谱”，或要求用 copisteria/copista
  校对 OMR 输出时使用。覆盖环境配置、逐页 OMR、scorepipe 修复、facts 注入、
  视觉复核和交付。
metadata:
  version: "0.4.3.1"
---

# Copisteria to MSCZ

本文是执行任务的 agent/运维操作契约；机械修复由 `scorepipe` 完成。用户指南见
[`README_ZH.md`](README_ZH.md)（英文版 [`README.md`](README.md)），架构说明见 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)。

## 按需阅读路由（省 token）

不必一上来通读全部 `references/*.md`（总计约 99KB）；按当前任务按需读取：

| 场景 | 必读文档 | 可先跳过 |
|---|---|---|
| 干净矢量导出 / 单钢琴谱初跑 | 本文件快速路径 + [`references/facts.md`](references/facts.md) | `notation-patches.md`、`review.md` |
| 出现跨页/8va/三连音/踏板/连音线缺陷 | [`references/notation-patches.md`](references/notation-patches.md) | — |
| 视觉校对坐标、excerpt、`page_probe` 用法 | [`references/agent-review.md`](references/agent-review.md) | — |
| `review.py` 拦截/对照图分档/交付打包 | [`references/review.md`](references/review.md) / [`references/delivery.md`](references/delivery.md) | `omr.md` |

## 硬性规则

- **没有干净 verifier，不宣布交付**；有视觉交付时还必须重新渲染并打开检查。退出码为 0 不够。
- OMR 只是草稿。保留源 PDF 和 `work/copisteria/` 逐页输出，永不覆盖；始终以逐页目录作为流水线输入，不要把已合并的 `score.musicxml` 反向喂回 `review.py`。
- 不猜测音高、节奏或记号。结构修复必须可追溯；内容修正必须经过明确 reviewer 接受。
- facts、correction、patch 是证据驱动的数据，不是让 agent 直接改 MusicXML/mscz/mscx 的许可。
- 看不清的内容放入 `unresolved`。缺页、未决项或 proposed correction 不得被描述为完整复核。
- 未经用户同意，不下载模型、安装系统包或申请管理员权限。`preflight.py` 只探测环境。
- `env.local.json` 等本机路径配置不得提交或放入交付包。

## 快速路径

```bash
# 1. 环境检查：只报告和记录路径，不安装依赖。
python scripts/preflight.py --save env.local.json

# 2. PDF -> 逐页 OMR -> 修复 -> mscz/PDF；此时仍是初稿（可选 --device cuda / --detector 2m / --range）。
#    谱面有 5 连音 / 11 连音等时，加 --divisions 240（或 2640）：合并后的栅格被抬高，时值等比缩放，
#    发声不变；否则这类 tuplet 在 1/48 栅格上无法表达，tuplet patch 会被拒收。
#    合并后会打印两类 warning，含义不同：「need a grid divisible by N」= 栅格太粗，照建议加 --divisions；
#    「the OMR reading's ... tuplet durations do not add up」= 读者自己的时值就不自洽，加栅格无效，
#    这一小节要用 measure-replace / span-replace 修（--device cuda 在 CPU-only 的 torch 上要到抽页后
#    才失败；现在会在抽页前直接报错并说明是哪个解释器没有 CUDA）。
python scripts/convert.py "score.pdf" --env env.local.json --outdir "out/score" \
  --title "标题" [--subtitle "副题"] --composer "作曲"

# 3. 有逐页 facts 时：复核、三棵交付树、交付版对照图和验收报告（同样自动读取 env.local.json，也支持 --env）。
python scripts/review.py "score.pdf" --pages out/score/work/copisteria \
  --facts-dir review/facts --outdir "review/score"
```

首次跑通、尚无 facts 时，第 3 步改用 `--skip-facts`，并按需重传 `--title` / `--subtitle` / `--composer`：

```bash
python scripts/review.py "score.pdf" --pages out/score/work/copisteria \
  --skip-facts --title "标题" --composer "作曲" --outdir "review/score"
```

这只是机械基线：报告会记录 `facts_skipped`，不能称为完整 reviewed edition。

已有符合页契约的其他 OMR 输出时，可直接进入流水线：

```bash
python -m scorepipe.cli path/to/pages -o out/score/score.musicxml \
  --mscz-out out/score/score.mscz --report out/report.json
```

## 交付物

| 产物 | 含义 |
|---|---|
| `score.musicxml` | 未截断的语义主文件 |
| `score.mscz` | 可编辑交付件；发生 forced 截断时是截断副本 |
| `score.pdf` | 与实际交付 `.mscz` 对应的渲染 |
| `review-viewer.html` | 离线交互式核对页（双页并排 / 整页与单小节光学擦除叠合 / 导出待修清单） |
| `review-sheets.pdf` | 全部逐页小节对照图，人工核对入口 |
| `review/triage/` | 存在高危/标红小节时自动生成的精读切片包（高清原图 + 五色谱线引导 + XML 上下文） |
| `report.json` / `review-report.json` | 修复轨迹、verifier、页覆盖、findings 和阻断项 |
| `known-defects.md` | 由报告自动生成的“已知缺陷表”（unresolved、未识别符头、推测延音线、截断、findings），交付说明直接引用，不必手抄小节号 |
| `review/confidence/` | 符号级 OMR 可疑度热图 |
| `mechanical/` | 不含 agent facts/patches 的机械基线，必须保留 |
| `forced-truncation/` | overfull voice 的可编辑收尾副本，不是语义权威 |
| `semantic/` | 实际截断时保存未截断 reviewed 树 |
| `work/copisteria/` | 逐页 OMR XML、reading JSON 和 HTML，审计证据 |

不要只交付 `.mscz`。给人看的入口：`review-viewer.html`（可点可疑小节、做光学叠合的交互核对页）、
`review-sheets.pdf`（整体扫查/打印用的对照图）、`score.pdf`（最终交付件的渲染）；完整目录约定见
[`references/delivery.md`](references/delivery.md)。

**交付汇报要求**：回答正文里必须**逐条列出全部关键交付件**——至少覆盖 `score.musicxml`、
`score.mscz`、`score.pdf`、`review-viewer.html`、`review-sheets.pdf`、`known-defects.md`、
`review-report.json`、`mechanical/` 和 `work/copisteria/`。**每条写成 Markdown 链接**：标签只用
文件名或短名（必要时加一层区分用的父目录），目标给工作目录相对路径或绝对路径，含空格/非 ASCII 的
目标用尖括号包住，例如 `[score.mscz](<review/score/score.mscz>)`、`[mechanical/](<review/score/mechanical/>)`。
不要把本机绝对路径原样铺在正文里（要留全路径就放在文末的可选“完整路径”附注，或交给
`delivery.json`）。不要写成"产物都在 `review/score/`"，也不要用斜杠串把几件挤成一行。展示卡片通常一次只能放 4 个文件，**不能**替代正文清单：卡片只放最重要的 2–4 件，其余靠
正文链接；缺件、暂缺件同样要列出来并说明原因。

## 工作流

### 1. 检查输入与环境

先读 [`references/environment.md`](references/environment.md)，确认：

- Python 3.10+ 能导入本仓库 `scorepipe`；
- 独立的 copisteria 环境（Python 3.12+）、源码和模型权重可用；推荐优先使用 `Chitius/copisteria` 的 `scorepipe` 分支（自动通过 `FORK_FEATURES` 识别并跳过已原生化的 Hook，同时保留 PDF 矢量八度侧车对账；原版上游 `kobimusic/copisteria` 仍完全兼容）；
- MuseScore 4 可用于 `.mscz`/PDF；只做 MusicXML 时可以不渲染；
- poppler 的 `pdfinfo`、`pdfimages`、`pdftoppm` 可用于页数统计、内嵌扫描提取与视觉复核；矢量 PDF 的
  文字层/取证还需要 `pdftotext` 与 `pdftocairo`（`page_probe.py vector-spans` 和 text-layer facts 会调用）。

确认 PDF 版本、页数、标题/作曲/编曲，以及谱表结构：单 `<part>` 乐谱（双谱表钢琴或单行器乐/声乐）为稳定主力场景；**多 `<part>` 乐谱（实验性）**（如声乐+钢琴、室内乐、乐队总谱）现已支持整谱合并、逐声部修复/截断、单谱表架子鼓自动 GM 鼓键与镲片 `x` 符头归一化，以及 `facts.json` 的 `parts` 乐器注入，但仍属实验性能力，处理前应先告知用户实验性边界，并注意中文/非西文乐器标签需通过 `facts.json` 的 `parts` 显式补齐。同时记录弱起、反复、移调乐器等已知信息。原始 PDF 只读。

### 2. 逐页 OMR 与机械修复

`convert.py` 通过内建 `scorepipe.copisteria` 适配器提取灰度页图，默认经由 `scorepipe/omr_hooks/runner.py` 在进程内挂载非侵入式运行时 Hook 后调用上游 `copisteria.pipeline`（支持 `--detector 28m|2m`、`--device`、`--range`、`--no-omr-hooks`、`--truncate-overfull`），再把**逐页目录**交给 scorepipe。页契约见 [`references/omr.md`](references/omr.md)。流水线按 structural（含复拍子/切分连梁分组 `BeamGrouper` 与保留连音组的声部合并）→ inject → display 运行到不动点，然后执行只读 verifier。

检查 `report.json`：所有阶段必须 `stable=true`，交付件的 `verifier` 必须为空；无法解释的
`measure-length`、hidden-rest 或导入差异都要追查。存在 ground truth 时再运行对应 comparator。

### 3. 收集 facts 与受限 patch

文字层只是 producer，不是 ground truth。添加 facts 前读
[`references/facts.md`](references/facts.md)。每条 credit/mark/part 必须有 `page`、`evidence` 和
`bbox`/`crop`；`rit.`、`rall.`、`accel.` 等渐进速度术语还必须提供 `gradual`；谱面没印节拍器数字的速度词（`Vivace`、`Andante`…）必须提供 `tempo_word`，否则在 MuseScore 里只是纯文字、没有速度效力；谱面印成 `cresc. ----` / `dim. ----` 的带虚线文字必须提供 `"dashes": true`（跨度用 `length_measures`），否则虚线丢失；**凡有对应 `notation_patches` op 的记号（`8va`/`8vb`/`15ma`/`15mb`、`Ped.`/`*`、力度 `mf`/`pp` 等）严禁以裸文字 `marks[].text` 注入**（除非人工明确要保留非功能性手打文字并显式写 `"literal_text": true`）；升级 OMR 漏检或手打 `8va` 时请用 `ottava` patch 并按需加 `"shift_pitch": true` 同步移高音符发声八度。多 `<part>` 乐谱可通过 `parts` 指定各声部名称、简称与乐器预设/GM 音色。

```bash
# 3.1 准备源页图与 manifest（含 pdf_sha256 / dpi / 像素尺寸）
python scripts/agent_facts.py prepare --pdf "score.pdf" --outdir review/facts

# 3.2 宏观→微观校谱：先整谱概览 + 当页摘要，再用 systems/stack/crop 信号驱动定向核查（不必逐小节盲裁）
# 源文件是矢量 PDF 时，先用文本层列出全部印刷记号并逐条与 OMR 已有记号对账（present / present-as-text / missing），
# 只对 missing 与 present-as-text 写 facts/patches；每条建议都要用 crop 看一眼原页再确认
python scripts/agent_facts.py draft --pdf "score.pdf" --pages-dir review/facts --dets-dir out/score/work/pages \
  --musicxml-dir out/score/work/copisteria --musicxml out/score/score.musicxml --printed-offset 1 -o review/facts/draft.json
# 写 dynamic/ottava/pedal/wedge patch 前先用 survey/directions/spanners 反查 OMR 是否已写出，避免重复注入
python scripts/page_probe.py survey --musicxml out/score/score.musicxml --page-xml-dir out/score/work/copisteria
python scripts/page_probe.py excerpt --musicxml out/score/score.musicxml --page-xml-dir out/score/work/copisteria --page 1 --summary
python scripts/page_probe.py systems --pages-dir review/facts --page 1 --json
# 先列出本页每个系统的小节格与编号，再把文字层/检出框的坐标放进去定位（矢量 PDF 加 --pdf 用印刷小节号锚定）
python scripts/page_probe.py measures --pages-dir review/facts --page 1 --dets-dir out/score/work/pages --musicxml-dir out/score/work/copisteria --pdf "score.pdf" --printed-offset 1
python scripts/page_probe.py place --pages-dir review/facts --page 1 --dets-dir out/score/work/pages --musicxml-dir out/score/work/copisteria --bbox "442,311,455,324" --placement above
python scripts/page_probe.py grid --pages-dir review/facts --page 1 -o review/facts/grid-p1.png
# （仅矢量 PDF）先让工具列出 8va/15ma 括号、cresc./rit. 虚线与 Ped. 实线踏板证据（均为 proposed），
# 再用 crop/ink-bbox/annotate 逐条核实，不要凭此直接写 patch。
# Sibelius/Finale 的 "8va" 在无 ToUnicode 的字体里，文字层取不到，这类虚线会以 `ottava?` 候选行
# 输出（带它左侧的字形位置）；候选行同样只是证据，仍需 crop 确认 8va 还是 8vb 再写 patch。
python scripts/page_probe.py vector-spans --pdf "score.pdf" --page 1 --json
# （位图扫描件或密集谱表，不依赖矢量 PDF）按系统条重跑 OMR 检测，查出整页漏检的 8va/力度/踏板并可导出 draft patches
python scripts/page_probe.py rescan --run out/score --page 1 --emit-patches review/rescan-ottava.json
python scripts/page_probe.py crop --pages-dir review/facts --page 1 --system 1 --zoom 2 --staff-guides -o review/facts/crop-p1-s1.png
python scripts/page_probe.py triage --musicxml out/score/score.musicxml --sheets-dir review/score/review/sheets \
  --report review/score/review-report.json --rescan -o review/triage
python scripts/page_probe.py ink-bbox --pages-dir review/facts --page 1 --bbox "60,60,300,180" --json
# 查“这块区域被识别成了什么”：按坐标窗列出 OMR 检出（--cls-prefix all 看全部类别，默认只看 note*）
python scripts/page_probe.py notes --dets-dir out/score/work/pages --page 1 --bbox "2200,3040,2960,3660" --bbox-space image-px --cls-prefix all --json

# 3.3 严格校验并合并（含 bbox 墨迹/检出框检查与页覆盖）
python scripts/agent_facts.py validate --facts review/facts/agent-page01.json --pages 2 --dets-dir out/score/work/pages --strict-bbox
python scripts/agent_facts.py merge --parts review/facts/agent-page*.json --pages 2 --dets-dir out/score/work/pages --strict-bbox \
  -o review/facts/facts.json
```

标准视觉校谱方法论（**宏观→微观：先 `excerpt` + `grid`，再 `crop` / `ink-bbox` / `columns`**）与 `page_probe.py` 子命令速查表见 [`references/agent-review.md`](references/agent-review.md)：不要手写一次性脚本翻整份 `score.musicxml` 或眼估 `bbox`，保留原谱 credit 印刷前缀并按左右侧标注 `justify`；若使用像素坐标必须显式写 `"bbox_space": "image-px"`。`merge --pages N` 检查页覆盖并写出 `facts-corrections.json` 与 `facts-report.json`（含 `bbox_warnings`）。
音高/八度/时值/删除/补音/单小节替换/片段替换 `corrections` 不会自动应用。`kind: "delete"` 删除已核实不存在的 OMR 幽灵音符（不写 `to`）；`kind: "add"` 用 `pitch` 补回原谱印了而 OMR 没写的音：把同一声部里时值相同的休止符变成该音符（需写 `duration`），或用 `"chord": true` 给同一位置的已有和弦加一个成员；`kind: "measure-replace"` 仅用于局部结构严重损坏的小节（如连音拆散跨声部），按单小节单谱表的结构化 `voices`/`events` 替换；`kind: "span-replace"` 是它的窄版本，只替换**一个谱表、一个声部、一段 beat**（`start_beat`/`end_beat` + `events`，事件可带 `tuplet`），用于 OMR 把快速跑动合并成普通音符的连音段——不必重打整小节。两者提交前都强制通过精确拍值守恒与整除栅格校验（`span-replace` 还校验片段恰好处在小节内，并保留同小节其他声部）；两者重建小节时都会保留非音符元素（和弦标记、数字低音、中段小节线、书签），不会因为重打声部而丢掉印刷内容。人类审阅后可通过 `scripts/notation_patches.py accept --corrections ...` 升级为 `accepted`，再传给 `review.py --corrections ...`（或用 `scripts/notation_patches.py apply --corrections ...` 单独应用）在唯一音符锚点上受控应用并重新渲染（完整协议见 [`references/facts.md`](references/facts.md)）。
此外流水线会在 `report.json` 的 `analysis` 及 `review-report.json` 的 `advisories` 中自动报告 `extreme-chord-span`（和弦跨度 > 2 个八度）、`extreme-ledger-lines`（单音 > 6 条加线）与 `tie-tied-mismatch`（`<tie>` 与 `<notations><tied>` 只写了一侧，发声与刻画不一致）只读提示；矢量 PDF 还可用 `page_probe.py notehead-audit --pdf ... --musicxml ... --pages-dir ... --dets-dir ...` 逐个符头核对印刷谱与 OMR 检测，列出漏识别的符头及其小节，用 `page_probe.py glyphs` 列出页面印刷的全部音乐字形。

位图扫描页另有一条只读自查：`page_probe.py key-audit --pages-dir <OMR 页图> --musicxml-dir <逐页 XML> --musicxml out/score/score.musicxml` 把每个 `keySig_*` 检出放回系统与小节，和“该小节实际调性”对账——调号只在系统起始与转调处印刷，谱内重复当前调性的检出几乎一定是和弦上的变音记号簇被当成调号（此时该拍变音丢失、音高整体偏一个调，verifier 仍为 clean），会以 `redundant-mid-system` / `unrecorded-key-change` / `system-start-key-mismatch` 三种证据列出小节号，供人工 crop 核对；它只给证据，不提案、不改谱。`review.py` 每次运行也会自动跑同一审计（`--no-key-audit` 可关），命中项写入 `review-report.json`/`delivery.json` 的 `key_audit`，并把要点放进 `advisories` 与 `findings`。

`ottava`（8va/8vb/15ma/15mb，含单和弦同拍）、受限 `tuplet`（含可选逐音时值表 `notes`，可修复混合时值或漏附点三连音，不改音高）、`chord-normalize`（把一个和弦各成员写成同一 `type`/附点，绝不改时值）、`clef`、`key`、`pedal`、`wedge`（hairpin）、`dynamic`、`repeat`、`volta`、`fermata`、`navigation`（`segno`/`coda`）、`ornament`（含单音 `tremolo`）、`glissando`、`arpeggio`（含跨谱表）、`parentheses`（括号音符/变音记号）、`tie`、`slur`（均为精确双端 add/replace/remove）、`lyric`（歌词音节与连字符）和 `harmony`（和弦标记）使用音符锚点 patch，不用像素范围直接改谱：

```bash
python scripts/notation_patches.py map --input out/score/score.musicxml -o review/score-map.json
python scripts/notation_patches.py accept --patches review/patches.json \
  --musicxml out/score/score.musicxml --indices 0 --reviewer "reviewer" -o review/patches.accepted.json
python -m scorepipe.cli path/to/pages -o out/score/score.musicxml \
  --mscz-out out/score/score.mscz --patches review/patches.accepted.json
```

起止点必须落在真实 staff/measure/beat 上，patch 必须先被接受。渲染后检查实际覆盖范围；不确定就保留
`unresolved`。完整约束见 [`references/notation-patches.md`](references/notation-patches.md)。

### 4. 运行 review 与视觉复核

```bash
# 快速迭代检查（复用 mechanical 基线，跳过 forced/confidence/sheets/triage/符头审计；
# 报告带 preset: "dev"，仅作 interim 验证，不可作最终交付）
python scripts/review.py "score.pdf" --pages path/to/omr-pages \
  --facts-dir review/facts --outdir review/score --dev

# 完整交付验收（可选 --triage-rescan 在自动生成 review/triage/ 时附带三视图 OMR 复检共识）
python scripts/review.py "score.pdf" --pages path/to/omr-pages \
  --facts-dir review/facts --patches review/patches.accepted.json --outdir review/score
```

缺页、`unresolved`、proposed correction 或 patch 校验失败会默认阻断 reviewed pipeline。
`--allow-unresolved` / `--allow-corrections` 只用于临时试跑，覆盖项仍留在报告中。若某条 `unresolved` 经人工看过原页确认“这处确实无法从扫描件读出”，用 `--accept-unresolved <小节>[:<页>] --accept-reason "<理由>"` 接受它：条目保留原证据并记录进 `accepted_unresolved`，`known-defects.md` 标为 “unresolved (accepted)”，交付仍 `ready` 且不再因为这一条被打成 interim；未被接受的未决项照旧阻断。选择器匹配不到任何未决项会直接报错（防止把小节号的笔误当成已接受）。

**默认不要开 `--page-breaks-from-scan`。** 它把扫描页的分页（每页小节数）写成硬分页符（`LayoutBreak`）塞进交付 `.mscz`；逐页完全对齐是对照材料的诉求——`review-sheets.pdf` 与 `review-viewer.html` 本来就在自己的渲染副本上分页，不依赖这一步；交付件用 MuseScore 自己的分页更好读，也不会给用户后续重排版留下会打架的硬断点（MuseScore 编辑界面还会在谱表上显示分页符标记）。**只有用户明确要求“交付的 `.mscz`/`score.pdf` 与印刷版逐页对齐”时才加这个参数**，别把它当成默认的质量改进。

用户确实要同分页时再用：若谱面 staff 尺寸装不下扫描页的小节数，强制分页只会把页数变多，此时交付件会退回 MuseScore 自己的分页并在 `page_breaks.applied=false` 记一条 finding；要真正同分页就加 `--fit-pages` 自动按 `<spatium>` 缩放页样式并二分回退到“仍能装下且尽量大”的字号，尝试次数与最终字号记录在 `review-report.json` 的 `page_breaks.fit`，并会自动补一条“排版比印刷版更密”的 finding（细节见 [`references/review.md`](references/review.md)）。
若某条 verifier finding 已由人工核对确认属于原谱自身特性或已知可接受尾差，可用 `--accept-verifier <measure:code>[,...]` 与 `--accept-reason "<原因>"` 显式记入 `review-report.json` 的 `accepted_findings`；若末小节所有声部均提前结束，可按需传 `--pad-last-measure`。

review 自动生成两类辅助图：

- `review/confidence/`：符号级热图。红色表示存在性不确定（最该先看：可能是漏读或凭空多出的记号），
  琥珀色表示上下文改写了识别器的选择，黄色表示属性概率偏低；编号只是建议查看顺序。
- `review/sheets/` + 根目录 `review-sheets.pdf`：左侧为**最终交付乐谱**（优先 `score.mscz`，无 `.mscz` 时用修复后的 `score.musicxml`）按扫描页边界分页渲染的结果，右侧为原始扫描，同一小节同色同号，`≠` 表示时值不符；`review_sheet.md` 给出跨页核对顺序。验收时检查 `review/sheets/review_sheet_summary.json` 的 `render_mode` 应为 `score-mscz` 或 `score-musicxml`（若退回 `raw-pages` 或出现 `score_measure_count_mismatch` 需明确报告，不要当成正常对齐；`--raw-pages` 仅用于调试原始 OMR）。

两者都是审查辅助，失败记录为 finding，不代替 verifier，也不证明未标色内容正确。对齐与分档细节见
[`references/review.md`](references/review.md)。

至少重新渲染并检查：首尾系统、页缝、弱起和小节号、密集钢琴系统、跨页 tie/slur、patch 覆盖范围、
文字/credit 位置。没有新渲染，不得声称视觉问题已经修复。

### 5. 理解三棵交付树

- `mechanical/` 是无 agent facts/patches 的对照基线。基线不干净会记入 findings，但不阻止后续
  forced 修复；真正验收门是实际交付件。
- 根目录 `score.*` 是 reviewed 交付。根 `score.musicxml` 始终保持未截断的语义主文件。
- `forced-truncation/` 对 overfull voice 强制收尾以便 MuseScore 编辑，必须标记
  `semantic_authority: false`。`truncation-report.json` 列出每个删除或缩短操作，agent 必须转告用户。
- **不一定会有这棵树**：reviewed 运行干净时它是 `not-needed`（不建目录）；reviewed 运行里已经有
  截断修不好的 finding（`tuplet-structure`、`direction-conflict`、`octave-shift-fold-mismatch`、
  `chord-member-mismatch` 等）时同样 `not-needed`，`reason` 会点名这些 code —— 此时交付件就是未截断的
  reviewed 树，`content_loss` 为 0，唯一的 blocker 是 reviewed 运行自身的退出码。遇到这种状态不要
  去等 `semantic/`，也不要在交付说明里写“已截断”。
- 实际发生截断时，根 `score.mscz` / `score.pdf` 来自 forced 副本，`rendered/` 与 `review-sheets.pdf` 也均基于该交付 `.mscz` 生成；未截断 reviewed 树移入 `semantic/`。不要把截断称为语义修复。

### 6. Agent 提案边界

Agent 是 producer，不是最终改谱者：

1. 对照源 PDF 页图和 `score-map.json`，不以修复后的乐谱代替原页。
2. 每个实际查看的页面都产出 `agent-pageNN.json`，并准确声明 `producer.pages`。
3. 音高/节奏疑点放入 `corrections`，8va/tuplet 等放入 `patches`，初始均为 `status: proposed`。
4. 不在提案阶段直接编辑乐谱，也不自行接受提案；validate/merge、reviewer 接受、apply、重新渲染，
   这个顺序不可省略。

`review-report.json` 的 `inferred_ties` 会列出 `restore_page_ties` 从其它音高推测到和弦成员上的
延音线。agent 必须对照原谱检查这些位置；视觉确认属于独立声部后，可用带证据且经 reviewer 接受的
`tie` + `mode: remove` patch 精确撤销。该提示不阻断交付，原推测与 retraction 都必须保留在报告中。

完整协议见 [`references/agent-review.md`](references/agent-review.md)。

## 交付前验收

- [ ] 所有阶段 `stable=true`，实际交付件 verifier 为空（含 `tuplet-structure`、`direction-conflict`）。
- [ ] 页覆盖完整；`unresolved`、correction、override、`accepted_findings` 和已知 OMR 缺陷均已说明。
- [ ] 所有 facts/patches 的 `bbox` 经 `page_probe.py` / 墨迹校验核对，无空框或越界报警。
- [ ] `mechanical/` 与 reviewed 树均保留；发生截断时 `semantic/` 和截断报告齐全。
- [ ] `score.musicxml`、`.mscz`、`score.pdf`、`review-sheets.pdf` 与报告均存在。
- [ ] 对照图已打开检查，首尾、至少一个密集页和一个页缝已人工复核。
- [ ] 已知缺陷按小节列出；保留源 PDF、`work/copisteria/` 和审查证据，不附带本机配置。

按 [`references/delivery.md`](references/delivery.md) 完成交付。若 MuseScore 不可用，使用显式的
MusicXML-only 回退：

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" --no-mscz --no-pdf

python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --facts-dir "review/facts" --outdir "review/score" \
  --no-mscz --no-pdf --allow-incomplete-delivery
```

这只是 **interim** MusicXML 与报告交付；`--allow-incomplete-delivery` 会保留缺失产物记录。
必须明确说明未生成 `.mscz`、乐谱 PDF 和渲染视觉复核，不要伪造渲染或视觉验收结论，也不得
将其描述为完整交付。
