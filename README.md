# Creator Intelligence Core

同一套本地引擎有两种入口。自己操作可用下方的 **Web 工作台**；让 Agent 操作则安装 **creator-intelligence Skill**，不需要启动工作台。两者都支持单独保存 B 站视频、视频研究、知识检索、文稿和小说口播、原声片段导出。Skill 还支持两种直接用本地视频的剪辑：**新闻、科技与财经简讯**按逐句旁白配画面，**AMV 混剪**按音乐节奏切镜头。两种都无需先做研究。

## 作为 Skill 使用

从此仓库获取包含简讯和 AMV 的便携版：安装 Python 3.12 或 3.13，在 PowerShell 运行：

```powershell
git clone https://github.com/knma78/creator-intelligence-core.git
cd creator-intelligence-core
python tools/build_creator_skill.py --output dist/creator-intelligence-briefing.zip
```

已有源码时只需要在仓库根目录执行最后一行。打包使用 Python 标准库，无需安装模型或启动服务；运行时依赖按下表选择。

需要可执行本机 Python 的 Agent。拿到当前版本打包的 `creator-intelligence.zip` 或 `creator-intelligence-briefing.zip` 后，解压到宿主的技能目录。例如 Codex 的用户目录结构为 `.codex/skills/creator-intelligence/SKILL.md`，同级应有 `agents/` 和 `scripts/core/`。重新加载技能或新开会话；没有本机执行权限的聊天客户端无法直接运行。不要只复制仓库里的 `SKILL.md` 或 `skills/creator-intelligence/`，该源码入口依赖本仓库，分发包才包含引擎。

安装 Python 3.12 / 3.13，建议在自己的项目里创建虚拟环境 `python -m venv .venv`。用该环境的 Python 调用 Skill；下面是 PowerShell 示例（按实际解压位置调整）。自检本身不下载模型。

```powershell
$creatorSkill = Join-Path $env:USERPROFILE '.codex\skills\creator-intelligence'
.\.venv\Scripts\python.exe -I -B "$creatorSkill\scripts\creator.py" doctor
```

只安装要用的部分：用虚拟环境的 `python -m pip install -r` 加上对应文件路径。下表路径相对于解压后的 `creator-intelligence/scripts/core/`。

| 任务 | 安装文件 | 其他要求 |
| --- | --- | --- |
| 仅下载 B 站视频 | `requirements/media.txt` | FFmpeg 用于合并音视频；不安装 Whisper |
| 研究单条视频、UP 主、创建和检索索引 | `requirements.txt` | 无字幕时需要 FFmpeg、Whisper 及模型；已有本地 SRT 可直接指定 |
| 文稿、小说口播、原声剪辑 | `requirements/video.txt` | MP4 要求 FFmpeg、FFprobe 和中文字体；文稿与小说另需可用配音 |
| 每日 / 每周简讯（Skill） | 离线只用 Python 标准库 | 完整 FFmpeg（含 libass）、FFprobe、中文字体；自备逐句录音或 Windows 本地中文语音 |
| AMV 混剪、复核（Skill） | `requirements/amv.txt`（NumPy） | 完整 FFmpeg（libx264、AAC）及 FFprobe；不需要 Whisper、配音、剪辑软件或显卡 |

例如告诉 Agent：

- “用 $creator-intelligence 把这个 BV 号的视频以最高 1080P 保存到我指定的素材文件夹，只下载，不分析。”
- “用 $creator-intelligence 研究这个 UP 主的 5 条视频，比较开场方式，附报告依据。”
- “用 $creator-intelligence 把这份小说正文预览成竖屏分镜，先不要生成视频。”
- “用 $creator-intelligence 把这个素材目录按这首配乐混剪成竖屏，先出剪辑单，确认后再渲染。” 见[混剪参数和复核流程](skills/creator-intelligence/references/amv.md)。
- “用 $creator-intelligence 把核过来源的这期科技周报和本地演示视频剪成简讯。先告诉我每条缺几秒画面、哪些是替代镜头。” 见[简讯清单与选片规则](skills/creator-intelligence/references/briefing.md)。

