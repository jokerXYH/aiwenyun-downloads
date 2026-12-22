# 爱问云桌面端批改协议速查表（基于客户端 JS 与真实样本逆向验证）

> 本文件按需查阅，不常驻上下文。以下所有结论均来自爱问云 PC 客户端（Electron）前端 JS 与真实作业样本核验。

## 1. `info.plist` 结构与指令码（`nl` 枚举）

| Opcode | 名称 | 结构 | 说明 |
| --- | --- | --- | --- |
| `201` | `INPUTIMG` | `[0, 201, cmdId, 0, [fname, fname], [0, 0], [0, 0]]` | 学生提交原图，位于 `cmds/`，**批改时必须原样保留在 `cmds` 中** |
| `202` | `INPUTTEXT` | `[0, 202, cmdId, parentId, text, ...]` | 学生附带文本，原样保留 |
| `206` | `MARKING` | `[0, 206, markId, imgCmdId, markType, [x_plaso, y_plaso], [0, 0]]` | 批改印章：`0`=对（✓）、`1`=错（✗）、`2`=半对（✓/） |
| `207` | `UPDATEIMG` | `[0, 207, imgCmdId, 0, [fname, fname], [0, 0], [0, 0]]` | 替换渲染图为 `rcmds/<fname>`（红笔划线、旋转、镜像直接烘焙进该 JPEG） |
| `220` | `TAG` | `[0, 220, tagId, imgCmdId, text, [x, y], [0, 0], rgba, font]` | 标签批注（可选） |
| `300` | `GRADE` | `[0, 300, gradeStr]` | 评优等级：`"-"`（未评）或 `"努力"` / `"过关"` / `"不错"` / `"良好"` / `"优秀"` |
| `301` | `COUNT` | `[0, 301, correctNum, errNum, halfCorrectNum]` | 后台统计与 `halfCorrectNum` 均由此指令解析 |
| `302` | `TEXTAREA` | `[0, 302, ...]` | 图上文字批注（可选） |

顶层元数据（PC 端批改后）：
```json
{
  "cmds": [...],
  "rcmds": [...],
  "duration": 0,
  "device": "pc",
  "version": 8.1,
  "module": "rcmds",
  "commentInfo": {
    "currentGrade": "-",
    "currentScore": 75,
    "currentComment": "本次作业的错题题号为：3 5\n...",
    "currentImage": [],
    "gradeScore": 0,
    "templateInfos": []
  }
}
```

## 2. 印章坐标换算公式（已用真实样本像素级验证）

客户端逻辑宽度常量恒为 `w5 = 500.0`，印章左上角偏移 `-10.0`：
- 生成 `206` 坐标（由最终底图宽高 `(W, H)` 与点击中心 `(x_px, y_px)` 计算）：
  - `x_plaso = max(0, x_px / W * 500.0 - 10.0)`
  - `y_plaso = max(0, y_px / W * 500.0 - 10.0)`（**注意：纵坐标分母同样是宽度 `W`，不是高度 `H`**）
- 若页面经 `207` 旋转了 90°/270°，`(W, H)` 取旋转后的实际宽高。

## 3. 官方算分公式

与客户端 `Math.round` 一致（半入向上取整）：
```python
score = math.floor(((correct + 0.5 * half) / (correct + wrong + half)) * 100.0 + 0.5)
```
已用 4 份真实样本验证 100% 吻合：样本A `(6,0,0)→100`、样本B `(4,1,1)→75`、样本C `(5,0,1)→92`、样本D `(1,3,2)→33`。

## 4. OSS 临时中转上传流程（已用隔离 `temp/` 路径实测 HTTP 200）

1. 获取教师上传凭证：`POST yxt/servlet/sts/getTeacherHomeworkUploadToken`
   - 载荷：`{"optType": 0, "contentType": 0, "zuoyeId": "<zuoyesId>", "fileId": "<genFrom110_fileId>"}`
   - 注意：`zuoyeId` 字段实际传的是学生单份作业记录的 `zuoyesId`！
   - 返回：`stsToken`（含 `bucket="file-plaso"`, `region="oss-cn-hangzhou"`, `uploadPath="temp/1/<orgId>/<ts>-<rand>"`, 临时 AK/SK/SecurityToken）及 32 位 `uploadToken`。
2. **先上传变更图**（如有 `207`）：`PUT <uploadPath>/rcmds/<fname>`
   - 请求头：`Content-Type: image/jpeg`、`x-oss-security-token: <stsToken>`、**`x-oss-object-acl: public-read`**。
   - **无需重传学生原始 `cmds/*` 图片**。
3. **最后上传批注清单**：`PUT <uploadPath>/info.plist`
   - 必须先 `gzip.compress(json_bytes, compresslevel=3)` 并验证魔数 `0x1f 0x8b` 及往返解压一致；
   - 请求头：`Content-Type: application/json`、`Content-Encoding: gzip`、`x-oss-security-token: <stsToken>`（私有 ACL，不设 `public-read`）。

## 5. 正式提交接口与锁生命周期

1. 查快捷评语：`POST homework/zuoye/getQuickComment` `{}`
2. 加批改锁：`POST yxt/servlet/zuoye/pigai/start` `{"zuoyesId": "<zuoyesId>"}`
3. 正式提交：
   - 首评（`status == 11`）：`POST yxt/servlet/zuoye/pigai`
   - 订正再批（`status == 13`）：`POST yxt/servlet/zuoye/zaipigai`（`score/grade/comment/gradeScore` 改为 `score_dz/grade_dz/comment_dz/gradeRevScore`）
   - 核心载荷字段：`zuoyesId`, `fileId`, `location`（填 `stsToken.uploadPath`）, `uploadToken`, `type=5`, `duration=0`, `errNum`, `correctNum`, **`halfNum`**（注意不是 `halfCorrectNum`！）, `bitStatus=0`, `refFiles="[]"`, `grade`, `score`, `comment`, `gradeScore=0`, **`revise`**（**反义布尔**：`true`=不需要订正→`status=99` 已完成，`false`=需要订正→`status=12` 待订正！）, `peerPublic`, `pigaiStartTime`（毫秒时间戳）, `cmdStatistics`（含 `halfNum`）。
4. 释放锁：`POST yxt/servlet/zuoye/pigai/stop` `{"zuoyesId": "<zuoyesId>"}`

## 6. 桌面端评语丢失原因

桌面端会把画布印章与红笔矢量数据落盘到 `%APPDATA%\ai_client\uploadTemp\<ts>hw\{draftInfo, info.plist, rcmds/*}`，但此时 `info.plist` 中 `commentInfo.currentScore = -1`、`currentComment = ""`；评分与评语仅暂存在编辑页内存中，切走学生容易丢失。因此本技能将完整草稿（含评语与算分）独立保存在 `.grading_work/<zuoyeId>/drafts/`。
