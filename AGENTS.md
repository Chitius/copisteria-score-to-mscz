# AGENTS.md

本文件面向**开发和维护本代码库**的 Coding Agent（快速约束、架构红线与实测踩坑备忘）。
如果你是**使用本工具将 PDF 转成乐谱交付**，请遵循 [`SKILL.md`](SKILL.md)，不要混用两份契约。

---

## 项目概览与文档入口

- 核心包：`scorepipe/`（MusicXML 结构修复、facts/patches 注入、`.mscz`/`.mscx` 显示层修复、只读 verifier、置信度热图、逐小节对照图、页面版式定位 `page_layout.py`、文本层记号清单 `marks_draft.py`、上游 `copisteria` 适配与非侵入式运行时 Hook `scorepipe/omr_hooks/`）。
- 运维脚本：`scripts/`（`preflight.py`、`convert.py`、`review.py`、`review_sheet.py`、`review_confidence.py`、`agent_facts.py`、`notation_patches.py`、`page_probe.py`）。
- 架构与规范：[`docs/DESIGN.md`](docs/DESIGN.md)、[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)、[`references/`](references/)。
- 本地后续大项规划：本地文件 `TODO.md`（已写入 `.gitignore` 忽略，**不要提交**；干净克隆中没有此文件，故不提供链接）。

---

## 架构红线（不可破坏）

1. **一属性一写手 + 单调不动点**：
   - 每个机械 pass 必须声明 `PassSpec.owns` 与单调指标 `measure`，同 phase 内不允许两个 pass 声明同一个 `owns` 属性（`scorepipe.core.registry.validate_all` 强制检查）。
   - 新增机械 pass 后，必须在 `tests/test_pass_sanity.py` 注册对应 fixture 与契约测试（验证发声不变式、幂等性、不新增 verifier 违规）。`FACTORIES` 的值可以是单个工厂，也可以是工厂列表：同一 pass 的多种输入形状（空输入、并行跨、嵌套跨、残缺起始等）各给一个 fixture，测试会按 `<pass>-<i>` 分别展开。
   - Analysis pass 和 verifier 必须严格只读（禁止修改文档）。
2. **语义权威边界**：
   - `score.musicxml` 永远保持未截断的语义主文件；`truncate_overfull_mscx`（forced-truncation）仅作用于 `.mscx` 显示层，且必须诚实记录所有删除/缩短操作。
   - 机械 pass 不得凭猜测改音高；外部视觉信息只能通过带证据的 `facts` / 受限 `patches` 注入。
   - `restore_page_ties` 给未显式配对的和弦成员推测补线时，必须用 `INFERRED-TIE` note 记录双端锚点并进入 `review-report.json` / `delivery.json` 的 `inferred_ties`。该提示不阻断交付；视觉确认后只能通过 accepted-only 的 `tie` + `mode: remove` patch 在 structural 后精确撤销，原推测与 retraction 均保留。`tie` / `slur` patch 均支持精确双端 add/replace/remove，必须统一在 structural 后应用，避免恢复与 reconciliation pass 重写。
