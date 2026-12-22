# 爱问云集成工具 2.4.2（附属模块文档）

> **状态说明**：本桌面导出工具现已降级为仓库附属模块，进入按需维护状态。除非明确要求更新或发布本工具，日常开发聚焦主线「爱问云拍照作业 AI 批改」（见根目录 [`README.md`](../README.md) 与 [`docs/GRADING_WORKFLOW.md`](GRADING_WORKFLOW.md)）。

面向 Windows / macOS 的爱问云只读辅助工具，支持免密码读取本机已登录客户端会话，快速导出**实时课堂邀请码 Excel**、**板书 PDF** 和**历史课堂反馈 CSV**（课前预习 + 课后巩固 + 课堂权限）。

- 软件管理页：<https://jokerx.top/projects/software/aiwenyun/>
- 安装包下载：[GitHub Releases](https://github.com/jokerXYH/aiwenyun-downloads/releases/latest)

---

## 下载安装

| 平台 | 文件 | 说明 |
| --- | --- | --- |
| Windows 10/11 x64 | `aiwenyun-tools-windows-x64.exe` | 双击直接运行，无需安装 |
| macOS Apple Silicon (M 系列) | `aiwenyun-tools-macos-arm64.zip` | 解压后拖入「应用程序」 |
| macOS Intel | `aiwenyun-tools-macos-x64.zip` | 解压后拖入「应用程序」 |

> 每个 Release 均附带 `.sha256` 校验文件。
>
> **macOS 首次打开提示未签名**：双击一次后前往「系统设置 → 隐私与安全性 → 安全性」点击「仍要打开」，或在终端执行：
> ```bash
> xattr -dr com.apple.quarantine "/Applications/爱问云集成工具.app"
> ```

---

## 快速使用

### 1. 连接登录态

- **Windows（推荐）**：先打开并登录电脑上的爱问云客户端，再启动本工具即可自动只读识别登录态（免重启、不挤下线、不填密码）。若未登录客户端，也可点击右上角「改用账号密码登录」。
- **macOS**：板书与反馈页支持账号密码登录（密码仅在内存中用于登录，不落盘、不写日志）；邀请码导出可通过本机 `127.0.0.1:9222` 调试端口读取，导出结束后自动恢复客户端窗口。

### 2. 三大功能

顶部标签页切换（支持快捷键 `Ctrl+1` / `Ctrl+2` / `Ctrl+3`）：

- **邀请码导出**：一键拉取实时课堂并按「课程 × 课次」生成矩阵 Excel（含明细表，可选导出 CSV / JSON）。命令行：`python run_cli.py --help`。
- **板书导出**：按时间段列出课堂并按「学期 + 班级」分组，支持「按上课顺序」或「按板书类型」导出 PDF。命令行：`python banshu_export.py --help`。
- **反馈文件导出**：自动按「班级 + 课次」组装 3 份 CSV（本节课课前预习、上一节课课后巩固、本节课历史课堂权限统计报告）。

### 3. 设置与一键更新

点击右上角「设置」可切换界面主题（浅色 / 深色 / 线条小狗）或点击「一键更新」。程序启动时也会自动静默检查新版本，Windows 打包版支持校验 SHA-256 后自动下载替换并重启。

---

## 从源码运行与打包发布（按需）

```bash
pip install -r requirements.txt
python run_gui.py
```

- **运行测试**：`python -m unittest discover -s tests -v`
- **Windows 打包**：`cmd /c "build.bat < nul"`，输出 `dist\爱问云集成工具.exe`（`pyinstaller==6.20.0`）
- **macOS 打包**：`chmod +x build_macos.command && ./build_macos.command`
- **完整发布流程**：见 [`docs/RELEASE.md`](RELEASE.md)

### 附属工具模块清单

| 文件 | 作用 |
| --- | --- |
| `run_gui.py` / `gui.py` | Tkinter 图形界面主程序 |
| `gui_board_view.py` / `gui_feedback_view.py` | 板书页与反馈页视图构建 |
| `run_cli.py` / `cli.py` | 邀请码导出命令行入口 |
| `pipeline.py` / `matrix.py` / `excel.py` | 邀请码抓取流水线、矩阵与 Excel 生成 |
| `banshu_export.py` | 板书清单、并发下载与内置 PDF 生成（批改主线复用其 `scan_token`） |
| `feedback_export.py` / `homework_export.py` | 历史课堂权限与作业成绩导出（批改主线复用其作业查询接口） |
| `net.py` / `login.py` / `analyze.py` | HTTPS 连接池、登录与响应解析（批改主线共用） |
| `token_source.py` / `token_windows.py` / `token_macos.py` / `token_model.py` | 跨平台登录态读取与提取（批改主线共用） |
| `update_checker.py` / `update_installer.py` | 自动更新检查、SHA-256 校验与安装 |
| `config.py` / `theme_art.py` | 全局配置、主题配色与图标绘制 |

<details>
<summary>查看历史版本更新记录（2.3.6 – 2.4.2）</summary>

- **2.4.2**：修复「按讲课顺序」导出板书 PDF 时普通板书与课件批注错位的问题。
- **2.4.1**：板书与反馈文件名恢复 `2.3.15` 规则；保留可选按班级/课次归入文件夹开关并记住目录；列表新增右上角关键词筛选。
- **2.3.15**：课堂权限「任课老师」改为按当前登录账号获取。
- **2.3.14**：修复课前预习/课后巩固 CSV 班级前缀，历史课堂权限统一为 `<课堂名>统计报告.csv`。
- **2.3.12 / 2.3.11**：修复一键更新与 PyInstaller 运行目录展开问题，改用独立 `%TEMP%\aiwenyun-<版本>`。
- **2.3.10**：启动时自动静默检查更新并在主页显示提示。
- **2.3.9**：作业成绩切换至 `homework/zuoye/statistics/stu/homework/list` 并支持超过 100 人自动翻页。
- **2.3.7**：引入 HTTPS 连接复用、反馈复用出勤名单、三页统一展示最近导出结果。
- **2.3.6**：白盒审计加固、区分按上课顺序/按板书类型排序、更新包强制 HTTPS 重定向与 PyInstaller 6.20.0 固定版本。

</details>
