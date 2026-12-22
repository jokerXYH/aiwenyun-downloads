# 爱问云拍照作业 AI 批改工作台

面向爱问云桌面端（`ai-yxt.exe`）拍照型讲义作业的 **低 Token、纯接口、免占桌面 AI 辅助批改方案**，内置可直接交给 Codex / Antigravity 调用的 Agent Skill（`.agents/skills/aiwenyun-homework-grader/`）与本地 Python 工具链（`grading/`）。

> 完整操作步骤与协议细节见 [`docs/GRADING_WORKFLOW.md`](docs/GRADING_WORKFLOW.md)。

---

## 核心特性

- **纯接口免占桌面（单份回填 1.5～2 秒）**：直接复用本机已登录爱问云桌面端会话，通过 OSS 临时中转上传与 `yxt/servlet/zuoye/pigai` 完成印章、红笔划线、分数与评语提交，彻底告别模拟鼠标翻页与窗口占用。
- **极低 Token 消耗**：拉高清原图、安全切桌边、微倾斜纠偏、暗图去阴影增强（保留红/蓝笔色彩）、模糊与漏页质检、SymPy 数学验算、官方算分、快捷评语拼接与 HTML 看板渲染全部在本地 Python 零 Token 完成；多页竖拼带 `10×10` 坐标网格，**AI 每生仅读 1 次图**。
- **彻底解决评语丢失**：完整批注、分数、评语独立落盘在 `.grading_work/<zuoyeId>/drafts/`，不依赖桌面端切学生易丢评语的临时缓存。
- **红/黄/绿三级快审 + 三重安全护栏**：支持本地渲染所见即所得预演图与单文件 `review_board.html`；提交脚本默认 `--mode dry-run`，支持 `--mode stage-only` 隔离 `temp/` 上传验证，正式写入需显式 `--mode commit --confirm-commit`，并自动查批改锁、防覆写已批改作业及回读审计。

---

## 快速上手（6 步流水线）

前置条件：本机 `ai-yxt.exe` 保持登录，并安装批改依赖：

```bash
pip install -r grading/requirements.txt
```

```powershell
# 1. 列出近期待批改作业 & 零 Token 拉取高清原图、原 info.plist 与快捷评语
python grading/fetch_and_prep.py list --days 14
python grading/fetch_and_prep.py pull --zuoye-id <ZUOYE_ID> --grid --stitch

# 2. 让 Codex / AI 读图生成 .grading_work/<ZUOYE_ID>/grading_plan.json
#    （遇到化简/方程等价可零 Token 调用：python grading/math_verify.py --student "..." --expected "..."）

# 3. 零 Token 生成结构化批注草稿（500 坐标系印章 + 红笔/旋转烘焙图 + 官方算分 + 快捷评语拼接）
python grading/build_annotation.py `
  --manifest .grading_work/<ZUOYE_ID>/manifest.json `
  --plan .grading_work/<ZUOYE_ID>/grading_plan.json

# 4. 零 Token 生成红/黄/绿三级复核看板，浏览器 30 秒快审确认
python grading/build_review_board.py `
  --manifest .grading_work/<ZUOYE_ID>/manifest.json `
  --plan .grading_work/<ZUOYE_ID>/grading_plan.json

# 5. 本地校验（默认 dry-run）或隔离 temp/ 上传预演（stage-only，零学生数据影响）
python grading/api_submit.py --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json --mode dry-run
python grading/api_submit.py --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json --student <姓名> --mode stage-only

# 6. 确认无误后执行纯接口正式提交（首次建议先加 --student 单人验收）
python grading/api_submit.py --drafts-index .grading_work/<ZUOYE_ID>/drafts/drafts_index.json --student <姓名> --mode commit --confirm-commit
```

### 一键交给 Codex 批改

直接把讲义标准答案与下面模板发给 Codex（自动触发 `aiwenyun-homework-grader` 技能）：

```text
请使用 aiwenyun-homework-grader 技能批改爱问云作业【<作业标题或zuoyeId>】。
本次只批改以下题目与标准答案（忽略同页空白的课堂题）：
1. <题号与标准答案/采分点>
先拉图质检、逐生精读生成 grading_plan.json、独立草稿与 review_board.html，停在 dry-run 等我确认后再提交。
```

---

## 项目结构

| 路径 | 角色 | 说明 |
| --- | --- | --- |
| `grading/fetch_and_prep.py` | **主线** | 拉待批改清单、高清原图、原始 `info.plist`、快捷评语，本地预处理与质检 |
| `grading/math_verify.py` | **主线** | 本地 SymPy 数学表达式与方程解集等价验算 |
| `grading/build_annotation.py` | **主线** | 生成 `info.plist(.gz)`、`rcmds` 红笔/旋转图、官方算分、快捷评语拼接与预演图 |
| `grading/build_review_board.py` | **主线** | 生成红/黄/绿三级离线单文件 HTML 快审看板 |
| `grading/api_submit.py` | **主线** | 纯标准库 OSS 上传与 `pigai`/`zaipigai` 安全提交（`dry-run` / `stage-only` / `commit`） |
| `grading/desktop_apply.py` | 兜底 | DPI 感知桌面端半自动回填（接口受限时备用） |
| `.agents/skills/aiwenyun-homework-grader/` | **主线** | Codex / Antigravity 低 Token 技能入口（`SKILL.md`）与按需协议参考（`references/`） |
| `docs/GRADING_WORKFLOW.md` | **主线** | 完整操作手册、流程图与实测协议避坑表 |
| `net.py` / `token_*.py` / `banshu_export.py` / `homework_export.py` | 共用底层 | 只读会话扫描、HTTPS 连接池与作业查询复用层 |
| `run_gui.py` / `gui*.py` / `build.bat` 等 | 附属模块 | 爱问云集成工具（默认冻结，仅按需维护） |

---

## 爱问云集成工具 2.4.2（附属模块）

本仓库原有桌面导出工具（实时课堂邀请码 Excel、板书 PDF、历史课堂反馈 CSV）现作为附属模块归档保留，**除非明确要求，日常批改迭代无需更新或重新打包该工具**。

- 完整使用说明、下载链接、构建打包及历史更新记录已迁至：[`docs/LEGACY_TOOLS.md`](docs/LEGACY_TOOLS.md)
- 如需运行原有离线单元测试：`python -m unittest discover -s tests -v`
