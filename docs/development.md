# Development Guide

本文档面向参与开发和调试的工程师，说明项目结构、核心数据流、测试命令和公开仓库边界。

## 项目结构

- `client/desktop/`：PySide6 桌面客户端，负责文件选择、选项配置、进度日志和结果页展示。
- `tools/app/`：应用服务层，负责创建任务、调度 Phase110/Phase111、登记输出和报告。
- `tools/phase111/`：当前主流程。包含 DOCX 抽取、模板画像、AI Markdown 包生成、渲染、域刷新、结构 QA、视觉 QA 和修复执行。
- `tools/core/`：通用 DOCX/PDF、校验和格式工具。
- `tools/qa/`：语料 QA、GUI 手工 QA 种子和批量回归工具。
- `tools/packaging/`：Windows 打包、release QA 和发布验收脚本。
- `tests/`：pytest 回归测试。

## Phase111 数据流

1. 复制源论文和参考模板到任务目录。
2. 抽取源 DOCX 的段落、图片、表格、公式、引用和 PDF 页面证据。
3. 抽取参考模板画像，包括样式、前置页、目录、图表题、正文、参考文献和分节策略。
4. 生成 normalized Markdown package：
   - `manifest.json`
   - `00-摘要.md` / `00-Abstract.md`
   - `01-*.md` 等章节文件
   - `table_index.json` / `figure_index.json` / `equation_index.json` / `reference_index.json`
   - `content_lock_report.json` / `structure_index.json`
5. renderer 按模板画像写出 `formatted.docx`。
6. field refresher 刷新 Word 域并导出 PDF，优先 Word COM，随后是 `docx2pdf` 和 LibreOffice fallback。
7. structural QA 和 visual QA 生成 gate 报告。
8. 有限 repair loop 只允许修格式策略，不允许改写论文正文语义。

## 常用测试

GUI/service/worker：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_desktop_gui_smoke.py tests\test_desktop_workers.py tests\test_task_service.py -q
```

Phase111/PDF/Word 关键回归：

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests\test_phase111_ai_package_generator.py `
  tests\test_phase111_package.py `
  tests\test_phase111_pipeline.py `
  tests\test_phase111_renderer.py `
  tests\test_phase111_qa.py `
  tests\test_phase111_field_refresher.py `
  tests\test_pdf_preview.py `
  tests\test_rebuild_pdf_gate.py `
  tests\test_word_pdf.py -q
```

全部 Phase111 测试：

```powershell
$files = Get-ChildItem tests -Filter 'test_phase111_*.py' | ForEach-Object { $_.FullName }
.\.venv\Scripts\python.exe -m pytest @files -q
```

语法检查：

```powershell
.\.venv\Scripts\python.exe -m compileall -q client tools tests
```

## 打包与发布验收

Windows 打包：

```powershell
powershell -ExecutionPolicy Bypass -File tools\packaging\build_windows.ps1
```

发布验收脚本位于 `tools/packaging/release_acceptance.py`。发布前应准备 GUI smoke、release QA、Phase110/Phase111 latest-output 和真实语料 QA 证据。真实论文和参考模板只作为本地输入，不进入仓库。

## 公开仓库边界

不要提交：

- `.env`
- `test_thesis/`
- `build/`
- `dist/`
- `tmp/`
- `data/**`
- `.venv/`
- `.venv-package/`
- `task_plan.md`
- `findings.md`
- `progress.md`

这些目录和文件包含本地运行状态、真实样例、构建产物或 agent 工作日志。公开文档中的示例路径应使用 `examples/` 下的通用占位路径。

## 代码约束

- 优先保持 Phase111 主链路，Phase110 作为兼容路线保留。
- AI 不直接写 DOCX；DOCX/PDF 由程序侧 renderer 和 exporter 生成。
- 不允许在修复中改写论文正文、摘要、参考文献内容；需要通过内容锁和 package validation 兜底。
- PDF 高保真导出优先 Word COM；服务化部署时应将 Word 导出隔离为 Windows worker。
