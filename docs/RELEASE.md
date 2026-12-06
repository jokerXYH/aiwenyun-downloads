# 发布规则

本文是爱问云集成工具的唯一发布说明。版本号、GitHub Actions、jokerx.top
下载镜像和 macOS 脚本都按这里的顺序执行。

## 1. 版本号

- 唯一版本来源是 `config.py` 的 `APP_VERSION`。
- Git tag 必须是 `vX.Y.Z`，且满足 `v${APP_VERSION}`（例如
  `APP_VERSION = '2.3.2'` 对应 tag `v2.3.2`）。
- 默认规则：修复用 patch（`2.3.2`），新增用户功能用 minor（`2.4.0`），
  不兼容的大改才用 major。
- 同步更新 `README.md` 标题、`docs/macOS使用说明.txt` 和 CI 默认版本；
  `build_macos.command` 直接读取 `config.py`，不再写死版本号。
- `build-release.yml` 的 `preflight` 会校验 tag 和 `APP_VERSION`，不一致
  会直接失败，避免 Release 文件名、程序标题和下载页版本对不上。

## 2. 发布前检查

在仓库根目录执行：

```bash
python -m unittest discover -s tests -v
```

Windows 本地打包并检查版本：

```powershell
cmd /c "build.bat < nul"
dist\爱问云集成工具.exe --version-file "$env:TEMP\version.txt"
Get-Content "$env:TEMP\version.txt"
```

macOS 本地构建（在 Mac 上执行）：

```bash
chmod +x build_macos.command
./build_macos.command
```

确认 `git status` 只包含本次发布相关文件；不要把 `dist/`、`build/`、
`.venv*`、日志或凭据提交进仓库。

## 3. GitHub Actions 发布

1. 提交版本号和代码改动：
   ```bash
   git add ...
   git commit -m "release: 2.3.2（反馈导出保留 26秋 学期）"
   ```
2. 打 tag 并推送：
   ```bash
   git tag -a v2.3.2 -m "爱问云集成工具 2.3.2"
   git push origin main
   git push origin v2.3.2
   ```
3. `.github/workflows/build-release.yml` 使用同一个 tag 的 concurrency，
   重复触发会取消旧 run，避免两个构建同时覆盖 Release。随后依次：
   - `preflight`：校验 tag == `v${APP_VERSION}`；
   - Windows：单测、PyInstaller、`--smoke-test` / `--ssl-test`；
   - macOS arm64 / x64：单测、`build_macos.command`、包内 smoke/ssl；
   - Release：上传 `aiwenyun-tools-windows-x64.exe`、
     `aiwenyun-tools-macos-arm64.zip`、`aiwenyun-tools-macos-x64.zip`、
     对应 `.sha256` 和 `macOS-DIAGNOSE.command`。
4. 必须确认 Actions 运行成功，不能只看 push 成功。失败时先修代码并重新
   发一个 patch 版本；不要强推已发布的 tag。

验证 Release 资产：

```bash
gh release view v2.3.2
# 或打开 https://github.com/jokerXYH/aiwenyun-downloads/releases/tag/v2.3.2
```

## 4. 发布到 jokerx.top

服务器分发由站点仓库（私有）完成，不把凭据或 `deploy/` 放进本仓库。

1. 在站点仓库更新：
   - `projects/software/aiwenyun/index.html`：版本徽标、构建日期、文件大小、
     下载链接 query、更新说明、安全说明；
   - `projects/software/index.html`：爱问云卡片版本和链接；
   - `docs/CHANGELOG.md`：本次用户可感知变化；
   - `deploy/bt-panel/README.md`：部署历史（成功后追加）。
2. 推送站点仓库 `main`，让 `.github/workflows/deploy.yml` 部署页面；
   Runner 不可用时才按站点仓库说明使用 `node bt-deploy.cjs` 兜底。
3. 触发站点仓库的 `.github/workflows/mirror-aiwenyun.yml`，输入本次 tag。
   该工作流会从 GitHub Release 下载 `aiwenyun-tools-*`，校验 SHA-256，
   并以 `aiwenyun-invite-*` 旧文件名部署到
   `/downloads/aiwenyun/`，避免破坏已有下载链接。
