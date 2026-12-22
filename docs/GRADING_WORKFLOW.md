# 爱问云拍照型讲义作业 AI 自动批改全流程指南

> 适用场景：爱问云桌面端（`ai-yxt.exe`）提交的纸质讲义拍照作业（含课前预习/课后巩固、拍倒拍歪、暗光阴影、红笔作答、纸面已有红笔订正痕迹、漏页、交错作业、同页混排课堂题等真实情况）。
> 核心目标：**低 Token 消耗、免占电脑桌面、单份纯接口回填 1～3 秒、异常作业保存草稿留师验证、可复核可回滚**。

---

## 一、整体流程图

```mermaid
flowchart TD
    A["前置：桌面端 ai-yxt.exe 保持登录<br/>老师提供本次作业框与标准答案白名单"] --> B["第1步：grading/fetch_and_prep.py<br/>0 Token 拉原图/布置说明/原info.plist/快捷评语<br/>安全切桌边+纠偏+暗图增强+每2页一组10x10网格拼图"]
    B --> C["第2步：AI / Codex 读图批改<br/>按固定教学口径判分，拍倒自动转正<br/>配合 grading/math_verify.py (SymPy) 验算"]
    C --> D["产出 grading_plan.json<br/>正常项放行；提交错误/漏交/拿不准标 skip=true 留师验证"]
    D --> E["第3步：grading/build_annotation.py<br/>0 Token 为全员生成独立批注草稿<br/>逆变换500坐标印章+旋转/红笔烘焙+官方算分+大题号错题评语"]
    E --> F["第4步：grading/build_review_board.py<br/>0 Token 生成单文件 review_board.html<br/>支持改单题判定同步印章、改分、改评语、取消跳过"]
    F --> G{"是否微调或放行留师验证项？"}
    G -- "是：导出 confirmed_plan.json" --> E
    G -- "否：确认无误" --> H["第5步：grading/api_submit.py<br/>dry-run 本地校验 / stage-only 隔离 temp/ 上传验证"]
    H --> I["第6步：grading/api_submit.py --mode commit --confirm-commit<br/>纯接口提交绿灯项，自动跳过 skip=true 留师验证项<br/>锁检查/释放 + 落库回读审计"]
    I --> J["完成（单份约 1.5~2 秒）<br/>日志写入 submit_audit.jsonl"]
```

---

## 二、已固化的教学批改口径速查表

| 维度 | 固化执行规则 |
| --- | --- |
| 作业框与答案前置 | 专题分为「课前预习」或「课后巩固」，以**单个作业框（`zuoyeId`）**为单位批完（同名多班先确认班级）；**等老师给出标准答案后再开始批改** |
| 题目白名单 | 预习作业只改题目前有「（预习）」的题；**严格只改答案里列出的题，答案未提及的课堂题/拓展题等一律不改、不盖章** |
| 印章颗粒度 | **每个小问 `(1)(2)` 各盖 1 个章；多空填空题整题盖 1 个章** |
| 多空填空判分 | 全对 → `correct`；**错 1 空起判 `half`**；**错达一半及以上（如 6 空错 3 空及以上、4 空错 2 空及以上）判 `wrong`** |
| 解答题轻微笔误 | 主干思路与结论正确、仅个别字母或格式轻微笔误 → 判 `correct`，在**评语中提醒纠正**；关键逻辑/依据错误或核心步缺失才判 `half` / `wrong` |
| 空白未作答 | 必做小问未写，**不管写没写题号一律打叉（`wrong`）** |
| 书写极乱 | 涂改混乱找不到答案 → **一律判错（`wrong`）**并在评语说明 |
| 纸面已有红笔痕迹 | 优先按**铅笔原答**判分；若拿不定主意，完成批注草稿并标 `skip: true` + `hold_reason` 留给老师验证 |
| 拍倒 / 拍横 | 允许 AI 用 `page_transforms`（`rotate_deg`）自动转正后批改 |
| 提交错误 / 漏交 | 提交错误写明“提交错误（说明交成了什么）”；漏交写清楚漏交了哪页/哪几题；**统一保存批注草稿并标 `skip: true` 留给老师验证，不正式提交** |
| 需要订正 & 评优 | **默认一律不勾选「需要订正」**（`needs_revision: false` → `revise: true`、`status=99`）；**评优默认 `"-"`** |
| 快捷评语与风格 | `本次作业的错题题号为：` **必须包含半对（`half`）题号且自动归并大题号**（如 `4(1)`→`4`）；**全对固定只写 `本次作业的错题题号为：无`**；有错时用**老师口吻（少敬语、不用「请」字）、只纠错不泄底、空白未作答题目不在评语里单独强调**，且**每道题单独占一行（`第X题：...`）** |

