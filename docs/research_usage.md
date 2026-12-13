# 研究与命令行参考

安装和首次使用见 [主说明](../README.md)。多平台登录与浏览器采集需另装 `requirements/acquisition.txt`，增强分析与完整知识更新需另装 `requirements/research-ml.txt`。示例中的链接与编号请换成自己的样本。

## 视频分析
```text
输入公开视频链接
  ↓
检查是否存在官方字幕
  ↓
有字幕：只下载字幕 → LLM/本地分析 → 导出
  ↓
无字幕：下载视频 → FFmpeg 提取音频 → Whisper 识别 → LLM/本地分析 → 导出
```

### 抖音 / 小红书

抖音已接入单视频和创作者主页批量流水线，小红书已接入单视频流水线：

```bash
python main.py "抖音公开视频分享链接" --v3 --build-kb
python main.py "https://www.douyin.com/user/<sec_uid>" --up --limit 10
python main.py "小红书视频笔记分享链接" --v3 --build-kb
```

处理结果会缓存到 `cache/videos/DY_<视频ID>` 或 `cache/videos/XHS_<笔记ID>`，重复分析不会重新下载或重复执行 Whisper。

平台限制：

- 支持公开的抖音单视频、抖音创作者主页和小红书视频笔记。
- 小红书纯图文笔记没有音视频流，不能进入 Whisper。
- 默认匿名抓取：公开内容直接尝试，不要求预先登录；即使本机已经保存 Cookie，也不会自动使用。实际遇到登录、权限或人工验证限制后，界面才显示对应提示；超时和限流不等同于需要登录。
- 需要账号访问时，在“平台登录与播放采集”中登录，然后勾选“本次使用已保存登录”重新提交；该选项每次提交成功后恢复关闭。命令行使用 `--use-saved-login` 显式启用保存的会话。登录不代表拥有会员、购买或私密内容的访问权限。
- B站和 YouTube Cookie 保存在 `cache/platform_auth/`，抖音 Cookie 保存在 `cache/douyin/cookies.json`；这些目录不会提交到 Git。
- 抖音匿名单视频使用 yt-dlp；匿名创作者主页通过全新、不含账号 Cookie 的本机浏览器读取网页实际公开的作品列表，再复用 yt-dlp 下载页面提供的媒体。不会读取常用浏览器账号、伪造签名或自动处理验证码；遇到“登录后查看更多”只处理当前公开部分，不宣称作者已学习完毕。需安装采集依赖中的 Playwright，并有 Edge/Chrome 或 Playwright Chromium。显式启用已保存登录后，仍使用原抖音专用适配器。
- 小红书只支持视频笔记，暂不支持创作者主页批量分析。
- 小红书登录可见内容可配置 `XIAOHONGSHU_COOKIES_FROM_BROWSER` 或 `XIAOHONGSHU_COOKIE_FILE`。
- `.env` 中的 Cookie 文件和浏览器读取配置仍可作为兼容回退，但也只在本次显式启用已保存登录时读取；不会因下载失败自动切换到账号模式或自动打开登录窗口。
- YouTube 采集依赖使用 `yt-dlp[default]`，包含与 yt-dlp 匹配的 JS 支持组件；程序自动检测本机 Deno/Node。网络超时与重试有界，频道分页在下载器关闭前读取。组件齐全不代表能绕过平台验证：遇到“确认不是机器人”或“异常流量”，请先在官方页面人工处理；程序不会自动换账号、切换代理或处理验证码。

## 批量研究

支持 B站 UP 主页、YouTube 频道主页和抖音创作者主页批量分析：

```bash
python main.py "https://space.bilibili.com/123456/video" --up --limit 20
```

也可以直接输入 UP 的 mid：

```bash
python main.py 123456 --up --limit 20
```

YouTube 频道可以直接使用 `@频道名` 主页：

```bash
python main.py "https://www.youtube.com/@veritasium" --up --limit 10
```

输出：

