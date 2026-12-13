# 本地音乐混剪与复核

仅在用户要求混剪、扫镜头或检查已有视频时使用。以下为 `creator.py --workspace "工作区"` 后的参数，同一项目始终指定同一工作区。只用用户指定且有权使用的本地视频和音乐，不下载、不转录、不调用剪辑软件、不自动发布。缺少输入时询问，不擅自使用研究库或抓取缓存。

## 选择最短路径

- 自检：`doctor` 的 `packages.numpy`、`video_ffmpeg`、`ffprobe` 应为真。混剪只需 Python 3.12/3.13、`requirements/amv.txt` 和标准 FFmpeg（libx264、AAC）/ FFprobe。优先加入 PATH；也可设置 VIDEO_FFMPEG_PATH、FFPROBE_PATH。这里使用 CPU 编码，不需要独显。
- 想要自动粗剪：`amv run --clips "素材目录" --music "配乐.wav" --width 1080 --height 1920 --fps 30`。无需前置命令。输出 `rough.mp4`，读取 `sync-report.json`、`qa.json` 和 `score-report.json`。同步失败时引擎可尝试修正，最多共三轮。
- 只盘点素材：`amv scan --clips "素材目录" --music "配乐.wav"`；查看 `guide.json` 的镜头、乐句和候选重音。扫描遍历子目录；使用专门的素材目录，不要包含工作区。
- 先看计划：`amv plan --clips "素材目录" --music "配乐.wav"`，查看 `edit-list.json` 和节选配乐 `song-edit.wav`，不出视频。需要用户确认时在此停止。确认后 `amv render --job "计划的 job_id"` 另存粗剪。保留原片，勿改剪辑单或音轨；要改选择请重做计划。
- 只检查已有影片：`amv check --video "待检查.mp4"`。如有对应计划或粗剪，可加 `--job "对应 job_id"`，否则只能核查成片本身，不能证明指定动作对齐。不会覆盖影片。

`scan/plan/run` 默认 1920×1080、24 FPS。宽高为正偶数，长边至多 4096，帧率 1–120。要用五段节奏结构才加 `--benchmark`，若剪辑单的 `template_status` 为 `DEGRADED`，说明素材不足以完整套用模板，须告诉用户。音乐可按素材长度截取；报告实际时长。自动选段基于画面变化和音乐重音，不等于理解剧情或辨认人物。

## 有明确镜头意图时

从 `scan` 的 `guide.json` 另存工作副本，复看原片后在 `plan/run` 加 `--guide "副本.json"`。时间均为秒，沿用同一帧率和素材。不要把运动峰值直接说成叙事高潮。

- `shots`：`src` 为目录内相对路径，`in/out` 是原片不重叠区间。可核对动作时刻 `at`、`mood`、`action` 和布尔标记 `face_closeup/breath/ending`。
- `phrases`：原曲顺序区间 `start/end`，指定 `keep` 保留，`optional` 允许跳过，指定 `mood` 需要匹配可用镜头。`cues` 的 `time` 是原曲时间，`kind` 为 `hard` 或 `soft`。无有效落点则换素材或调整标记。

## 复核与交付

任务位于工作区 `output/video_production/amv/beat-…`；用返回的 `job_id` 而非路径。即使自动检查成功也不等于成片获批。看完整视频并听配乐，无法视听时保留待复核状态，不填写虚构证据。查看黑帧、静音、同步及退回原因，阻断项须先修复。

1. 使用原粗剪或检查任务的 `score-targets.json` 中的 `units` 和 `rubric`。另存 `score-evidence.json`，保留散列。只填写实际复核项；已测量的项不重复填。记录 `music/picture/reason`，硬落点填 `heard/seen` 或明确 `missed`；其他项填 `at/rule`，按需填 `follow_up`。扣分项写唯一 `issue` 与 `fix`，亮点按规则提供有序的 `moments`。时间以成片为准。
2. `amv score --job "粗剪或检查的 job_id" --evidence "复核副本.json"`。退出码 3 表示证据不全，2 表示需返工，1 表示执行出错；先读 JSON。复核时继续引用原任务，不传上次评分任务。已锁定的决定可能重放，改剪后必须重新测量。
3. 仅 `passed` 且 `delivered=true` 才有 `mashup.mp4` 供用户验收。制作分上限 90，60–79 交用户判断，80 起可建议发布。用户明确给出发布后反馈才用 `amv audience --job "通过的评分 job_id" --points 8 --reason "用户给出的实际依据"`，分值为 0–10，不代评。
