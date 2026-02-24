# AI 分镜制作项目

一个基于 AI 的自动化分镜制作工具，使用腾讯云 GEM 模型生成图像，使用火山引擎 Seedance 模型生成视频，实现从文本提示词到完整视频的自动化工作流。

## 功能特性

- 🎨 **图像生成**：使用腾讯云 GEM 模型，根据文本提示词生成高质量图像
- 🎬 **视频生成**：使用火山引擎 Seedance 模型，将图像转换为动态视频
- 📐 **分镜板生成**：自动生成16宫格分镜板（固定4×4，共16个锚点）
- ✂️ **智能裁剪**：自动将网格大图裁剪为序列图片
- 🔄 **任务管理**：完整的任务状态跟踪和管理系统
- 📦 **批量处理**：支持批量生成图像和视频
- 🎞️ **视频合并**：自动合并所有序列视频为完整视频

## 项目结构

```
project/
├── gem/                    # 腾讯云 GEM 图像生成模块
│   ├── text2image.py      # 文本生成图像示例
│   └── get_image.py       # 获取图像任务状态示例
├── seedance/              # 火山引擎 Seedance 视频生成模块
│   ├── image2video.py     # 图像生成视频示例
│   └── get_video.py       # 获取视频任务状态示例
├── tools/                 # 核心工具模块
│   ├── cli.py             # 命令行接口
│   └── generation.py      # 生成任务管理器（核心逻辑）
├── outputs/               # 输出文件目录
│   ├── beat-breakdown-{episode}.md     # 节拍拆解文件（固定16个锚点）
│   ├── beat-board-prompt-{episode}.md  # 16宫格分镜板提示词（4×4共16格）
│   └── motion-prompt-{episode}.md     # 动态提示词文件（每个序列1个，共16个）
├── generated/             # 生成结果目录
│   ├── images/            # 生成的图像
│   └── videos/            # 生成的视频
├── script/                # 脚本文件
└── requirements.txt       # Python 依赖

```

## 安装

### 1. 克隆项目

```bash
git clone <repository-url>
cd project
```

### 2. 安装依赖

```bash
pip install -r requirements.txt
```

### 3. 配置环境变量

在运行项目前，需要设置以下环境变量：

```bash
# 腾讯云凭证（用于 GEM 图像生成）
export TENCENTCLOUD_SECRET_ID="your_secret_id"
export TENCENTCLOUD_SECRET_KEY="your_secret_key"

# 火山引擎 API Key（用于 Seedance 视频生成）
export ARK_API_KEY="your_ark_api_key"
```

**注意**：如果未设置环境变量，代码会使用默认的测试凭证（不推荐用于生产环境）。

## 使用方法

### 准备工作

1. **准备提示词文件**

   在 `outputs/` 目录下创建以下文件（通常由AI Agent自动生成）：

   - `beat-breakdown-{episode}.md`：节拍拆解文件
     - 固定16个锚点，完整拆解剧本的所有剧情
     - 每个锚点包含位置、剧情描述、叙事功能、视觉要点
   
   - `beat-board-prompt-{episode}.md`：16宫格分镜板提示词文件
     - 为16个锚点生成视觉提示词，固定4×4共16格
     ```markdown
     ### 格子1（第1行第1列）- 锚点1：场景名称
     
     **提示词**：
     详细的图像生成提示词
     
     ### 格子2（第1行第2列）- 锚点2：场景名称
     
     **提示词**：
     详细的图像生成提示词
     ...
     ```

   - `motion-prompt-{episode}.md`：动态提示词文件
     - 每个序列1个动态提示词（16个序列共16个动态提示词）
     - 用于首帧生视频
     ```markdown
     ### 序列1：序列名称
     
     #### 视频1（序列1）
     **动态提示词**：
     视频过渡的动态描述
     
     **视频时长（秒）**：5
     ...
     ```

### 命令行工具

项目提供了命令行工具 `tools/cli.py` 来执行各种操作：

#### 1. 生成分镜板（网格大图）

```bash
python tools/cli.py generate-beatboard <episode> [run_id]
```

示例：
```bash
python tools/cli.py generate-beatboard ep1
```

这会根据 `outputs/beat-board-prompt-ep1.md` 中的提示词生成网格大图。

#### 2. 裁剪网格图片为序列图片

```bash
python tools/cli.py crop-and-upload <episode> [run_id]
```

示例：
```bash
python tools/cli.py crop-and-upload ep1
```

这会将16宫格大图裁剪为多个序列图片（每个小宫格保持9:16比例），并准备用于视频生成。
注意：此命令只是裁剪，不涉及上传。命令名中的"upload"是历史遗留。

#### 3. 生成视频

```bash
python tools/cli.py generate-video <episode> [sequence_num] [run_id]
```

示例：
```bash
# 生成所有序列的视频（首帧生视频）
python tools/cli.py generate-video ep1

# 生成指定序列的视频（首帧生视频）
python tools/cli.py generate-video ep1 1
```