**从源码试用简讯**：按上面的清单示例准备 `edition.json` 和本地素材，在仓库根目录执行：

```powershell
python -I -B skills/creator-intelligence/scripts/creator.py --workspace .\work briefing plan .\edition.json
# 核对事实来源、使用权限、缺片和替代画面后再运行
python -I -B skills/creator-intelligence/scripts/creator.py --workspace .\work briefing render .\edition.json
```

`plan` 只排时间轴，不下载、不配音。未提供录音时为估时。`render` 按实测配音时长剪辑，缺片或来源未核对会返回阻断原因。输出 720p / 30 fps 的 MP4、单行字幕、抽帧和检查报告。工具不会自动搜新闻、核实事实或发布，交付前请完整看一遍。

默认数据目录为当前任务目录下的 `.creator-intelligence/`，可以通过全局参数 `--workspace` 固定；与桌面工作台的知识库、任务、密钥和登录状态分开。原片只写指定目录。Skill 默认匿名、用本地规则分析和本地语音；在线配音需明确允许。更多命令见 [Skill 说明](skills/creator-intelligence/SKILL.md)。

**从源码打包**：在仓库根目录运行 `python tools/build_creator_skill.py`，分发生成的 `dist/creator-intelligence.zip`，不要分享整个工作区。已存在的包不会被覆盖；再次打包请指定新路径，如 `--output dist/creator-intelligence-v2.zip`。包内是实际依赖的项目源码和安装清单，含 AMV 运行脚本、模板和许可证，不含研究数据、模型、第三方二进制或用户配置。源码也可直接运行 `python -I -B skills/creator-intelligence/scripts/creator.py doctor`。

## 只做视频：最小安装

用自己的文稿即可开始，不必先抓取视频、下载模型、配置 API Key 或安装剪辑软件。

1. 安装 Python 3.12 或 3.13、完整的 FFmpeg（含 FFprobe），把两个可执行文件所在的目录加入 PATH。用 `ffmpeg -version`、`ffprobe -version` 分别检查。建议完整构建，带 libx264、AAC、libmp3lame、subtitles/libass、loudnorm、overlay、boxblur，系统有中文字体。无需独显。
2. 在项目根目录打开 PowerShell，执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/video.txt
.\.venv\Scripts\python.exe web_ui.py --open
```

[视频最小依赖](requirements/video.txt)只有 Pillow（小说背景与封面校验）。只截取已有研究视频可跳过第二行。macOS / Linux 使用 `python3` 创建环境，后续解释器换成 `.venv/bin/python`。

| 生产方式 | 还需要什么 |
| --- | --- |
| 文稿成片 / 小说口播 | 至少 20 个字的正文和可用配音。Windows 已有中文 SAPI 语音可离线使用，字幕按时长估算，需复核同步。没有本地语音时，运行 `.\.venv\Scripts\python.exe -m pip install edge-tts` 并重启；它会联网发送配音文本，安装后优先使用。 |
| 截取研究视频 | 已有分析结果、本地原片、时间轴字幕。沿用原声，不需要 TTS 或 Whisper。仅安装视频依赖不含抓取和研究功能。 |

进入「视频生产」，保留「直接导出 MP4 · FFmpeg」。完成后点结果中的 MP4，发布前完整观看。需要精剪时，才选择「MP4 ＋ CapCut 草稿」并按[草稿指南](docs/capcut_workflow.md)配置独立环境；也可以将 MP4 自行导入其他剪辑软件。

精简安装默认使用 PATH 和系统环境变量；要读取项目 `.env` 中的路径，另装 `python-dotenv`。详见[视频生产说明](docs/video_production.md)。

## 需要下载、转录与研究

建议使用 Python 3.12 或 3.13。在项目根目录打开终端，使用独立虚拟环境。**不需要 API Key、GPU 或平台账号即可启动**。

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe web_ui.py --open
```