3. **对照图与 OMR 边界**：
   - `review-sheets.pdf`（`scorepipe/proof_sheet/`）左列默认渲染**最终交付乐谱**（优先 `score.mscz`，无 `.mscz` 时退回修复后的 `score.musicxml`），通过注入扫描页边界分页符（`<LayoutBreak><subtype>page</subtype></LayoutBreak>` / `<print new-page="yes"/>`）一次渲染整谱；原始逐页 OMR XML 仅在显式 `--raw-pages` 时用于调试。
   - **交付件默认不分页对齐**：上面那些分页符只注入到对照图/HTML 自己的渲染副本。把扫描页分页写进交付 `.mscz` 的 `--page-breaks-from-scan` 是显式 opt-in，**只在用户明确要求交付件与印刷版逐页对齐时才开**；不要把它改成默认，也不要在普通交付里"顺手"打开——硬 `LayoutBreak` 会留在用户后续重排版里。
   - OMR 调用由内建 `scorepipe/copisteria.py` 默认通过 `scorepipe/omr_hooks/runner.py` 在进程内挂载非侵入式运行时 Hook 后执行上游 `copisteria.pipeline.main`（不改动上游 `copisteria` 源码，可用 `--no-omr-hooks` 或 `SCOREPIPE_NO_OMR_HOOKS=1` 直跑原生 `python -m copisteria.pipeline`），**不要重新引入外部 `copisteria-to-musicxml` 包装脚本或 `music21` 依赖**。
   - **八度层以印刷括号为权威**：抽页时 `scorepipe/copisteria.py` 顺带跑一次 `vector_spans.probe_pdf`，把该页印刷括号写成 `<page>.octava.json`（只有 `page` / `dpi` / `anchors`，不含本机路径；扫描件或无 poppler 时**不写**），`omr_hooks.octaves` 在 `write()` 之前读它：图像层有、印刷层没有的八度线改判为 `textline`（**不画括号、不移调**），对得上的则把末端延伸到印刷虚线终点（图像层会在 bar line 处截断）。**不要**改成“停用图像层八度、全靠 `ottava` patch 补”——那会丢掉本来正确的检测，而 patch 的 `replace` 会在已位移过的音上再位移一次；也**不要**手改 `reading.json` 或逐页 MusicXML 来代替这条通道：侧车是矢量层结论进入 OMR 的唯一入口，侧车缺失时 hook 必须保持上游行为（有单测）。
   - **页面版式（系统/小节格）只有一份实现**：`scorepipe/page_layout.py` 直接复用 `proof_sheet` 的 `detect_rows` / `ink_mask` / `staff_bands` / `reconcile_scan_rows`，`page_probe.py measures|place` 与 `agent_facts.py draft` 都靠它把坐标换成 `measure`。**改切格逻辑等于同时改事实锚点与对照图**：动 `proof_sheet/alignment|geometry` 后必须跑 `tests/test_page_layout.py` + `tests/test_marks_draft.py`，并用真实页核对 `measures` 的格数是否仍与页 MusicXML 一致。`page_measure_ranges` 也只有 `review_excerpt` 一份（`page_layout` 只是加了 `path` 的薄包装），不要各写一份分页排序。
4. **多 `<part>` 合并**（已实现，仍属实验性）：
   - `loader.merge_pages` 要求每页的 part id 序列与首页一致，不一致必须报错；**绝不能静默丢弃第 2 个 part**，也不能用空小节补造。
   - 多 part 修复/截断、架子鼓 GM 映射与 `facts.parts` 注入都属实验性能力，改动时同步跑 `tests/test_multipart.py`。
