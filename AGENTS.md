# 项目约定

## 项目定位与主次分工

- **核心主线：爱问云拍照作业 AI 批改**（代码位于 `grading/`，Codex 技能位于 `.agents/skills/aiwenyun-homework-grader/`，完整手册见 [`docs/GRADING_WORKFLOW.md`](docs/GRADING_WORKFLOW.md)）。
- **附属模块：爱问云集成工具**（`run_gui.py`、`gui.py`、`banshu_export.py`、`feedback_export.py`、`build.bat` 等桌面导出工具）。
  - **默认冻结**：除非用户明确要求修改、修复或发布「爱问云集成工具」，否则**不要修改其源码，也不要运行 `build.bat` 打包 `dist\爱问云集成工具.exe`**。
  - 批改主线仅复用其底层只读会话能力（`token_windows.py`、`net.py`、`banshu_export.scan_token`、`homework_export.fetch_scores`），请勿破坏这些基础模块的导入兼容性。

## 作业批改安全与省 Token 约定

- **主路线走纯接口**：统一通过 `python grading/*.py` 执行「拉原图/预处理 → 识图生成计划 → 生成独立草稿 → 三级快审看板 → 纯接口上传提交」，避免纯鼠标模拟占用桌面或反复截屏消耗 Token。
- **默认禁止静默写入**：`grading/api_submit.py` 默认 `--mode dry-run`；仅在用户明确确认目标学生与批改结果后，才执行 `--mode commit --confirm-commit`（新作业首次建议先 `--student` 单人验证）。
- **隐私与临时目录**：拉取的学生作业照片、独立草稿与复核看板统一存放在 `.grading_work/`（已被 `.gitignore` 忽略），严禁提交进 Git。
- **关键协议铁律**：
  - `yxt/servlet/zuoye/pigai` 的 `revise` 为反义布尔（`true`=不需要订正 `status=99`，`false`=需要订正 `status=12`）；
  - 半对数量字段名为 `halfNum`（及 `cmdStatistics.halfNum`）；
  - 批改锁须先查 `pigai/lockInfo` 再调 `pigai/start`，结束后必调 `pigai/stop`。

## 附属工具打包发布（仅当明确要求更新「爱问云集成工具」时适用）

- Windows 打包命令：`cmd /c "build.bat < nul"`，产物为 `dist\爱问云集成工具.exe`。
- macOS 构建使用 `build_macos.command`，版本号只改 `config.py` 的 `APP_VERSION`（tag 为 `v${APP_VERSION}`）。
- 完整说明见 [`docs/LEGACY_TOOLS.md`](docs/LEGACY_TOOLS.md) 与 [`docs/RELEASE.md`](docs/RELEASE.md)。