---

## 三、核心目录结构

```text
d:\小程序\爱问云\
├── grading/                                # [核心主线] 纯接口批改工具链与本地工作台
│   ├── workbench.py                        # [本地工作台] 按班级/类型分类、单/批量(含重提)提交、内置多引擎 AI 批改与缓存清理
│   ├── ai_engine.py                        # [多引擎AI] 支持 Codex CLI / Gemini CLI / Gemini API / OpenAI 兼容 API
│   ├── web/                                # [工作台前端] index.html / style.css / app.js（零依赖离线三栏阅卷台）
│   ├── launcher.py & build_exe.py          # [桌面入口] 无黑框极速启动器，运行 python grading/build_exe.py 生成桌面 改作业.exe
│   ├── fetch_and_prep.py                   # [0 Token] 查作业、拉高清原图/布置说明/原plist/快捷评语、预处理与质检
│   ├── math_verify.py                      # [0 Token] 本地 SymPy 数学等价验算（分数/根式/多项式/方程）
│   ├── build_annotation.py                 # [0 Token] 逆变换算坐标、生成 info.plist(.gz)、红笔/旋转图、大题号错题评语与预演图
│   ├── build_review_board.py               # [0 Token] 生成红/黄/绿三级离线单文件 HTML 快审看板
│   ├── api_submit.py                       # [0 Token] 纯接口 OSS 上传与 pigai/zaipigai 正式提交（三重安全模式）
│   ├── desktop_apply.py                    # [兜底] DPI 感知桌面端安全回填工具（接口受限时启用）
│   └── requirements.txt                    # 批改模块独立依赖清单
├── .agents/skills/aiwenyun-homework-grader/
│   ├── SKILL.md                            # Codex 精简技能入口（低 Token）
│   └── references/                         # 按需查阅，平时 0 Token
│       ├── protocol_spec.md                # 客户端实测协议速查表（指令码/坐标系/ACL/提交字段）
│       ├── answer_key_template.json        # 本次作业题号白名单与标准答案模板
│       ├── grading_plan_schema.json        # Codex 输出批改计划 JSON 规范
│       └── github_extensions.md            # 进阶 GitHub 开源增强组件清单
└── docs/
    ├── GRADING_WORKFLOW.md                 # 本全流程操作手册
    └── LEGACY_TOOLS.md                     # 附属「爱问云集成工具」归档说明
```

所有运行时作业图片、独立草稿与复核页面统一落在 `.grading_work/<zuoyeId>/`（已加入 `.gitignore`，不会误提交学生隐私数据）。

---

## 四、标准 6 步执行流程

以下命令默认在项目根目录执行：

### 第 1 步：零 Token 拉取待批改原图、布置说明与快捷评语

```powershell
# 1) 列出近期仍有待批改学生的作业框（同名多班先确认目标 zuoyeId）
python grading/fetch_and_prep.py list --days 14

# 2) （可选）单独查看教师已配置的快捷评语
python grading/fetch_and_prep.py quick-comments

# 3) 拉取指定作业框全部待批改学生（status == 11）原图并执行预处理与质检
python grading/fetch_and_prep.py pull --zuoye-id <ZUOYE_ID> --grid --stitch

# 可选参数：
#   --stitch-max-pages 2          # 单张拼图最多页数（默认 2，防长图变糊）
#   --include-revision            # 同时拉取已订正待再批（status=13）
#   --template-dir <讲义目录>      # 模板对齐识别 90° 旋转与残缺页覆盖率
```

**本步自动完成（0 Token）**：
- 并发下载高清原图至 `.grading_work/<ZUOYE_ID>/raw/<学生>/`，同时拉取老师布置说明 `genFrom=109`（写入 `manifest.assignment_notes`）、最新提交的 `orig_info.plist.json`、`submission_file_id` 与 `quick_comments`；
- 安全向内修剪深色/有色桌边、微倾斜自动纠偏（完整记录各阶段变换尺寸供精准逆变换）、暗图/低对比度自动去阴影增强；
- 质量门控自动标出 `possible_missing_pages`、`blurry`、`low_contrast`、`landscape_check`；
- 按每 2 页一组导出带 `10×10` 百分比刻度网格的审阅拼图 `stitched*.jpg`。

