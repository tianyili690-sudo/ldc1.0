# ldc1.0

<img src="electron/icon.png" width="120" alt="ldc1.0">

本地大模型驱动的桌面 Agent：每日自动收录 GitHub 高星项目并生成中文日报，同时可以直接操作你的 Windows 电脑完成日常任务。

## 功能

- **GitHub 高星日报**：Trending + Search API 采集，本地大模型生成中文分析，每天 09:00 自动执行，结果可查看、可导出 Markdown
- **接管电脑**：模型可直接操作鼠标键盘、执行 PowerShell、读写文件，全程留痕、可随时中断
- **本地生图**：内置 ComfyUI 接入（SDXL-Turbo），一句话生成真实图片，成品统一保存到 `E:\ziwokongjian`
- **知识检索与自学习**：踩过的坑、项目结论沉淀为知识库，下次自动复用
- **MCP 工具生态**：支持接入 filesystem / memory / thinking / github 等 MCP 服务，工具数可扩展
- **工具按需加载**：默认只加载核心工具，需要桌面操作 / 文件命令 / 生图 / 知识检索 / MCP 时由模型自己开启对应分组，首轮响应更快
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

## 安装（推荐）

1. 到 [Releases](https://github.com/tianyili690-sudo/ldc1.0/releases) 下载 `ldc1.0-Setup-1.0.4.exe`，双击安装（可自选目录，自动创建桌面快捷方式）
2. 安装完成后，运行仓库里的 `setup/install-deps.ps1`（右键 → 使用 PowerShell 运行），脚本会自动安装本地模型服务 Ollama 并拉取默认模型
3. 打开 ldc1.0 即可使用

> 也可以下载免安装版 `ldc1.0-1.0.4-portable.exe`，双击直接运行。

本地生图为可选项，需要另行安装 ComfyUI 与 SDXL 模型（体积较大，未随包分发）。

## 运行

开发模式：

```bash
npm install
npm start
```

打包（便携版 + 安装版）：

```bash
npm run dist
```

产物位于 `dist/`：`ldc1.0-1.0.4-portable.exe`、`ldc1.0-Setup-1.0.4.exe`。

## 目录结构

```
electron/    桌面主进程
ui/          前端界面
backend/     Python 后端（采集、Agent、工具、生图）
setup/       依赖安装脚本（Ollama + 默认模型）
build/       打包资源（图标、内置运行时）
```

## 配置

首次启动后在「设置」页填写：

- **模型服务**：本地 Ollama（默认 `http://127.0.0.1:11434`）或任意 OpenAI 兼容服务
- **GitHub Token**：用于高星项目采集（仅需 `repo` 读权限）
