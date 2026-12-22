# 进阶 GitHub 开源增强组件（按需接入，默认零额外重依赖）

当前技能包默认只依赖本机已安装的轻量库（`Pillow`、`opencv-python`、`numpy`、`sympy`、`PyMuPDF`）。当遇到更极端歪拍、弯曲页或大规模本地化降本需求时，可按以下方向平滑扩展：

## 1. 极端拍歪与弯曲纸页展平
- **DocAligner** (`https://github.com/DocsaidLab/DocAligner`)：支持 ONNX 推理的文档四角定位与透视矫正，可替换 `fetch_and_prep.py` 的 `_smart_crop_desk`。
- **PaddleOCR** (`https://github.com/PaddlePaddle/PaddleOCR`)：提供 `use_doc_orientation_classify`（0°/90°/180°/270° 自动旋正）与 `use_doc_unwarping`（`UVDoc` 曲面纸张展平），适合整本厚讲义中缝弯曲照片。
- **LightGlue / XFeat** (`https://github.com/cvg/LightGlue`、`https://github.com/verlab/accelerated_features`)：深度局部特征点匹配，当学生只拍半页、透视极强导致 OpenCV SIFT 配准内点不足时，可替换 `_match_template` 实现残缺页精准对齐。

## 2. 题干剥离与复杂手写解析
- **mathagent** (`https://github.com/liwangcc/mathagent`)：高中数学 AI 批阅工作台，借鉴其「空白模板差分裁剪手写笔迹」思路减少大模型幻觉。
- **DocLayout-YOLO** (`https://github.com/opendatalab/DocLayout-YOLO`)：无空白讲义模板时的文档版面自动分块。
- **Qwen3-VL** (`https://github.com/QwenLM/Qwen3-VL`)：开源视觉与坐标定位主力模型，可作为云端高价模型之外的双评仲裁或低成本初筛层。

## 3. 阅卷质控与桌面端 GUI Agent 参考
- **AI-Marker-Suite** (`https://github.com/five-plus-one/AI-Marker-Suite`)：借鉴其「试改校准 + 双评仲裁 + 历史导出」质控机制。
- **zhupiAI** (`https://github.com/Qnh233/zhupiAI`)：参考其客观题分级分流与学情统计图表输出。
- **UI-TARS-desktop** (`https://github.com/bytedance/UI-TARS-desktop`)：若后续爱问云桌面客户端大改版导致固定比例坐标失效，可作为纯视觉桌面 GUI Agent 兜底参考。
