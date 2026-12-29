# one-sec

[English](./README.md) | **简体中文**

灵感来自 Cesar Kuriyama 的经典 TED 演讲 [《One second every day（每日一秒）》](https://www.ted.com/talks/cesar_kuriyama_one_second_every_day)（[YouTube](https://www.youtube.com/watch?v=7uN4I1wEOXE)），`one-sec` 是一个本地优先、无订阅费的视频日记工具。你的原始素材与成片 100% 留在自己的 Mac 和 iCloud Drive 里，由 Gemini 自动挑出每天的高光片段（结合短片快速通道与缩略图拼图，节省 >90% Token），并自动渲染 16:9 的月度与年度合集直达手机观看。

## 如何上手

### 工作流

```text
iPhone（平时随手丢视频） ──▶ iCloud Drive/one-sec/inbox/
                                       │
                             在 Mac 运行 ./run.sh
                                       │
iPhone「文件」App（随时看） ◀── iCloud Drive/one-sec/reels/
                                ├── 2026.mp4      （年度 YTD）
                                └── 2026-12.mp4   （月度合集）
```

### 快速开始（环境准备）

- [uv](https://docs.astral.sh/uv/)（自动管理 Python 3.11+ 环境）
- `ffmpeg` 与 `ffprobe`（macOS 可运行 `brew install ffmpeg`）
- 一个 Google [Gemini API Key](https://aistudio.google.com/apikey)

### 安装与配置

```bash
git clone https://github.com/willyii/one-sec.git
cd one-sec
uv sync

cp .env.example .env
# 编辑 .env，填入 GEMINI_API_KEY=...
```

创建一次 iCloud Drive 收件箱目录：

```bash
mkdir -p "$HOME/Library/Mobile Documents/com~apple~CloudDocs/one-sec/inbox"
```

### 一键运行

平时在 iPhone 上把视频存到 **文件 → iCloud 云盘 → `one-sec` → `inbox`**，想生成合集时在 Mac 上直接跑：

```bash
./run.sh
```

`./run.sh` 会自动执行 `uv run one-sec build --sync --deliver --adaptive`：同步新视频、由 AI 按 `1.5s–3.0s` 自适应时长为新日期挑出高光片段、并只重建有变化的 `YYYY-MM.mp4` 和 `YYYY.mp4` 输出到 **iCloud 云盘 → `one-sec` → `reels`**。没有变化的旧月份会自动跳过。

> 如果不用 iCloud，只想直接处理本地文件夹，也可以直接跑：`uv run one-sec build ./你的视频目录 --out output/reel.mp4`。

## 常用自定义选项

所有参数都可以直接跟在 `./run.sh` 后面（或在 `.env` 里设为永久默认）：

| 需求 | 用法示例 |
| :--- | :--- |
| **改用固定时长（如 1 秒或 2 秒）** | `uv run one-sec build --sync --deliver --clip-duration 2.0` *（或 `1.0`）* |
| **调整自适应时长区间（默认 `1.5s–3.0s`）** | `./run.sh --min-duration 1.5 --max-duration 3.0` *（搭配 `--mode video` 对画面动作与声音节奏更准）* |
| **让 AI 自动写一句日记备注** | `./run.sh --ai-note` |
| **自己从手机写备注** | 在视频旁边放同名 `<视频名>.txt` *（优先级永远高于 `--ai-note`）* |
| **手动微调某一天并防覆盖** | 直接编辑 `manifest.json` 并将该天的 `"locked"` 设为 `true` |
| **清空本地状态从头重跑** | `./reset.sh` *（加 `--all` 可一并清空已交付成片；绝不碰 `.env` 和 iCloud `inbox/` 原视频）* |

## 进阶参考

<details>
<summary><strong>为什么做 <code>one-sec</code>？（设计亮点）</strong></summary>

- **本地优先，无订阅锁定**：所有原始素材和成片都留在你的 Mac 和 iCloud Drive 里；每一天的剪辑决策都记录在可读可改的 `manifest.json` 中，随时微调或锁定。
- **极省 Token 的 AI 选片**：短单视频日期自动走零 Token 快速通道；较长或多段素材采用带时间戳的缩略图拼图（节省 >90% Gemini Token），自动选出最佳片段、时长和避开人脸的日期角标位置。
- **电影感 16:9 渲染**：自动将竖屏和横屏手机视频统一成 `1920x1080` 30fps MP4，竖屏带模糊背景填充，叠加日期/备注文字，并对环境音做响度均衡与平滑淡入淡出。
- **增量月度 + 年度交付**：月度（`YYYY-MM.mp4`）与年度（`YYYY.mp4`）合集共享按天片段缓存，未变化的周期自动跳过，不重复转码也不重复上传。

</details>

<details>
<summary><strong>1-Tap iOS 快捷指令配置（可选）</strong></summary>

在 iPhone 自带的 **快捷指令** App 中新建一个快捷指令（开启「在共享表单中显示」并勾选 *媒体*），即可一键保留拍摄日期并可选填写备注：

1. **接收**来自共享表单的*媒体*输入（若放桌面点击，可改为**选择照片**）。
2. **获取照片媒体的详细信息** → 选择*快捷指令输入*的**创建日期**。
3. **格式化日期** → 自定义格式 `yyyy-MM-dd_HHmmss`（防止系统导出时丢失原始时间戳）。
4. **存储文件** → 将*快捷指令输入*存到 `iCloud Drive/one-sec/inbox/`，**子路径**填 `<格式化后的日期>.<文件扩展名>`（关闭「询问存储位置」）。
5. *（可选备注）* **要求输入**（文本）→ **如果** *提供的输入* 有任何值 → **存储文件**到 `iCloud Drive/one-sec/inbox/`，**子路径**填 `<格式化后的日期>.txt`。

</details>

<details>
<summary><strong>分步 CLI 命令</strong></summary>

每个阶段也可以单独调用：

```bash
uv run one-sec sync --check          # 检查 iCloud 目录及未落盘的 .icloud 占位符
uv run one-sec sync --dry-run        # 预览将要同步的新视频
uv run one-sec sync                  # 从 iCloud 同步新视频到 media/inbox
uv run one-sec scan ./media/inbox    # 扫描视频与 <stem>.txt 备注写入 manifest.json
uv run one-sec select --ai-note      # AI 选片（--mode auto|contact-sheet|video）
uv run one-sec render --from 2026-12-01 --to 2026-12-31 --out output/dec.mp4
uv run one-sec deliver --dry-run     # 预览哪些月度/年度视频需要更新
uv run one-sec deliver               # 渲染并交付有变化的 YYYY-MM.mp4 和 YYYY.mp4
```

</details>

<details>
<summary><strong>环境变量说明（<code>.env</code>）</strong></summary>

完整模板见 [`.env.example`](./.env.example)：

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | *（AI 选片必填）* | Google Gemini API Key |
| `ONE_SEC_MODEL` | `gemini-2.5-flash` | 使用的 Gemini 模型 |
| `ONE_SEC_FONT` | *（自动匹配系统中英文字体）* | 自定义字幕 `.ttf`/`.ttc` 字体路径 |
| `ONE_SEC_CLIP_DURATION` | `1.0` | 固定片段时长（`0.5`–`5.0` 秒） |
| `ONE_SEC_MIN_DURATION` / `ONE_SEC_MAX_DURATION` | `1.5` / `3.0` | `--adaptive` 模式的时长区间 |
| `ONE_SEC_SHORT_THRESHOLD_SEC` | *自动动态缩放* | 零 Token 快速通道阈值（设 `0` 可关闭） |
| `ONE_SEC_SYNC_DIR` | `~/Library/Mobile Documents/.../one-sec/inbox` | 手机同步收件箱目录 |
| `ONE_SEC_INBOX_DIR` | `media/inbox` | 本地视频暂存目录 |
| `ONE_SEC_REELS_DIR` | `~/Library/Mobile Documents/.../one-sec/reels` | 月度与年度成片交付目录 |

</details>

<details>
<summary><strong>可选：macOS <code>launchd</code> 定时运行</strong></summary>

`one-sec` 默认推荐按需手动运行 `./run.sh`。如果你想定时自动执行，可以在 `~/Library/LaunchAgents/com.one-sec.sync.plist` 中配置 `StartCalendarInterval`，将 `ProgramArguments` 指向本仓库的 `run.sh`（或 `uv run one-sec sync`），再执行：

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.one-sec.sync.plist
```

并发执行会由 `.one-sec.lock` 自动保护，不会损坏 `manifest.json`。

</details>

## 开发与测试

```bash
uv run pytest -v
```

本项目采用 RFC 驱动开发，所有设计文档见 [`rfcs/README.md`](./rfcs/README.md)，协作规范见 [`AGENTS.md`](./AGENTS.md)。

## 开源协议

本项目采用 [MIT + No Capture License (MITNC-1.1)](./LICENSE)（`LicenseRef-MITNC-1.1`）。