4. 验证：
   ```bash
   curl -I https://jokerx.top/downloads/aiwenyun/aiwenyun-invite-windows-x64.exe
   curl -I https://jokerx.top/downloads/aiwenyun/aiwenyun-invite-macos-arm64.zip
   curl -I https://jokerx.top/downloads/aiwenyun/aiwenyun-invite-macos-x64.zip
   ```
   再核对页面版本、exe 的 `--version-file`、zip 解压后的
   `CFBundleShortVersionString`，以及服务器 `.sha256` 与 Release `.sha256`
   完全一致。
5. 更新 `deploy/bt-panel/README.md` 的部署历史，记录 tag、Actions run id、
   三个平台文件的 SHA-256、页面验证结果。

镜像文件名映射：

| Release 资产（GitHub） | jokerx.top 文件名 |
| --- | --- |
| `aiwenyun-tools-windows-x64.exe` | `aiwenyun-invite-windows-x64.exe` |
| `aiwenyun-tools-macos-arm64.zip` | `aiwenyun-invite-macos-arm64.zip` |
| `aiwenyun-tools-macos-x64.zip` | `aiwenyun-invite-macos-x64.zip` |

## 5. macOS 脚本

`build_macos.command` 是 Apple 上可用的构建脚本，目标平台 macOS 12+。

使用方式：

```bash
cd 爱问云仓库
chmod +x build_macos.command
./build_macos.command
```

要求：

- macOS；
- Python 3.10+（推荐 python.org 3.12，自带 Tkinter）；
- 如果使用 Homebrew Python，先执行 `brew install python-tk@3.12`；
- 脚本会创建 `.venv-macos` 并安装 `requirements.txt`。

产物：

- `dist/aiwenyun-tools-macos-<arch>.zip`
- `dist/aiwenyun-tools-macos-<arch>.sha256`

脚本会从 `config.py` 读取 `APP_VERSION` 写入 `Info.plist`，构建后自动运行
包内 `--smoke-test`；CI 还会运行 `--ssl-test` 并验证 zip 解压、签名和
证书。

首次打开未签名包：macOS 15+ 不再支持右键 → 打开。双击一次，然后到
「系统设置 → 隐私与安全性 → 安全性」点「仍要打开」；或执行：

```bash
xattr -dr com.apple.quarantine "/Applications/爱问云集成工具.app"
```

### 此前 macOS 问题的规避

- **脚本行尾**：`.gitattributes` 固定 `*.command` / `*.sh` 为 LF，避免
  `bad interpreter: /bin/bash^M`。
- **版本漂移**：旧脚本把 `2.2.1` 写死在 `plutil`；现在只读
  `config.py`，并由 CI preflight 校验 tag。
- **证书校验失败**：打包收集 `certifi`，包内 smoke/ssl 自检覆盖 CA。
- **zip 丢执行位/符号链接**：用 `ditto -c -k --sequesterRsrc --keepParent`
  打包，CI 用 `ditto -x -k` 解压验证。
- **macOS 白屏**：客户端启动走 `open -a` 并在导出后恢复窗口（2.1.2 起）。
- **Python 版本过旧**：脚本明确检查 3.10+，并拒绝复用旧 `.venv-macos`。
- **Gatekeeper 文案**：脚本和文档统一为 macOS 15+ 的「仍要打开」流程，
  不再提示已失效的右键打开。

## 6. 本次发布记录

### v2.3.15 · 2026-12-06