```text
output/up_<mid>/
  batch_manifest.json
  up_profile.json
  up_profile.md
```

YouTube 频道输出到 `output/channel_youtube_<频道缓存键>/`，每条视频仍使用统一的 `output/YT_<视频ID>/` 目录。

抖音创作者输出到 `output/creator_douyin_<主页缓存键>/`，每条视频使用统一的 `output/DY_<视频ID>/` 目录。

单个视频仍会分别输出到：

```text
output/<视频ID>/
```

### B站内容作品蒸馏

除按 UP 学习外，也可以把一个或多个 B站视频作为同一内容作品学习。
支持综艺、电影、动漫、纪录片和其他内容，原视频作者信息仍会保留。

Web UI 中选择“内容作品”，填写作品名称和类型，并在输入框中每行粘贴
一个视频链接或 BV 号。多期节目或多集动漫会汇总为同一份作品画像。
B站电影、番剧或综艺的 `bangumi/play/ss...`、`bangumi/media/md...`
季页面也可以直接输入；自动模式会先展开为单集，再按批量数量逐条处理。
媒体下载发生临时断线时会保留 `.part` 文件并自动重试，重新运行同一任务
可继续下载。若网页或客户端通过受保护链路播放，但B站网页接口不向 yt-dlp
返回媒体流，工具不会绕过平台保护；界面会直接显示原因。

命令行也可分析单个作品视频：

```bash
python main.py "https://www.bilibili.com/video/BVxxxx" --content-work --content-category anime --subject-name "作品名" --build-kb
```

输出：

```text
output/content_bilibili_<作品键>/
  content_manifest.json
  content_profile.json
  content_profile.md
```

内容分类规则保存在 `config/ContentTypeRule.json`，后续增加新内容类型或
关键词不需要修改分析管线。知识库会在保留视频和原作者信息的同时记录
作品名称与内容类型。

## 增强分析与索引

开启评论、封面、OCR、标题统计增强分析：

```bash
python main.py "https://www.bilibili.com/video/BVxxxx" --v3
```

批量 UP 分析时开启 V3：

```bash
python main.py "https://space.bilibili.com/123456/video" --up --limit 20 --v3
```

每个视频额外输出：

```text
output/<视频ID>/
  v3.json
  v3.md
  cover.jpg / cover.png
```

V3 包含：

- 评论区抓取与关键词/情绪分析
- 封面下载与基础视觉分析
- 封面 OCR，优先使用 `rapidocr_onnxruntime`，其次尝试 `pytesseract`
- 标题统计
- 本地 RAG 知识库构建与检索

构建知识库：

```bash
python main.py --build-kb
```

分析后顺便构建知识库：

```bash
python main.py "https://space.bilibili.com/123456/video" --up --limit 20 --v3 --build-kb
```

检索知识库：

```bash
python main.py --search "这个UP为什么播放高" --top-k 5
```

知识库位置：

```text
cache/knowledge_base/index.json
```

## 研究报告

V4 支持输入自然语言研究问题，自动读取本地知识库并生成 Markdown 报告。

```bash
python main.py --report "分析这个UP为什么播放高" --top-k 8
```

先重建知识库再生成报告：

```bash
python main.py --report "分析这个UP为什么播放高" --top-k 8 --build-kb
```

也可以直接运行 V4 模块：

```bash
python -m rag.report "分析这个UP为什么播放高" --top-k 8
```

输出：

```text
output/v4_reports/<时间>_<问题>/
  report.md
  report.json
```

报告优先调用配置好的 LLM；如果没有 `LLM_API_KEY`，会使用本地规则基于知识库证据生成兜底报告。

## Advanced Research Stack

高级栈在保留原有回退路径的基础上增加以下能力：

