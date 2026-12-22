---
name: aiwenyun-homework-grader
description: 辅助 Codex 低 Token、免占桌面批改爱问云（ai-yxt.exe）拍照型讲义作业。调用项目主线 grading/ 工具链零 Token 完成高清原图与快捷评语拉取、裁桌边/纠偏/去阴影增强、漏页模糊质检、SymPy 数学验算、结构化批注文件（info.plist 印章与红笔划线/旋转图）生成、官方公式自动算分、HTML 三级复核看板，以及纯接口 OSS 上传与提交（并保留桌面端回填兜底）。当用户要求批改爱问云作业、预处理讲义照片、生成批注草稿或提交爱问云批改时使用。
---

# 爱问云拍照作业纯接口省 Token 批改工作流

> 脚本位于项目一级目录 `grading/`；完整手册见 `docs/GRADING_WORKFLOW.md`。

## 一、核心原则（省 Token + 免占桌面 + 防翻车）

1. **主路线走纯接口（脱离鼠标与桌面占用）**：先用 `grading/*.py` 拉原图、预处理拼图并生成独立批注草稿（`info.plist` + `rcmds/*.jpg`），经快审看板确认后纯接口上传提交（单份 1.5～2 秒）；仅接口受限时才用 `grading/desktop_apply.py` 兜底。
2. **先等答案再批 + 单作业框粒度**：每个专题分「课前预习」或「课后巩固」，以**单个作业框（`zuoyeId`）**为单位批完（同名多班先确认目标班级）。必须先由老师提供本次标准答案与题目范围，再开始读图批改。
3. **每生精读 1～2 张清晰拼图**：用 `python grading/fetch_and_prep.py pull --zuoye-id <ID> --grid --stitch` 修桌边、纠偏、暗图增强，并按每张最多 2 页竖拼（`--stitch-max-pages 2`），兼顾省 Token 与小角标清晰度。
4. **先盲读转写、再对答案判分**：代数/分数/根式/方程等价用 `grading/math_verify.py`（SymPy，0 Token）硬校验；注意学生可能用红笔答题或倒序拍照。
5. **独立草稿 + 三重安全提交**：所有学生（含 `skip=true` 留师验证项）均生成独立草稿落盘在 `.grading_work/<zuoyeId>/drafts/`。`grading/api_submit.py` 默认 `--mode dry-run`，仅在用户明确确认后才执行 `--mode commit --confirm-commit`（新作业首次建议先 `--student` 单人验证）。
6. **不碰附属集成工具**：除非用户明确要求，不要修改 `run_gui.py`/`gui.py` 或运行 `build.bat` 打包。

---

## 二、已固化的教学判分与批注口径（严格执行）

1. **题目白名单与印章颗粒度**：
   - 预习作业只改题目前标有「（预习）」的题；**总原则：只改标准答案里列出的题，答案未提及的课堂题/拓展题等一律不改、不盖章**。
   - **每个小问 `(1)(2)` 各盖 1 个章；多空填空题整题盖 1 个章**。
2. **对 / 半对 / 错判定尺度**：
   - **多空填空题**：全对 → `correct`；**错 1 空起判 `half`**；**错达一半及以上（如 6 空错 3 空及以上、4 空错 2 空及以上）判 `wrong`**。
   - **解答/证明题轻微笔误**：思路与结论正确、仅个别字母或格式轻微笔误 → 判 `correct`，在**评语中提醒纠正**；核心逻辑/依据错误或关键步缺失才判 `half` 或 `wrong`。
   - **空白未作答小问**：不管写没写题号，**一律打叉（`wrong`）**。
   - **书写极乱/涂改满篇找不到答案**：**一律判错（`wrong`）**，并在评语说明原因。
3. **特殊照片与异常作业（保存批注草稿、留给老师验证）**：
   - **纸面已有线下红笔批改/订正痕迹**：优先按**铅笔原答**判分；若拿不定主意，先批注完保存草稿，标记 `traffic_light: "yellow"`、`skip: true` 与 `hold_reason`，**不正式提交，留给老师验证**。
   - **拍倒 / 拍横**：允许用 `page_transforms`（`rotate_deg`）自动转正后再批改。
   - **漏页 / 漏交 / 提交错误**（如预习交成巩固、交错专题、无关照片）：提交错误在评语写明“提交错误（说明实际内容）”；漏交写清楚漏交了哪页/哪几题；**统一标 `traffic_light: "red"`、`skip: true` 与 `hold_reason`，保存批注草稿不正式提交，留给老师验证**。