- tag：`v2.3.15`（发布提交 `51cd8c3`）。
- 内容：课堂权限导出的「任课老师」按当前登录账号获取；数形许账号仍为「数形许」，其他账号显示自己的教师姓名。保留 2.3.14 的反馈文件名修复：课前/课后带班级前缀，历史权限使用 `<课堂名>统计报告.csv`。
- 验证：266 项单测通过；本地 `build.bat` 产物 `--version-file` 返回 `2.3.15`，smoke/ssl 退出码 0；flat 命名复现输出 `26秋7MAA71-课前预习-专题十二.csv`、`26秋7MAA71-课后巩固-专题十一.csv`、`26秋7MAA71（数形许）-12统计报告.csv`；老师名字段覆盖测试通过。
- 构建/发布：`build-release.yml` run `47631813273` **success**（Publish 首次因 Release API 未关联 tag 失败，重跑失败 job 后成功）。
- Release 资产：Windows `21,674,767B` / `984dce0eb9bb61812a38d250ba0d000333ed942a64c1e667b736bbdeb3d3c3d7`；macOS arm64 `17,989,645B` / `ee65b0a374d4d03445003863387c587a1426e0c873461de7194aee7a763f5852`；macOS x64 `19,401,791B` / `bfacf8edee29633e160f71093b6265f19d631e5f7d56192fabe217644bbfe106`。
- 镜像：`mirror-aiwenyun.yml` run `47632051137` **success**；站点：`deploy.yml` run `47632128230` **success**，下载页/软件管理页 v2.3.15。
- 线上验收：公网 exe `21,674,767B`，SHA-256 与 Release 一致；更新检查 `2.3.12 → 2.3.15` 正常。

### v2.3.14 · 2026-12-06

- tag：`v2.3.14`（发布提交 `82c6a4e`）。
- 内容：修复反馈直接导出时「课前预习」「课后巩固」缺少班级前缀；历史课堂权限改为 `<课堂名>统计报告.csv`（保留「统计报告」）。
- 验证：265 项单测通过；本地 `build.bat` 产物 `--version-file` 返回 `2.3.14`，smoke/ssl 退出码 0。
- 构建/发布：`build-release.yml` run `47631265724` **success**（Publish 重跑后成功）。
- Release 资产：Windows `21,673,438B` / `80e81d6c63db936c8e3b08a6933fce815a6aaf638821fea4b2ff4bd82ef19bb5`；macOS arm64 `17,989,001B` / `2f23aea8db888617489aabb81731f8b47c207a0429e3992eb30b97bbffbcd8ff`；macOS x64 `19,401,672B` / `b8a350993e40c62286e490df816733de77e2a3f2043b5c1202c313bcaea51f3f`。
- 说明：该版本随后由 v2.3.15 取代，最终线上为 v2.3.15。

### v2.3.13 · 2026-12-06

- tag：`v2.3.13`（发布提交 `deab443`）。
- 内容：仅提升版本号并重新构建发布，功能与 2.3.12 一致；用于让已安装 2.3.12 及更早版本的客户端通过启动检查收到更新提示。
- 验证：264 项单测通过；本地 `build.bat` 产物 `--version-file` 返回 `2.3.13`，smoke/ssl 退出码 0；线上更新检查 2.3.12 → 2.3.13 正常。
- 构建/发布：`build-release.yml` run `47629716714` **success**；Publish 首次因 GitHub Release API 未及时关联 tag 失败，重跑失败 job 后成功。
- Release 资产：
  - Windows `21,673,058B` / SHA-256 `146a3d2b4cfe01fafbbc0533d5bc0c3c6949a30e6ebd0a3dba09d69a3ea57975`
  - macOS arm64 `17,988,337B` / SHA-256 `591d007d31225dbfdf18909481b5b7e6b987526570df3f578a145b4ff4337ae9`
  - macOS x64 `19,401,928B` / SHA-256 `c071698ebae5959b276a2c8e0f63efdef62c74ff2a075da19562b84b154c1f04`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 镜像：`mirror-aiwenyun.yml` run `47629973355` **success**；站点：`deploy.yml` run `47630133896` **success**，下载页与软件管理页 v2.3.13、构建日期 2026-12-06。
- 线上验收：公网 exe `21,673,058B`，SHA-256 与 Release 一致，`--version-file` 返回 `2.3.13`。

### v2.3.12 · 2026-12-02