- `yt-dlp`：抓取视频、字幕和 UP 视频列表。
- `faster-whisper`：没有平台字幕时执行本地语音转录。
- `spaCy`：中文分句、实体和文本统计，写入 V3 分析。
- `Sentence Transformers + ChromaDB`：构建持久化语义向量索引，并与原 TF-IDF 结果做混合检索。
- `PySceneDetect + OpenCV`：检测镜头切点、平均镜头时长和视觉节奏，写入 V3 分析。
- `LangGraph`：按词法索引、向量索引、Creator KB、模板和项目报告的顺序编排完整知识库更新。
- `DuckDB`：将每次视频、文本分析和 V3 增强结果写入 `cache/analytics/content_research.duckdb`，供跨视频 SQL 分析。
- `OpenCLIP`：随 V3 对封面生成语义标签和归一化向量，用于相似封面、视觉风格和内容类型分析。
- `librosa`：随 V3 提取 BPM、声音起点密度、静音占比、动态范围和频谱特征。

构建语义向量库：

```bash
python main.py --build-vector-kb
```

只使用语义向量检索：

```bash
python main.py --semantic-search "如何用镜头变化提升解释节奏" --top-k 8
```

普通 `--search` 默认使用混合检索；向量库尚未构建或模型不可用时会自动回退 TF-IDF：

```bash
python main.py --search "人物动机与世界观如何衔接" --top-k 8
```

运行 LangGraph 高级知识库更新：

```bash
python main.py --advanced-kb
```

镜头、spaCy、OpenCLIP 和 librosa 分析随 `--v3` 自动执行。没有本地视频文件、模型或可选依赖时，相应分析会标记为跳过或不可用，不影响其余结果。启用 DuckDB 后，成功的视频分析会写入本地分析仓库。

## Creator Knowledge Base

构建创作者能力知识库、可调用模板库、三级规则知识库和项目总整合报告：

```bash
python main.py --build-creator-kb
python main.py --build-template-library
python main.py --project-report
```

检索创作者能力与模板：

```bash
python main.py --creator-search "怎么设计一个问题式开头" --top-k 8
python main.py --creator-search "转场模板" --top-k 8
python main.py --creator-search "反差信息缺口的观察、模式、效果证据和限制" --top-k 8
```

规则知识库采用三层结构：

- `Observation`：单条视频里检测到的抽象功能信号和时间位置。
- `Pattern`：多个 Observation 的频率、分布和相关性汇总。
- `Rule`：基于 Pattern 形成的条件性创作假设，明确区分观察、推断和系统建议。

规则会分别计算模式置信度、效果置信度和证据质量。播放、点赞和评论只作为结果代理变量；缺少留存、完播或受控对照时，不会写成因果结论。人工复核登记保存在 `rules/rule_reviews.json`，生成流程不会覆盖该文件。

规则匹配只把能力加入按层级分类的候选池，不会强制调用。系统在同一层级内选择 Primary/Secondary Ability，再跨层组合为 Capability Plan。功能解释置信度与模式存在、因果效果分别记录；Agent 发现的新模式只能写入 Candidate Knowledge，不能直接修改 Validated Knowledge。

```bash
python main.py --capability-plan "存在反差和冲突，需要历史叙事与观点闭环"
```

完整字段和生命周期说明见 [`docs/creator_knowledge_schema.md`](creator_knowledge_schema.md)。

公开版不预置创作者名单。需要维护 UP 定位和别名时，先将
`tools/creator_specs.example.json` 复制为下列本地文件（请勿提交）：

```text
tools/creator_specs.json
```

主要输出：

```text
output/creator_knowledge_base/
  manifest.json
  creator_knowledge_base.md / creator_knowledge_base.json
  cross_creator_analysis.md / cross_creator_analysis.json
  creators/<作者>/creator_profile.md / creator_profile.json / style_summary.json
  videos/<视频ID>/video.md / analysis.json / structure.json / keywords.json / summary.json
  templates/template_library.md / template_library.json / template_index.json
  rules/rule_library.md / rule_library.json / rule_index.json
  rules/R-<编号>.md
  rules/observations/<视频ID>.md / observation_library.json
  rules/patterns/P-<规则编号>.md / pattern_library.md / pattern_library.json
  rules/rule_reviews.json
```