**注意**：现在使用首帧生视频方式，每个序列图片生成1个视频（使用该序列的图片作为首帧）。16个序列会生成16个视频，视频命名格式为 `{episode}_seq{sequence_num}.mp4`（例如：`ep1_seq1.mp4`）。

#### 4. 检查任务状态

```bash
python tools/cli.py status <episode> [run_id]
```

示例：
```bash
python tools/cli.py status ep1
```

#### 5. 查询单个任务状态

```bash
# 查询图像任务
python tools/cli.py poll image <task_id>

# 查询视频任务
python tools/cli.py poll video <task_id>
```

#### 6. 下载视频

```bash
python tools/cli.py download-videos <episode> [run_id]
```

示例：
```bash
python tools/cli.py download-videos ep1
```

#### 7. 合并视频

合并时默认会**重新编码**并开启 **0.5 秒交叉淡化**，交界处无跳变、切换顺滑。可用 `--crossfade 0` 关闭淡化改为硬切。

```bash
python tools/cli.py concat-videos <episode> [run_id] [--crossfade 秒数]
```

示例：
```bash
python tools/cli.py concat-videos ep1                    # 默认 0.5 秒交叉淡化，顺滑切换
python tools/cli.py concat-videos ep1 --crossfade 1      # 改为 1 秒淡化
python tools/cli.py concat-videos ep1 --crossfade 0       # 关闭淡化，硬切（仅重新编码）
```

使用 ffmpeg 将所有视频合成为一个完整视频。

### 完整工作流示例

```bash
# 1. 生成分镜板（固定16宫格 4×4 布局）
python tools/cli.py generate-beatboard ep1

# 2. 等待图像生成完成，然后裁剪为序列图片（16个序列图片）
python tools/cli.py crop-and-upload ep1

# 3. 生成所有视频（16个序列生成16个视频，使用首帧生视频方式）
python tools/cli.py generate-video ep1

# 4. 等待视频生成完成，然后下载（视频命名：ep1_seq1.mp4, ep1_seq2.mp4, ...）
python tools/cli.py download-videos ep1

# 5. 合并所有视频为完整视频（ep1_complete.mp4）
python tools/cli.py concat-videos ep1
```

**工作流说明**：
- 锚点数量：固定16个，网格布局固定4×4（16宫格）
- 序列图片：每个锚点对应1张序列图片，共16张（seq1.png到seq16.png）
- 视频生成：每个序列图片生成1个视频，共16个视频（ep1_seq1.mp4到ep1_seq16.mp4）
- 视频合并：16个视频按顺序合并为1个完整视频（ep1_complete.mp4）

## 输出文件结构

生成的文件会保存在 `generated/` 目录下：

```
generated/
├── images/
│   └── {episode}_{run_id}/
│       ├── beatboard/          # 网格大图（固定 beatboard_4x4.png）
│       └── sequence/            # 序列图片（从网格裁剪，seq1.png到seq16.png）
└── videos/
    └── videos_{episode}_{run_id}/
        ├── {episode}_seq1.mp4   # 序列1的视频
        ├── {episode}_seq2.mp4   # 序列2的视频
        ├── ...
        ├── {episode}_seq16.mp4  # 序列16的视频
        └── {episode}_complete.mp4  # 合并后的完整视频
```

状态文件保存在项目根目录：
- `generation-status-{episode}-{run_id}.json`：任务状态跟踪文件

## 技术栈

- **Python 3.x**
- **腾讯云 SDK**：用于 GEM 图像生成
- **火山引擎 SDK**：用于 Seedance 视频生成
- **Pillow**：图像处理
- **ffmpeg**：视频合并（需要系统安装）

## 依赖说明

主要依赖包：

- `requests`：HTTP 请求
- `Pillow`：图像处理
- `tencentcloud-sdk-python`：腾讯云 SDK
- `cos-python-sdk-v5`：腾讯云 COS SDK（可选）
- `volcengine-python-sdk[ark]`：火山引擎 SDK

详细依赖列表请查看 `requirements.txt`。

## 注意事项

1. **API 密钥安全**：建议使用环境变量存储 API 密钥，避免硬编码在代码中
2. **任务状态**：每个任务都有唯一的状态文件，通过 `run_id` 区分不同的运行批次
3. **锚点数量**：固定16个锚点，对应16宫格工作流
4. **网格布局**：固定4×4（16宫格），每个小宫格是9:16比例，格子之间无黑边、无缝衔接（否则裁剪后序列图会有黑边）
5. **视频生成方式**：使用首帧生视频方式，每个序列图片生成1个视频。16个序列会生成16个视频，视频命名格式为 `{episode}_seq{sequence_num}.mp4`
6. **视频时长**：视频时长限制在 4-12 秒范围内
7. **ffmpeg 依赖**：视频合并功能需要系统安装 ffmpeg