- tag：`v2.3.12`（发布提交 `5f90fc9`）。
- 内容：修复 2.3.11 Windows 包把构建机临时路径写死进 exe，导致部分电脑启动报 `Failed to load Python DLL ... python312.dll` 的问题；运行目录改为运行时展开的 `%TEMP%\aiwenyun-2.3.12`。更新器增加 8 秒启动检测、失败重试、旧备份 mtime 保留和失败后恢复重启旧版本。
- 验证：264 项单测 + 22 个子测试通过；Windows 包 `--version-file` 返回 `2.3.12`，smoke/ssl 退出码 0；CI 包内嵌 `%TEMP%\aiwenyun-2.3.12` 字面量，换 TEMP 目录启动验证成功；2.3.5 → 2.3.12 替换启动成功。
- 构建/发布：`build-release.yml` run `46806284271` **success**（Publish 首次失败，重跑后成功）。
- Release 资产：Windows `21,673,712B` / `014f1e4c...`；macOS arm64 `17,989,385B` / `44ef7b6f...`；macOS x64 `19,402,365B` / `a2787a30...`。
- 镜像：`mirror-aiwenyun.yml` run `46807176297` **success**；站点：`deploy.yml` run `46807470015` **success**，页面 v2.3.12。
- 注意：`v2.3.11` 的 Windows 包受构建机路径影响，已标注为不推荐并直接由 v2.3.12 替代。

### v2.3.10 · 2026-12-02

- tag：`v2.3.10`（发布提交 `b299141`）。
- 内容：程序每次启动时静默检查更新；有新版本时在主页显示提示，沿用设置中的「一键更新」；无新版本或检查失败时不显示提示、不打断启动。
- 验证：264 项单测 + 22 个子测试通过；Windows 包 `--version-file` 返回 `2.3.10`，`--smoke-test` / `--ssl-test` 退出码 0。线上页面为 2.3.10 时，模拟 2.3.9 启动显示「发现新版本 v2.3.10」横幅；2.3.10 启动不显示。
- 构建/发布：`build-release.yml` run `46802038070` **success**（preflight、Windows、macOS arm64、macOS x64 全绿）。首次 Publish 因 GitHub Release API 未及时关联 tag 失败，重跑失败 job 后成功。
- Release 资产：
  - Windows `21,670,536B` / SHA-256 `8a295b3f1e9fd040f3bfcfda07caae5fc791ae6fffe58b012f705819dc757904`
  - macOS arm64 `17,988,964B` / SHA-256 `a52d92290cb0b5b7f405a7139a96e3193a01b0777cc739a4e93eb16ab89f9512`
  - macOS x64 `19,401,131B` / SHA-256 `00b70797b029930cab325c3e3721e287a9da78f001f297fc1e6eb76e94d52c9c`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 镜像：`mirror-aiwenyun.yml` run `46802672534` **success**；三个包与 `.sha256` 公网 200，SHA-256 与 Release 一致。
- 站点：`deploy.yml` run `46802792152` **success**；下载页和软件目录显示 v2.3.10。

### v2.3.9 · 2026-12-02

- tag：`v2.3.9`（发布提交 `780370b`）。
- 内容：适配教师端作业成绩新接口，修复反馈导出 / 作业导出中作业成绩全部读取失败（旧接口 `getAllZuoyesByZuoyeIdNew` 返回 `code=7`）；改用 `homework/zuoye/statistics/stu/homework/list`，保留旧接口回退，成绩超过 100 人自动翻页。
- 验证：263 项单测 + 22 个子测试通过；Windows 包 `--version-file` 返回 `2.3.9`，`--smoke-test` / `--ssl-test` 退出码 0；本机用已登录客户端只读复现，15 个课次 / 24 个作业成绩读取 0 失败，课次导出 3 个 CSV、0 失败。
- 构建/发布：`build-release.yml` run `46798879638` **success**（preflight、Windows、macOS arm64、macOS x64 全绿）。首次 Publish 因 GitHub Release API 未及时关联 tag 失败，重跑失败 job 后成功。
- Release 资产：
  - Windows `21,671,138B` / SHA-256 `8d240de9ef9c4aa2b32df79e81130fdf127fa55381c7c4dcabac2a9201438dbc`
  - macOS arm64 `17,987,235B` / SHA-256 `ba9a5142578b4edc0b2660cbe3ead61826470efbb85511d606dce73bab8d9e4d`
  - macOS x64 `19,400,143B` / SHA-256 `886350a7629777638b7d85e72e91f507c33c2babdb5c0b370af4cc774d05f560`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 镜像：`mirror-aiwenyun.yml` run `46799791926` **success**；三个包与 `.sha256` 公网 200，SHA-256 与 Release 一致。
- 站点：`deploy.yml` run `46799905572` **success**；下载页和软件目录显示 v2.3.9，`macOS-README.html` 同步更新。