### Whisper GPU 安全加速

Windows 安装 `requirements/full.txt` 或单独安装 `requirements/gpu-windows.txt` 后，会同时安装 CTranslate2 所需的 CUDA 12/cuDNN 9 运行库，不需要单独安装完整 CUDA Toolkit。默认配置会：

- 检测 NVIDIA GPU、CUDA DLL、空闲显存和 GPU 占用率。
- 资源充足时使用 `float16` GPU 批量识别；否则自动使用 `int8` CPU。
- GPU 显存不足时依次降低批量大小，仍失败则自动回退 CPU。
- 同一批任务复用模型，并在任务结束后释放模型显存。
- 串行执行 Whisper，避免多个分析任务同时争抢 GPU。
- Web UI 在模型加载和分段尚未产出时显示动态心跳，产出后显示真实音频时间进度、设备和运行时长。

常用配置：

```env
WHISPER_DEVICE=auto
WHISPER_COMPUTE_TYPE=auto
WHISPER_BATCH_SIZE=8
WHISPER_MIN_FREE_VRAM_MB=4096
WHISPER_GPU_MAX_UTILIZATION=60
WHISPER_GPU_FALLBACK=true
WHISPER_RELEASE_AFTER_JOB=true
YOUTUBE_WHISPER_LANGUAGE=auto
DOUYIN_WHISPER_LANGUAGE=zh
```

运行状态可在程序控制台查看，也可以执行：

```bash
python -m processor.whisper --status
```

向量模型默认只读取本地缓存，避免 Hugging Face 网络不可用时长时间重试：

```text
SENTENCE_TRANSFORMER_LOCAL_ONLY=true
```

需要首次联网下载模型时可临时改为 `false`，下载完成后恢复为 `true`。

强制忽略缓存：

```bash
python main.py "https://www.bilibili.com/video/BVxxxx" --overwrite
```

输出位置：

```text
output/<视频ID>/
  video.md
  subtitle.txt
  subtitle.srt
  analysis.json
```

缓存位置：

```text
cache/videos/<视频ID>/        # 视频文件或官方字幕缓存
cache/transcripts/<视频ID>/   # 统一后的 txt/srt/json 字幕缓存
cache/analysis/<视频ID>/      # 分析缓存
cache/comments/<视频ID>/      # 评论缓存
cache/covers/<视频ID>/        # 封面缓存
cache/knowledge_base/         # 本地知识库
```

## 独立模块测试

每个主要模块都带有命令行入口，例如：

```bash
python -m pipeline.acquire "https://www.bilibili.com/video/BVxxxx"
python -m processor.subtitle path/to/subtitle.srt --video-id demo
python -m analyzer.analyze cache/transcripts/demo/subtitle.txt --video-id demo --title demo
python -m exporter.markdown output/demo/analysis.json --video-id demo --title demo
python -m downloader.bilibili_up "https://space.bilibili.com/123456/video" --limit 10
python -m rag.knowledge_base build
python -m rag.knowledge_base search "开头方式"
python -m rag.report "分析这个UP为什么播放高"
```

## 采集契约与资源调度

- 单视频流水线现在会生成正式的访问评估、采集计划、媒体产物和采集结果，
  清单保存在 `cache/acquisitions/<platform>/<video_id>.json`。
- 旧的 `acquire_video()` 接口保持兼容；需要完整状态时使用
  `acquire_video_details()`。
- 网络采集、FFmpeg、Whisper、OpenCLIP、场景检测和音频节奏分析通过统一资源
  租约运行。默认 GPU 只允许一个模型族占用，并在 Whisper/OpenCLIP 切换时释放
  上一个模型族。
- 设计与配置详见
  [`docs/acquisition_and_resource_scheduler.md`](acquisition_and_resource_scheduler.md)。
- B站任务可独立检查账号会员、内容要求、观看资格、官方字幕和媒体流；当观看
  资格通过但没有可下载流时，可由用户明确授权 Windows WASAPI 本地播放采集。
