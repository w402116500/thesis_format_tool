# Phase111 Workflow

Phase111 是当前推荐的主流程。它把论文内容先整理为 normalized Markdown package，再由程序侧 renderer 按参考模板生成 DOCX。AI 参与结构判断和诊断，不直接写 Word 文件。

## 处理链路

1. 准备任务目录，复制源论文和参考模板。
2. 抽取源论文的段落、标题、图片、表格、公式、引用和参考文献。
3. 抽取参考模板画像，记录封面、摘要、目录、正文、标题、图题、表题、三线表、公式、参考文献和分节策略。
4. 生成 normalized Markdown package，并写入对象索引、结构索引和内容锁报告。
5. renderer 根据模板画像写出 `formatted.docx`。
6. Word field refresher 刷新目录、交叉引用和页码域，并按配置导出 `formatted.pdf`。
7. structural QA 和 visual QA 生成 gate 报告。
8. repair loop 只修复格式和结构策略，不改写论文语义内容。

## AI 使用边界

- AI 应模仿参考论文的结构和标题层级，而不是依赖固定标题规则。
- AI 输出必须经过 package validation、content lock 和 structural QA。
- 图片、图题、表格、表题、公式和参考文献均通过索引和渲染器落地，不能只靠 Markdown 文本猜测。
- 模板封面和页眉中的示例文本会作为 forbidden pattern 检查，防止泄漏到最终论文。

## PDF 导出

PDF 导出只转换已经生成的 `formatted.docx`。默认优先 Word COM，以获得最接近本机 Word 的排版结果；`docx2pdf` 和 LibreOffice 仅作为降级能力保留。

## 常见失败点

- 未安装 Word 或 Word COM 不可用时，目录刷新和 PDF 导出可能失败。
- 未配置 AI provider 时，系统会进入 deterministic fallback，结果可用但需要更严格人工复核。
- 参考模板没有稳定标题样式或目录域时，目录层级可能需要人工确认模板本身是否正确。