### v2.3.6 · 2026-11-26

- tag：`v2.3.6`（发布提交 `30e268c`）。
- 内容：修复 2.3.5 在部分 Windows 环境启动时报 PyInstaller onefile
  `Security validation failure: unexpected name of application's home directory!`
  的问题——将打包依赖固定为 `pyinstaller==6.20.0`，不再使用 6.22.x 的该安全校验；
  同时复核板书「按上课顺序 / 按板书类型」两套排序，保持独立且与爱问云
  「按讲课顺序 / 按板书类型顺序」对应。
- 验证：262 项单测通过；新增排序用例用同一组页码/时间冲突数据断言两种结果不同；
  Windows 打包版 `--version-file` 返回 `2.3.6`。
- 构建/发布：`build-release.yml` run `45751551298` **success**；preflight、
  Windows、macOS arm64、macOS x64 全绿。首次 Publish 因 GitHub Release API
  未及时关联 tag 失败，重新运行 Publish job 后成功。
- Release 资产：
  - Windows `21,662,778B` / SHA-256
    `1ffef67f48862c28bf5fd35752edd9c2262ec876d9ee68d6c07a619edf99a217`
  - macOS arm64 `17,977,878B` / SHA-256
    `3cc1c5a54aa2d7db6e4c28f29116f8a49c2072d70107bd77f06dc66887e68c12`
  - macOS x64 `19,390,951B` / SHA-256
    `0a82f63518ed21317c55c104de8ecd2bc5fed9646aadf88c5a8c80c99c5c4a54`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 服务器：`mirror-aiwenyun.yml` run `45752114394` success；三个安装包
  与 `.sha256` 镜像到 `/downloads/aiwenyun/`，公网 HEAD 全 200，Windows
  SHA-256 与 Release 一致。
- 站点：`deploy.yml` run `45752097410` success；页面与软件管理卡片
  v2.3.6，`macOS-README.html` 同步更新并返回 200。
- 线上验收：下载页版本徽标 `v2.3.6`；下载的 Windows 包 `--version-file`
  返回 `2.3.6`，SHA-256
  `1ffef67f48862c28bf5fd35752edd9c2262ec876d9ee68d6c07a619edf99a217`
  与 Release 一致。

### v2.3.5 · 2026-11-26

- tag：`v2.3.5`（发布提交 `9440936`）。
- 内容：白盒审计修复与稳定性加固——课程表缺失课次不再与显式课次撞号、
  `第N节课` 正确解析、`groups` 字符串不再拆字符；作业/反馈/登录对异常字段
  类型按缺失处理；板书分页加 200 页上限、`genBs` 缺地址按无板书处理；
  全局冷却不越过课堂截止时间；CSV/JSON/诊断临时文件清理；更新只允许
  HTTPS 重定向；macOS 单测兼容修复后重发。
- 验证：本地 261 项单测通过；Windows 打包版 `--version-file` 返回 `2.3.5`。
- 构建/发布：`build-release.yml` run `45748929371` **success**；preflight、
  Windows、macOS arm64、macOS x64 全绿。首次 Publish 因 GitHub Release API
  未及时关联 tag 失败，重新运行 Publish job 后成功；未改动 CI 配置。
- Release 资产：
  - Windows `21,690,018B` / SHA-256
    `e0d935df87b0cb96209b950e8c87bdd8214d857dc7f5a34a470399035758776d`
  - macOS arm64 `17,978,916B` / SHA-256
    `afe823e5d621b7b8fdb7a33531b70c2a5ae714040caf7bbf80023226db31ce7f`
  - macOS x64 `19,393,358B` / SHA-256
    `48ccb483db42d7c9e3e61d6d338572d39e6851924c1dd2ba67c799c20b034932`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 服务器：`mirror-aiwenyun.yml` run `45749487022` success；三个安装包
  与 `.sha256` 镜像到 `/downloads/aiwenyun/`，公网 HEAD 全 200，SHA-256
  与 Release 一致。
- 站点：`deploy.yml` run `45749465264` success；页面与软件管理卡片
  v2.3.5，`macOS-README.html` 同步更新并返回 200。
