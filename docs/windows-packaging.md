# Windows Packaging And Deployment

本项目目前以 Windows 本地客户端为主。原因是最高保真的目录刷新和 PDF 导出依赖 Microsoft Word COM，而 Word COM 只能在 Windows 桌面/服务器环境可靠运行。

## 本地打包

先安装依赖并确认测试通过：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest tests\test_desktop_gui_smoke.py tests\test_desktop_workers.py tests\test_task_service.py -q
```

执行 Windows 打包脚本：

```powershell
powershell -ExecutionPolicy Bypass -File tools\packaging\build_windows.ps1
```

如果需要安装包，可继续使用 Inno Setup 脚本：

```powershell
powershell -ExecutionPolicy Bypass -File tools\packaging\build_installer.ps1
```

## 服务化建议

如果未来改成 Web 端，建议拆成两层：

- Web/API 服务：负责上传、任务状态、日志展示、结果下载和非 Office 处理。
- Windows worker：负责 Word COM 域刷新和 PDF 导出。

Docker 适合承载 Web/API 服务和普通 Python 处理，但不能直接解决 Word COM 问题。Word COM worker 仍应部署在安装了 Microsoft Word 的 Windows 环境中，并限制并发、隔离用户文件和定期清理任务目录。

## 发布前检查

- 不提交 `.env`、真实论文、参考模板、`build/`、`dist/`、`tmp/`、`data/**`。
- 运行 GUI smoke、Phase111 核心回归和 Word/PDF 相关测试。
- 用一份本地真实样例做人工视觉复核，确认目录、标题、正文、图片、表题、公式和参考文献没有串样式。