---

### 第 2 步：AI / Codex 读图批改并输出 `grading_plan.json`

按 `manifest.json` 顺序逐生读取 `stitched*.jpg`（必要时对字迹极小处局部放大核查）：

1. **先盲读再对答案**：严格按「二、已固化的教学批改口径」判分，忽略答案白名单以外的课堂题；
2. **数学等价硬校验（0 Token）**：
   ```powershell
   python grading/math_verify.py --student "(180-66)+66/2" --expected "147"
   # 批量校验：python grading/math_verify.py --batch pairs.json
   ```
3. **写出 `.grading_work/<ZUOYE_ID>/grading_plan.json`**（结构见 `references/grading_plan_schema.json`）：
   - 正常清晰作业：`traffic_light: "green"`、`skip: false`、`grade: "-"`、`needs_revision: false`；
   - 拍倒/拍横作业：配置 `page_transforms: [{"page": 1, "rotate_deg": 90/180/270}]` 自动转正；
   - 提交错误、漏交、或纸面红笔痕迹拿不定主意：先做好批注草稿，标 `traffic_light: "red"` 或 `"yellow"`、设 **`skip: true`** 并填写 **`hold_reason`**（留给老师验证，不自动提交）；
   - `comment`：全对留空（下一步自动生成 `本次作业的错题题号为：无`）；有错/半对时直接写简明指错评语（不必手写前缀）。

---

### 第 3 步：零 Token 生成结构化批注独立草稿

```powershell
python grading/build_annotation.py `
  --manifest .grading_work/<ZUOYE_ID>/manifest.json `
  --plan .grading_work/<ZUOYE_ID>/grading_plan.json
```

**本步自动完成（0 Token）**：
- **官方公式自动算分**：`floor((对 + 0.5 × 半对) / 总数 × 100 + 0.5)`；
- **快捷评语自动拼接**：读取 `manifest.quick_comments[0]`，自动把 `wrong` 和 `half` 归并到大题号去重拼接（全对拼「无」），如需保留小问号可加 `--keep-sub-qid`；
- **严格逆变换坐标换算**：按 `deskew` 逆旋转 → `template_match` 逆旋转 → `crop_box` 偏移完整还原回原图像素，再换算为官方 `500` 逻辑宽度坐标系；
- **红笔与旋转烘焙**：有 `pen_strokes` 或 `page_transforms` 的页面烘焙写入 `rcmds/<原文件名>` 并追加 `[0, 207, ...]`；
- **全员独立草稿落盘**：默认**同时为 `skip=true`（留师验证）学生生成完整批注草稿与预演图 `preview_p*.jpg`**，方便老师在看板直接验证。

---

### 第 4 步：生成红/黄/绿三级快审看板

```powershell
python grading/build_review_board.py `
  --manifest .grading_work/<ZUOYE_ID>/manifest.json `
  --plan .grading_work/<ZUOYE_ID>/grading_plan.json
```

用浏览器打开 `review_board.html`：
- 页面按 **🔴 红灯（留师验证） / 🟡 黄灯（建议快审或留师验证） / 🟢 绿灯（可放行提交）** 分组，直接展示官方 500 坐标渲染的 `preview_p*.jpg`；
- 可直接修改单题判定（自动同步对应印章与推荐分）、手改总分、改评语、切换评优，或勾选/取消「仅保存批注草稿，暂不提交」；
- 有任何调整时，点击右上角 **导出确认后的 `confirmed_plan.json`**，重跑第 3 步刷新草稿即可。

---

### 第 5 步：本地校验与隔离 `temp/` 上传预演（零学生数据影响）

```powershell
# 1) 默认模式：纯本地校验 gzip 与完整提交载荷（0 网络写请求），并列出留师验证跳过名单
python grading/api_submit.py `
  --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json `
  --mode dry-run

# 2) 可选：仅上传到阿里云 OSS 隔离 temp/ 路径并回读验证，绝不调用 pigai 正式提交
python grading/api_submit.py `
  --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json `
  --student <某位学生姓名> `
  --mode stage-only