- 线上验收：下载页版本徽标 `v2.3.5`；Windows 本地包 `--version-file`
  返回 `2.3.5`；三个 `.sha256` 与 Release 资产一致。
- 过程记录：`v2.3.3`、`v2.3.4` 因 macOS CI 单测导入/平台兼容问题失败，
  未生成 Release；按规则递增 patch 为 `v2.3.5`，未强推已推送的 tag。

### v2.3.2 · 2026-11-26

- tag：`v2.3.2`（发布提交 `b09ee74`）。
- 内容：反馈文件导出在常态（未显式筛选季度）下保留「26秋」等学期前缀，
  列表、班级目录和 CSV 文件名与显式筛选 26秋 一致。
- 验证：157 项单测通过；真实登录态按「最近30天」导出 15 个课次反馈、
  39 个 CSV、0 失败，所有路径包含 `26秋`；Windows 包 `--version-file`
  返回 `2.3.2`。
- 构建/发布：`build-release.yml` run `45742407674` **success**；
  preflight、Windows、macOS arm64、macOS x64 全绿，Publish release 首次
  因 Release API 未关联 tag 失败，重跑失败 job 后成功。
- Release 资产：
  - Windows `21,685,262B` / SHA-256
    `4b3015e84801d5b7ba95cb4f9455d6ef1ecf81e2f227fd28fa46ffc96bb3ae93`
  - macOS arm64 `17,973,815B` / SHA-256
    `01917b319660b3f23b035c79497fa5aa838994247350903d1b1e27467957aeee`
  - macOS x64 `19,388,528B` / SHA-256
    `843b600cf33f8459bac5cae0127f471a72d610568acd375e957b380c11b26b9d`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 服务器：`mirror-aiwenyun.yml` run `45742807389` success；三个安装包
  与 `.sha256` 镜像到 `/downloads/aiwenyun/`，大小和 SHA-256 与 Release
  一致。
- 站点：`deploy.yml` run `45742997805`、`45743184277` success；页面与
  软件管理卡片 v2.3.2，`macOS-README.html` 同步更新。
- 线上验收：下载页版本徽标 `v2.3.2`，Windows 包 `--version-file` 返回
  `2.3.2`；三个 `.sha256` 与 Release 资产一致。
- 过程记录：首次 Publish 因 GitHub Release API 未把新 tag 关联到草稿
  Release 而失败（生成了 `untagged-*` 草稿链接）；保留原 run，重跑失败
  job 后按幂等逻辑找到 `v2.3.2` 草稿并完成上传发布，未改动 CI 配置。

### v2.3.1 · 2026-11-26

- tag：`v2.3.1`（发布提交 `c0d69a1`）。
- 构建/发布：`build-release.yml` run `45652516098` **success**；
  preflight、Windows、macOS arm64、macOS x64、Publish release 全绿。
- Release 资产：
  - Windows `21,677,663B` / SHA-256
    `60f85b296b8b16ebb1dafd24cd73c10a1ba5b6ee3a93a763def4e2e5a1fad9c3`
  - macOS arm64 `17,966,062B` / SHA-256
    `ffbe25f91968e1bce62722ba378c2f8fd640ab6e2fc212dd3d1f2ff116400553`
  - macOS x64 `19,380,404B` / SHA-256
    `2896555dd20ae48d1002bbe6ca52c9872b2f2458ee5c273cc4202503f20aa533`
  - `macOS-DIAGNOSE.command` `2,423B`。
- 服务器：`mirror-aiwenyun.yml` run `45655349738` success；镜像按
  GitHub Release API digest 校验，三个文件 SHA-256 与 Release 一致。
- 站点：`deploy.yml` run `45652966740`、`45654404955`、`45655305714`
  success；页面 v2.3.1，`macOS-README.html` 站内 200。
- 线上验收：下载 Windows exe 后 `--version-file` 返回 `2.3.1`；三个
  `.sha256` 与 Release 资产一致。
- 过程记录：2.3.0 的 tag 因 macOS runner 的 UTC 时区测试失败，已改为
  UTC+8 断言；GitHub Release API 曾连续 500，发布 job 改为 `gh` 幂等
  重试后成功。2.3.0 与误带未提交反馈改动的 2.3.1 预发布 tag 已删除，
  本次发布 tag 为 `v2.3.1`。
