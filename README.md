# ldc1.0

本地大模型驱动的桌面 Agent：每日自动收录 GitHub 高星项目并生成中文日报，同时可以直接操作你的 Windows 电脑完成日常任务。

## 功能

- **GitHub 高星日报**：Trending + Search API 采集，本地大模型生成中文分析，每天 09:00 自动执行，结果可查看、可导出 Markdown
- **接管电脑**：模型可直接操作鼠标键盘、执行 PowerShell、读写文件，全程留痕、可随时中断
- **本地生图**：内置 ComfyUI 接入（SDXL-Turbo），一句话生成真实图片，成品统一保存到 `E:\ziwokongjian`
- **知识检索与自学习**：踩过的坑、项目结论沉淀为知识库，下次自动复用
- **MCP 工具生态**：支持接入 filesystem / memory / thinking / github 等 MCP 服务，工具数可扩展
- **完全本地**：模型推理在本机完成，不依赖云端 API

## 技术栈

| 层 | 技术 |
|---|---|
| 桌面壳 | Electron 45 |
| 前端 | 原生 HTML/CSS/JS |
| 后端 | Python 3（内置精简运行时） |
| 数据库 | SQLite |
| 本地模型 | Ollama / llama.cpp / Strata（OpenAI 兼容） |
| 生图 | ComfyUI + SDXL-Turbo |

## 运行

开发模式：

```bash
npm install
npm start
```

打包免安装版：

```bash
npm run dist
```

产物位于 `dist/ldc1.0-1.0.0-portable.exe`，双击即用，数据保存在 exe 同目录的 `StarRadarData` 文件夹。

## 配置

首次启动后在「设置」页填写：

- **模型服务**：本地 Ollama（默认 `http://127.0.0.1:11434`）或任意 OpenAI 兼容服务
- **GitHub Token**：用于高星项目采集（仅需 `repo` 读权限）

## 目录结构

```
electron/    桌面主进程
ui/          前端界面
backend/     Python 后端（采集、Agent、工具、生图）
build/       打包资源（图标、内置运行时）
```