```

---

### 第 6 步：经确认后纯接口正式提交（单份 1.5～2 秒）

```powershell
# 强烈建议每次新作业先单人验收 1 份：
python grading/api_submit.py `
  --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json `
  --student <某位学生姓名> `
  --mode commit --confirm-commit

# 抽查桌面端展示无误后，批量提交全班其余可放行学生（skip=true 留师验证项自动跳过并在 skipped_for_review 汇总）：
python grading/api_submit.py `
  --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json `
  --mode commit --confirm-commit
```

**提交安全机制**：
- 必须显式同时传入 `--mode commit --confirm-commit`，否则安全拦截退出；
- 自动跳过 `skip=true` 的留师验证草稿，并在输出 JSON 的 `skipped_for_review` 中列出名单与本地草稿路径；
- 自动检查目标学生当前状态：已批改（`status=12/14/99`）默认跳过防误覆（除非显式加 `--allow-regrade`）；订正再批（`status=13`）自动切换 `zaipigai` 接口与 `*_dz` 字段；
- 先查 `pigai/lockInfo` 防抢占他人批改锁，获取 `pigai/start` 后上传并提交，无论成败均在 `finally` 释放 `pigai/stop`；
- 提交后立即回读 `zuoyesDetail` 验证落库状态与分数，并追加记录到 `.grading_work/<ZUOYE_ID>/submit_audit.jsonl`。

> **兜底路径**：若未来接口变动导致纯接口受限，可使用 `grading/desktop_apply.py status / snap / apply` 退回 DPI 感知桌面端半自动回填（默认填入不点「完成批改」）。

---

## 五、直接交给 Codex 的启动提示词模板

```text
请使用 aiwenyun-homework-grader 技能批改爱问云作业框【<班级 + 作业标题或 zuoyeId>】。
本次标准答案与批改范围（只改下面列出的题，答案未提及的题忽略不改）：
1. <题号与标准答案>
2. ...
要求：
1. 先跑 python grading/fetch_and_prep.py pull --zuoye-id <id> --grid --stitch 拉图并汇报异常；
2. 按已固化口径逐生判分（多空错1空half/错一半及以上wrong、轻微笔误只评语提醒、空白/极乱打叉、已有红笔按铅笔原答或留师验证、拍倒自动转正、不勾选需要订正、错题号含半对且归并大题号、全对只写无）；
3. 跑 build_annotation.py 和 build_review_board.py 生成全员独立草稿与 review_board.html；
4. 先停在 dry-run，等我看完 review_board.html 确认后再执行 --mode commit --confirm-commit。
```

---

## 六、已实测验证的协议与避坑速查

| 项目 | 实测结论 / 避坑要点 |
| --- | --- |
| 印章类型码（`206`） | `0`=对（✓）、`1`=错（✗）、`2`=半对（✓/） |
| 印章坐标系 | 逻辑宽度恒为 `500.0`，偏移 `-10.0`：`x = x_px/W*500 - 10`，`y = y_px/W*500 - 10`（纵坐标分母仍是 `W`） |
| 官方算分公式 | `floor((对 + 0.5×半对) / 总数 × 100 + 0.5)`（与 JS `Math.round` 一致） |
| 半对提交字段名 | 载荷中必须传 **`halfNum`**（以及 `cmdStatistics.halfNum`），不能写 `halfCorrectNum` |
| `revise` 反义布尔 | **`true` = 不需要订正（`status=99` 已完成，本流程默认），`false` = 需要订正（`status=12` 待订正）** |
| OSS 上传顺序与 ACL | 先传 `rcmds/*.jpg`（`x-oss-object-acl: public-read`），最后传 gzip 压缩后的 `info.plist`（`Content-Type: application/json` + `Content-Encoding: gzip`，私有 ACL）；无需重传 `cmds/*` |
| 批改锁检查顺序 | 必须先查 `pigai/lockInfo` 确认未被他人锁定，再调 `pigai/start`（`start` 会返回当前持锁人即自己），提交完务必 `pigai/stop` |
| 评语丢失与留师验证 | 桌面端退出保存仅存画布印章与红笔、不保存分数与评语；本流程将全员完整草稿统一保存在 `.grading_work/<zuoyeId>/drafts/`，异常/存疑项标 `skip: true` 拦截正式提交留给老师验证 |