5. **印刷信息不得被显示层删改**：
   - 初始拍号交给 MuseScore 自己隐藏：`<time print-object="no">` 会被导成 `<TimeSig><visible>0</visible>`（实测 4.6.5）。**不要**为了"看起来没有拍号"删除 `<TimeSig>`——已移除的 `DropFirstTimeSignature` 就是这么毁掉原谱印刷的 4/4 的。
   - 速度记号文本统一走 `scorepipe.passes.tempo_text`：`q/e/h/w`（可带附点）在写入前展开成音乐字体码位（SMuFL `U+E1D5/E1D7/E1D9/E1DB`，即四分/八分/二分/全音符）。`<words>` 会被 MuseScore 原样印刷，字母 `q` 会真的印在交付件上。**不要用 Unicode 音乐符号 `♩`（U+2669）**：实测 MuseScore 4.6.5 把 `<words>` 里的 `♩` 印成字母 `J`（一份交付的 4 处速度记号都成了 `J = 152`），而同一位置的 `U+E1D5` 印成正常的四分音符；facts 里直接写 `♩ = 72` 也会在写入时被改写成 `U+E1D5`。MuseScore 自己导出 MusicXML 时又会写回 U+2669，所以“导出再读”验证不了这一点，只能看渲染图。
   - 意大利语速度词表（`TEMPO_WORDS`，含 MuseScore 面板约定 BPM）放在 `scorepipe/core/tempo_words.py`：注入 pass 和只读 verifier 共用，verifier 不得 import pass。速度词 mark 必须带 `tempo_word`，仅 `<words>` 在 MuseScore 里是 StaffText（只写 `<words>` 的 Vivace 会被当成 StaffText）；显示层 `UpgradeTempoTexts` 对 `tempo_word` 只印词、**不**附加节拍器字形。
   - `cresc. ----` 文字线（实测 4.6）：MusicXML 用 `<words>` + `<dashes type="start">`/`<dashes type="stop">`，MuseScore 会合成一条 `TextLine`；`<extend>` 导入时被**丢弃**，不要用。MuseScore 导出的 `.mscx` 不写 `<lineStyle>`，交付件重开会变成实线，所以显示层有 `apply_dashes_style` 补写 `<lineStyle>dashed</lineStyle>`。词表在 `scorepipe/core/line_words.py`；"只有 cresc. 没有线"是合法排版（lieder ground truth 就有），所以 `line-word-without-span` 系列是 **advisory**（进 report `analysis`，不进 verifier 列表），不要把它们加进 `VERIFIERS`/`MSCX_VERIFIERS`。
   - 八度线 patch 只支持 8va/8vb/15ma/15mb：MuseScore 4.6.5 的 MusicXML 导入器**只接受 `size` 8/15**，其它值（含 22）记 "unknown octave-shift size" 后整个 spanner 被丢弃（master/4.7 才加 22）。`22ma/22mb` 在 patch 校验里被明确拒绝；verifier `octave-shift-size-unsupported` 兜住其它来源（OMR、手改）的 size≠8/15。注意 MusicXML 的 octave-shift **start 是 `type="up"/"down"`**，不是 `"start"`，判断起点用 `type != "stop"`；且**`stop` 也必须带上 `size="8"`/`"15"`**（实测 MuseScore 4.6.5 中 `stop` 缺 `size` 会导致导入时保留 `<Ottava>` 但不把 `<Note><pitch>` 折回记谱八度，造成谱面高 1 八度、回放高 2 八度）。MuseScore 渲染 mscx `<subtype>22ma</subtype>` 没问题（字形 `U+E517`），所以将来若要支持 22，得走显示层直接写 Ottava，而不是靠 MusicXML 导入。**`number` 还受一张固定表限制**：导入器只跟踪 16 个并发槽位，`number` ≥ 17 的 span 会被**静默忽略**——`<Ottava>` 照样建立、括号照样打印、日志一声不响，但 `<Note><pitch>` 不折回，谱面高 1 八度、回放再叠一次。所以 `passes/xml_ottava.NumberOctaveShifts` 不再续编号，而是把每条 span 重新塞进 1..16 的空槽（stop 处释放，同一瞬间的 start 先占槽），`core/invariants.OCTAVE_SHIFT_NUMBER_LIMIT` 是唯一的常量来源，verifier `octave-shift-number-out-of-range` 兜住其它来源。**不要**把编号改回“全局自增”（patch 与 OMR 编号接起来就会越过 16）。
   - 矢量 PDF 取证（`scorepipe/vector_spans.py`，`page_probe.py vector-spans`）：只用 poppler（`pdftotext -bbox` + `pdftocairo -svg`），**不引入 PyMuPDF**（AGPL）。只产 proposed 证据，永不注入。实测坑：MS4 导出的 `pdftotext` y 是字体框（偏 30–40pt），只能信 x 和同列次序，**但 SVG `<use>` 的字形基线 y 是准的**（按锚点 x 匹配），用它加"模态宽度横线、5 条等距一组"的谱线识别即可判断线在谱表上/下方；8va 与 8vb 都是字形 `U+E510`（"8"），15ma/15mb 都是 `U+E514`，22ma/22mb 都是 `U+E517`；虚线起点距锚点右缘稳定 2.3–2.6pt，放宽到 15pt 会让左边距同列的系统互相串线。**实线（踏板）不能只看 x**：MuseScore 把五线谱切成碎片，真实页面 93% 的词右侧都有实线起点、10–20% 右侧有 ≥20pt 谱线段；踏板线必须三条件合取——从 `Ped.` 右缘 0–6pt 开始、`<use>` 基线与线 y 相差 ≤8pt、线不在谱线上（实测误报 0/6821）。形状：水平段打头，带钩 ≥10pt / 无钩 ≥20pt（排除 ~16pt 的加线碎片），可选斜起始钩 + 至多两个端钩（MuseScore 的 90°/45° 两种）。MuseScore 3 导出的踏板线格式尚未见过样本，漏报只会报 UNRESOLVED。