macOS / Linux：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python web_ui.py --open
```

以后只需运行最后一行。工作台只监听本机，默认端口 7860；端口被占用时以程序显示的地址为准。文档中的 `python` 指这个虚拟环境的解释器。

**想先看效果？** 打开「视频生产 → 文稿成片」，粘贴至少 20 个字的旁白，点击预览。这个步骤不需要下载模型、生成视频或接入 AI。

## 我要做什么？

| 入口 | 操作 | 结果 |
| --- | --- | --- |
| 内容研究 | 输入公开链接、BV 号、本地视频或 UP 主页，点「开始分析」 | 字幕与分析报告在 `output/`。有样本后可在「研究报告」里提问 |
| B站视频下载 | 选择画质上限和已有文件夹，点「开始下载」 | 只保存视频。独立队列，不执行转录，不改变学习进度 |
| 知识库 | 分析完成后点「快速更新索引」，再打开「检索」 | 本地关键词搜索。进阶功能包括能力缺口和规则复核 |
| 视频生产 | 选择文稿成片、已有小说口播或研究视频截取 | 先预览再制作。口播需自备正文；文稿配图主要使用静帧 |
| 任务管理 | 查看任务记录、进度与输出；展开「数据保护」 | 备份、校验、隔离恢复演练和可撤销清理 |

首次研究建议从一条带字幕的公开视频开始。能取得字幕时优先用字幕；需要转录时，首次运行 Whisper 可能联网下载模型，耗时取决于网络和设备。没有配置 AI 时，基础分析和研究报告使用本地规则。

## 按需安装

**只选自己需要的功能。** 用 `python -m pip install -r 文件名` 安装，完成后重启工作台。

| 文件名 | 用途 |
| --- | --- |
| `requirements/video.txt` | 只用视频生产，依赖与外部工具见上方最小安装 |
| `requirements.txt` | 默认安装：工作台、下载、Whisper 转录、基础研究、词法索引、文稿预览 |
| `requirements/download.txt` | 只需 B 站下载时用它替换默认安装，不带 Whisper |
| `requirements/acquisition.txt` | 增加多平台采集、YouTube 扩展、浏览器登录与 Windows 播放采集。研究无字幕视频还需默认安装 |
| `requirements/research-ml.txt` | 增强分析、OCR、OpenCLIP、DuckDB、向量检索与完整知识库更新。模型权重另计 |
| `requirements/gpu-windows.txt` | 需要时补装 Windows NVIDIA 转录运行库，不等同于 GPU 版 PyTorch |
| `requirements/full.txt` | 旧版全量安装组合，包含高级研究、采集和适用的 GPU 运行库 |

默认研究安装已包含视频最小依赖，不含外部 FFmpeg、配音服务、CapCut、浏览器自动化或大型视觉模型。

## 访问与数据

- 公开内容默认匿名访问。如遇登录限制，展开「平台登录与播放采集」，自行验证后勾选「本次使用已保存登录」。平台权限、可用画质及接口限制仍然适用。
- 可选：参考 `.env.example` 新建本机 `.env` 配置 AI 或模型路径，不要覆盖已有配置。配置外部模型或在线配音后，相应内容会发送到服务商，可能计费。
- 研究输出、进度和索引分布在 `output/`、`state/`、`cache/`。请先用「任务管理 → 数据保护」核对备份范围，勿直接清空目录。不要上传密钥、Cookie、登录状态、日志、知识库、下载素材或作品。
- 本版不再提供独立写小说、英文审稿、自动发现创作者和抓取决策。原有文稿可直接导入口播，旧产物不会随升级删除。

## 继续阅读

[公开源码与本地数据边界](docs/publication_boundary.md) · [混剪与复核](skills/creator-intelligence/references/amv.md)

[命令行与批量研究](docs/research_usage.md) · [规则与证据](docs/creator_knowledge_schema.md) · [数据保护](docs/data_protection.md) · [架构与模块边界](docs/domain_architecture.md)

## License

本项目自有代码使用 [Apache License 2.0](LICENSE)。第三方组件及其许可证见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
