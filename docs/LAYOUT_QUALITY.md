# 版面还原质量对照

本页区分“真实模型归档证据”和“确定性契约测试”，不把 fake OCR 结果当作真实识别质量，也不生成或伪造截图。

## 1. 真实模型归档样本

样本：`results/boundary-real-20261126-docscan-resume/two-page.pdf`，SHA-256 见 `results/boundary-real-20261126-docscan-resume/summary.json:11-19`。该样本由本地 PaddleOCR-VL-1.6 + PP-DocLayoutV2 实际推理，原始结果保存在 `task-a/`。

| 检查项 | 期望 | 归档实测 | 结论 |
|---|---|---|---|
| 页数与顺序 | 2 页，页号 1、2 | `summary.json:181-184` 为 2 页；页面图片哈希不同（`summary.json:333-338`） | 通过 |
| 渲染尺寸 | 每页 1324×1872，160 DPI | `summary.json:196-212` | 通过 |
| 表格结构 | 5 行 × 4 列，单元格可定位 | `summary.json:226-255`，`parse_status=parsed` | 通过 |
| 表格数值 | 11.8、12.5、2.1、6.8、88.2、91.2、93.3 全部出现 | `summary.json:257-267` | 通过 |
| 中文标题 | JSON 与 Markdown 都应保留 | JSON 保留“智能运维周报”（`task-a/result.json:31`）；Markdown 首行却是英文标题（`task-a/result.md:3`），`content-checks.json:33` 也记录 `markdown_contains_header_text=false` | **未通过** |
| 二级标题 | JSON 与 Markdown 顺序一致 | JSON 保留“巡检记录与整改建议”（`task-a/result.json:364`）；Markdown 第 2 页从“一、本周巡检完成情况”开始（`task-a/result.md:20`） | **未通过** |
| 公式 | 真实样本含公式并逐字保留 | 该真实样本不含公式；仅有合成契约测试覆盖 | 未测 |

结论：当前真实链路在“页数、逐页渲染、表格数值”上通过，但官方 Markdown 与 `parsing_res_list` 的中文标题不一致，说明 Markdown 重排链路仍会丢内容。不能据表格通过就宣称整体版面还原通过。

## 2. 确定性契约对照

`tests/test_batch.py::test_batch_preserves_layout_order_formula_and_table` 使用固定 OCR 结果覆盖以下项目：

| 项目 | 断言 |
|---|---|
| 阅读顺序 | `title → formula → table` |
| 公式 | `$E=mc^2$` 逐字保留，且位于表格前 |
| 表格 | 2×2 网格索引为 `[[0, 1], [2, 3]]` |
| 批量等价 | 经批量编排器导出后，上述字段与直接任务输出一致 |

该测试证明编排、落盘和 JSON 序列化不破坏既定版面，不证明模型能正确识别真实公式。

## 3. 已知质量风险

- 长页采用重叠分段，段边界文本可能重复；当前没有跨段去重。
- 跨段表格没有合并逻辑，可能被拆成多个不完整表格。
- Paddle 官方 Markdown 与结构化块顺序存在真实样本差异，需在输出层制定唯一权威顺序或增加一致性校验。
- 公式没有独立的结构化 schema；目前只保证适配器返回的公式文本不被应用改写。
- 复杂合并单元格、倾斜扫描、手写体和低质扫描尚无真实样本验收。

## 4. 复现命令

```bash
.venv/Scripts/python -m pytest -q tests/test_batch.py::test_batch_preserves_layout_order_formula_and_table
.venv/Scripts/python -m pytest -q tests/test_outputs.py tests/test_documents.py tests/test_tasks.py
```

真实模型复跑需要本地 `.venv-real` 与已放置的权重；本轮未下载权重、未重新推理，仅复核现有归档结果。