---

## 实测踩坑备忘

- **`.mscx` 拍号跨谱表继承**：MuseScore 3 与手改文件通常只在顶谱表写 `<TimeSig>`（4.6.5 实测变拍时每个谱表都写，但两种形态都必须容忍）。所有遍历 `.mscx` 小节并需要拍号的逻辑，**一律复用** `scorepipe.core.mscx_invariants.iter_measures_with_meter(doc)`，禁止手写 `meters.get(id(staff), ...)`。它的规则：小节自己写了 `<TimeSig>` 就用它；从没写过的谱表跟随共享时间线；写过但共享时间线此后变过拍号的谱表以共享值为准（否则次谱表会永远停在旧拍号）。`musescore_ticks.element_written(element, measure)` 的 `measure` 是生效拍号（`Fraction(3, 4)`），`durationType=measure` 缺它时返回 `None`（未知），**不会**猜成一拍。
- **`.mscx` 谱表节点**：真实文件里 `<Part><Staff>` 是乐器元数据节点（MuseScore 3 方言还带 `id="1"`），没有 `<Measure>`；取谱表一律用 `doc.staves()`，不要 `doc.root.iter("Staff")`。全小节休止的标准写法 `<Rest><durationType>measure</durationType><duration>3/4</duration>` 必须原样保留，不要重写成附点时值。
- **MusicXML 有效拍号**：单点查询某小节生效拍号时用 `doc.effective_time_signature(measure)`，不要用 `doc.time_signature(measure) or (4.0, 4.0)`。
- **MuseScore 多页导出排序**：超过 9 页时 MuseScore 输出 `-1.svg` .. `-10.svg`（不补零），必须用 `proof_sheet._page_sort_key` 数值排序，不能直接字典序 `sorted()`。
- **八度线在导入时才折音高，而且会静默失败**：`<octave-shift>` 的 `<Note><pitch>` 折回发生在 MuseScore 的 MusicXML 导入器里，MusicXML 本身看不出对错（配对、`size`、`verify_patches` 全绿）。已实测两种静默失效：`stop` 缺 `size`，以及 `number` ≥ 17（导入器只有 16 个槽位）。**排查方法**：直接对比 `score.musicxml` 与 `score.mscz`（`.mscx` 的 `<Note><pitch>` 是不折的记谱音高）：m 小节内 span 覆盖的每个音，mscx pitch 必须等于 musicxml pitch − 12×size。**不要**用渲染图或 `verify_patches` 判断这一层。`core/ottava_fold.fold_violations` 已把这条比较做成硬门（`mscz_export` 在 `archive.save` 前调用，失败即 `octave-shift-fold-mismatch` 阻断），新加任何写 octave-shift 的路径都要经过它；`passes/xml_ottava` 负责把 `number` 回收进 1..16。
- **谱号：小节线拷贝会连带把小节内换号点之前的音抬一个谱号**：copisteria 把每小节"当前谱号"记在小节头 token 上（`write._bar_state` → `_events(clef=...)`），当换号印在小节中间时这个记录就是**换号后**的谱号，于是小节线到换号点之间的音全部按新谱号定音高——G2 与 F4 相差 12 个全音级（19–21 半音，谱面上像"高了一个八度多"）。`passes/xml_clefs.drop_redundant_clefs` 只会删掉重复的 `<clef>` 元素，**不会**回移音高，结果就是"谱号看着对、音在高处"。修复必须在 writer 算音高**之前**：`omr_hooks/clefs.py::fix_barline_clef_copies` 把小节头记录改回真正生效的谱号（判据：记录里的谱号与"印在本小节第一个音符/休止之后"的谱号相同，且与上一小节末尾生效的谱号不同）。**不要把回移塞进机械 pass**：机械 pass 改音高会撞上 `test_pass_sanity` 的"不得改变发声音高"全局契约（`sanity/contract.py` 对所有 pass 无条件检查），那条红线是故意的。实测该 hook 让 9 个小节（m8、m82–m88、m92）回正，`extreme-ledger-lines` 在 m8/m92 的告警随之消失。
- **循环变量作用域**：在 `scorepipe/passes/page_restore/` 等多段循环同函数里注意避免沿用上一段循环变量（如 `pitch` vs `start_pitch`）；处理 `direction` cursor 时务必覆盖 `note`、`backup`、`forward` 三类标签。
- **环境配置一致性**：`preflight.py`、`convert.py`、`review.py`、`review_sheet.py` 均支持 `--env` 及自动读取 `env.local.json`，优先级为 `CLI 参数 > 环境变量 > env.local.json > 自动探测`；显式 `--env` 指向不存在的文件要报错退出，自动探测缺失则视为无配置。
- **页图 dpi**：`pdf-points` bbox 换算像素用的 dpi 是**目标页图**的渲染 dpi（copisteria 页图固定 300，超大页被 `page_render_dpi` 压低）。`--dpi` 现在一律默认 `None`＝从页图 PNG 的 pHYs 块推断（`bbox_probe.image_dpi`），读不到回退 150；`agent_facts.py prepare` 的 `--dpi` 表示**渲染**分辨率（缺省 150），带 `--images` 时改按图片实测写进 `manifest.json`。历史上用 `grey.save()` 写出的旧页图没有 pHYs，对它们要显式传 `--dpi 300`。
- **Schema 同步**：修改 `scorepipe/agent_facts.py` 或 `scorepipe/notation_patches/` 包的字段/枚举时，同步更新 `schemas/facts.schema.json` / `schemas/notation-patches.schema.json`，并运行 `tests/test_schema.py` 验证同步。
- **Windows / 非 ASCII 路径**：向 OpenCV / `pdfimages` / `copisteria` 传递的提取图片名保持纯 ASCII（`copisteria.safe_page_stem`）。
- **控制台编码**：每个 operator 脚本入口都调用 `scorepipe.console.harden_stdout()`（`tests/test_console.py` 强制检查）；GBK 控制台下 `print` 到不可编码字符会抛 `UnicodeEncodeError`（`preflight.py` 曾因此在打印表格前崩掉）。只替换不可编码字符，不要改控制台编码，否则中文路径会变乱码。
- **长度类 verifier code**：`measure-length` / `mscx-measure-length` / `tuplet-length` / `mscx-tuplet-length` 都表示"这一小节写出来的时值不对"（同一处超拍病灶的两个层级）。需要分组时**一律用** `scorepipe.core.invariants.LENGTH_CODES`——放过门（`review/helpers._only_overfull_violations`）、`timing-report`、对照图 `≠` 三处共用，禁止再手写 code 列表。
- **review 报告的退出码口径**：`pipeline_exit` 是"产出根产物的那次运行"（forced 副本升为交付时即 forced 的退出码）；未截断 reviewed 运行的退出码在 `reviewed_pipeline_exit`，其 verifier code 在 `reviewed_verifier_codes`。两者不能互相覆盖。
- **tie 必须写两处，且 `<notations>` 要排在 `<lyric>` 之前**：`<tie type>` 是发声（这个音延续到下一个同音高音），`<notations><tied type>` 是刻画（画线），缺一个就是"不响"或"不显示"。三个 pass 曾各自 `SubElement(note, "notations")`，把它追加到了 `<lyric>` 之后——仓库自带 MusicXML XSD 直接拒：`Element 'notations': This element is not expected. Expected is one of ( lyric, play, listen )`。而 `pages_restore` 的 fixture 没有歌词，所以测试一直抓不到（lieder 真谱几乎每个音都有歌词）。写 tie 一律走 `scorepipe/core/notation_edits.py`（`add_tie`/`remove_tie`：负责元素顺序、双写、无音高音符跳过、remove 后清掉空 `<notations>`）；只读检查 `tie-tied-mismatch` 是 **advisory**（进 `analysis`/`advisories`，不进 `VERIFIERS`），因为缺刻画是显示疑点不是音符错误。
- **渐速跨度的收尾必须落在速度记号之前**：MuseScore 的 `GradualTempoChange` 按"起点生效速度 → 终点生效速度"做斜坡，跨度越过一个 `Tempo` 就把后面的小节拉回**旧**速度（实测整段播放错误，谱面与 verifier 全绿）。`upgrade_gradual_texts` 只按 `length_measures`/`length_fractions` 造跨度，不判断是否越界；越界由只读 advisory `mscx-gradual-crosses-tempo` 点名（进 `analysis`/`advisories`，不进 `MSCX_VERIFIERS`，因为这不是音符错误）。
- **页面运行里 slur 的归属**：`restore_page_slurs` 按页面重建**整份** slur 集合，所以任何"发明" slur 的 pass 在 page run（`ctx.pages` 非空）里必须跳过——`sanitize_slurs` 与 `reconcile_tie_slurs` 的 tie↔slur 两处转换都已有守卫。否则第 N 轮发明的 slur 在第 N+1 轮被清掉，而它替换掉的 tie 早已删除，最终两个 articulation 都没了，报告却仍是 `stable=True`。可疑 tie 留在谱面上（review 可见），由 accepted 的 `tie`/`slur` patch 定夺。
- **CJK 字体选择**：逐 run 绘制的实现集中在 `scorepipe/core/text_face.py`（`proof_sheet/compose.py` 与 `confidence/paint.py` 的 `_font` 都委托它；`compose._font` 等旧名保留为别名/薄包装，测试靠 patch 它们拦截）。`font(size, text)` 先按文字脚本排序候选（Han → msyh/simsun、谚文 → malgun、假名 → YuGothic），再用 `.notdef` 位图比对拒绝"能加载但不含该字形"的字体；Malgun 会把简体中文画成方框（实测"简体中文"四个方框）。本机没有任何单一字体同时覆盖简体汉字与谚文，所以含 CJK 的文本**一律走 `text_runs` + `draw_left/draw_right/draw_caption`**（按脚本切 run、各选字体、共享基线），不要整串选一个字体再 `draw.text`。

---

## 测试与提交约定

- **全量测试**（Windows 推荐显式禁 cacheprovider）：
  ```bash
  python -m pytest tests -q -p no:cacheprovider
  ```
- **临时文件隔离**：所有测试必须使用 `tempfile.TemporaryDirectory()`（或 `mkdtemp` + 清理），**禁止**往仓库内固定目录 `tests/.runs/` 写测试输出。
- **视觉改动必看渲染图**：涉及 `.mscx` 显示、credits/tempo 排版或 `proof_sheet/` 的改动，除跑单测外，应用真实 `.mscz` 渲染并检查输出图。
- **演示图（`docs/images/`）**：必须同时呈现原谱与实际渲染（不能用符号置信度热图代替）；图注用英文，输出 PNG 并控制体积；**不要**写入本机路径或运行日期。演示图由根 README 直接引用即可，**不要**再为图片目录单独维护一份说明文件。
- **禁止提交的文件**：`env.local.json`、`out/`、`tests/.runs/`、`TODO.md`、`.agents/`、`.agentdock/` 及任何本机绝对路径配置。
- **提交风格**：遵循仓库现有前缀（`fix:` / `feat:` / `test:` / `docs:` / `refactor:`），按主题拆分原子 commit。
