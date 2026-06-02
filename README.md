# Thesis Format Tool

本项目是一个本地优先的论文格式化工具。它接收一份待格式化论文 DOCX 和一份格式参考 DOCX，提取参考文档的版式、样式、目录、图表题、参考文献等规则，并生成新的 `formatted.docx`、可选 PDF 和结构化校验报告。

当前推荐路线是 **Phase111 AI-first Markdown 重建**：AI 只参与结构判断、Markdown 包和诊断建议；DOCX/PDF 的实际写入由程序完成，避免模型直接改写论文文件。

## 功能概览

- 参考模板驱动的 DOCX 重建：封面、摘要、目录、正文、图表、公式、参考文献分区处理。
- Phase111 normalized Markdown package：保留源论文内容，使用侧边索引记录表格、图片、公式和参考文献。
- Word 目录/域刷新与 PDF 导出：优先 Word COM，保留 `docx2pdf` 和 LibreOffice 降级能力。
- 结构化 QA：校验包边界、目录层级、对象覆盖、引用/参考文献、内容锁和视觉 gate。
- 桌面 GUI：文件选择、参数设置、实时进度日志、结果证据展示和失败恢复。
- CLI：支持单文件 workflow 检查、Phase110/Phase111 专项流水线和发布验收脚本。

## 环境要求

- Windows 10/11 或 Windows Server
- Python 3.11+
- Microsoft Word（推荐，用于最高保真 PDF 导出和域刷新）
- 可选：LibreOffice（作为 PDF 导出降级）
- 可选：Gemini-compatible API，用于 AI 包生成、封面映射和视觉诊断

安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

配置 AI 环境变量：

```powershell
copy .env.example .env
```

然后按需填写 `.env` 中的 `ZA_GEMINI_*` 或 `CHAT_MODEL_*` 占位值。不要提交真实 `.env`。

## 启动桌面客户端

```powershell
.\.venv\Scripts\python.exe -m client.desktop
```

也可以在 Windows 下双击：

```bat
start_project.bat
```

GUI 默认走 Phase111 主流程。未配置 Gemini 时会自动使用 deterministic fallback，但建议人工重点复核封面映射和视觉结果。

## CLI 示例

使用通用示例路径：

```powershell
.\.venv\Scripts\python.exe -m tools.cli workflow-check --phase111 `
  --template examples\templates\reference.docx `
  --input examples\papers\thesis.docx `
  --output-dir build\phase111-manual-run
```

如果只想使用确定性 fallback：

```powershell
.\.venv\Scripts\python.exe -m tools.cli workflow-check --phase111 `
  --phase111-ai-mode deterministic_fallback `
  --phase111-cover-mapping-mode deterministic_fallback `
  --template examples\templates\reference.docx `
  --input examples\papers\thesis.docx `
  --output-dir build\phase111-fallback-run
```

兼容的 Phase110 模板骨架路线仍保留：

```powershell
.\.venv\Scripts\python.exe -m tools.cli workflow-check --phase110 `
  --template examples\templates\reference.docx `
  --input examples\papers\thesis.docx `
  --output-dir build\phase110-manual-run
```

## 输出文件

每次任务会在输出目录下生成任务子目录，常用文件包括：

- `formatted.docx`：格式化后的 Word 文档
- `formatted.pdf`：可选 PDF 输出
- `latest-output.json`：最近一次输出索引
- `phase111_pipeline_summary.json`：流水线摘要和 gate 状态
- `normalized_md/`：AI-first Markdown 包、manifest、对象索引和内容锁报告
- `render_rounds/round_*/`：每轮渲染、域刷新、结构 QA 和视觉 QA 证据

原论文和参考模板不会被覆盖。

## 隐私与安全边界

- 本项目默认本地处理文件。
- `.env`、真实论文、参考模板、构建产物、诊断包和本地数据库均不应提交。
- AI 只应处理结构化摘要、Markdown 包或诊断输入；程序侧内容锁会阻止摘要/正文/章节边界被错误串改。
- PDF 高保真导出依赖本机 Word COM。若部署为服务器，建议将 Word 导出隔离成单独 Windows worker。

## 开发文档

- [开发说明](docs/development.md)
- [Phase111 流程说明](docs/workflow-phase111.md)
- [Windows 打包与部署](docs/windows-packaging.md)