4. **订正、评优与评语规范**：
   - **需要订正**：默认**一律不勾选**（`needs_revision: false`，对应接口 `revise: true`、`status=99`），即便漏交也不勾选，仅在评语写明漏交。
   - **评优等级**：默认保持 `"-"`（未评）。
   - **快捷评语与错题号**：`本次作业的错题题号为：` **必须包含半对（`half`）题号，并自动归并到大题号**（如 `4(1)`、`4(2)` 归为 `4`）；**全对时固定只写 `本次作业的错题题号为：无`**（无轻微笔误不添多余话）；有错/半对时用**真实老师干脆口吻，禁用「请」字及客套敬语，只做精准纠错不泄底（不直接给选项/数值/标准填空词），空白没写的题不在评语里单独强调**，且**每道题单独换行（`第X题：...`）**。

---

## 三、标准 6 步流水线

### 第 1 步：零 Token 拉取待批改原图、布置说明与快捷评语

```powershell
python grading/fetch_and_prep.py list --days 14
python grading/fetch_and_prep.py pull --zuoye-id <ZUOYE_ID> --grid --stitch
# 如有空白讲义 PDF/图片目录，追加 --template-dir <讲义目录> 自动对齐并检出缺页覆盖率
```

产物位于 `.grading_work/<ZUOYE_ID>/`：`manifest.json`（含 `assignment_notes`、`quick_comments`、学生 `submission_file_id`、原始 `orig_info.plist.json` 路径及漏页/暗图/模糊标记）与 `prepped/<学生>/stitched*.jpg`。

### 第 2 步：逐生读图生成 `grading_plan.json`

按 `manifest.json` 顺序读取 `stitched*.jpg`（或单页 `p1.jpg`）：
- 按上述口径输出每题 `verdict`、印章 `(page, x_pct, y_pct, mark)`，拍倒图配 `page_transforms`，必要时配 `pen_strokes`；
- 代数/方程等价差异调用 `python grading/math_verify.py --student "..." --expected "..."`（0 Token）；
- 写入 `.grading_work/<ZUOYE_ID>/grading_plan.json`（格式见 `references/grading_plan_schema.json`）；提交错误、漏交、拿不定主意的作业写明 `hold_reason` 并设 `skip: true`。

### 第 3 步：零 Token 生成独立批注草稿（含留师验证草稿）

```powershell
python grading/build_annotation.py `
  --manifest .grading_work/<ZUOYE_ID>/manifest.json `
  --plan .grading_work/<ZUOYE_ID>/grading_plan.json
```

自动完成官方公式算分、错题大题号（含半对）归并拼接、裁桌边/纠偏/旋转精确逆变换与 500 坐标系换算、烘焙 `rcmds/*.jpg`、gzip 往返校验 `info.plist.gz` 及所见即所得预演图 `preview_p*.jpg`（默认同时为 `skip=true` 生成草稿便于老师快审验证）。

### 第 4 步：生成红/黄/绿三级快审看板（0 Token）

```powershell
python grading/build_review_board.py `
  --manifest .grading_work/<ZUOYE_ID>/manifest.json `
  --plan .grading_work/<ZUOYE_ID>/grading_plan.json
```

打开 `review_board.html` 核对红/黄灯留师验证卡片（支持直接改单题判定同步印章、改分、改评语、勾选/取消跳过），若有微调导出 `confirmed_plan.json` 后重跑第 3 步。

### 第 5 步：本地校验与隔离 `temp/` 上传验证（零学生数据影响）

```powershell
python grading/api_submit.py --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json --mode dry-run
python grading/api_submit.py --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json --student <姓名> --mode stage-only
```

### 第 6 步：经用户确认后执行纯接口正式提交

```powershell
# 首次建议先单人验收：
python grading/api_submit.py --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json `
  --student <姓名> --mode commit --confirm-commit
# 确认无误后再去掉 --student 批量提交（自动跳过 skip=true 留师验证项，自动查锁、写 submit_audit.jsonl 并回读校验）
```

> 兜底方案：若因平台改版导致接口受限，可使用 `python grading/desktop_apply.py status / snap / apply` 退回 DPI 感知桌面端回填。

---

## 按需扩展参考（平时 0 Token）

- 协议与坐标系速查表（`206/207/300/301`、500 坐标系、`halfNum`、`revise` 反义布尔、OSS ACL）：`references/protocol_spec.md`
- 答案白名单模板：`references/answer_key_template.json`
- 批改计划 JSON 结构（含 `hold_reason` / `stamps` / `pen_strokes` / `page_transforms`）：`references/grading_plan_schema.json`
- 进阶 GitHub 开源增强组件：`references/github_extensions.md`
