# -*- coding: utf-8 -*-
"""
文生图和图生视频任务工具模块
"""

import os
import json
from pathlib import Path as _Path
from dotenv import load_dotenv
load_dotenv(_Path(__file__).resolve().parent.parent / ".env")
import re
import time
import requests
import base64
import subprocess
from pathlib import Path
from typing import List, Dict, Optional, Any, Union
from datetime import datetime
from PIL import Image, ImageFilter, ImageEnhance
from io import BytesIO
from tencentcloud.common import credential
from tencentcloud.common.profile.client_profile import ClientProfile
from tencentcloud.common.profile.http_profile import HttpProfile
from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException
from tencentcloud.mps.v20190612 import mps_client, models
from volcenginesdkarkruntime import Ark

# 尝试导入COS SDK（保留用于其他功能）
try:
    from qcloud_cos import CosConfig, CosS3Client
    COS_SDK_AVAILABLE = True
except ImportError:
    COS_SDK_AVAILABLE = False

# 七牛云相关代码已移除，现在使用Base64编码直接传递图片



class GenerationTaskManager:
    """生成任务管理器（固定16宫格工作流：4×4网格）"""
    
    # 固定16宫格工作流
    GRID_LAYOUT_16 = "4x4"
    GRID_SIZE_16 = 16

    def __init__(self, project_root: str = ".", run_id: Optional[str] = None):
        """
        初始化生成任务管理器
        
        Args:
            project_root: 项目根目录
            run_id: 运行ID，如果不提供则在第一次生成任务时自动生成（时间戳格式：YYYYMMDDHHMMSS）
        """
        self.project_root = Path(project_root)
        self.run_id = run_id
        self._episode_run_ids = {}  # 缓存每个episode的run_id: {episode: run_id}
        
        # 初始化目录（基础目录）
        self.base_images_dir = self.project_root / "generated" / "images"
        self.base_videos_dir = self.project_root / "generated" / "videos"
        self.base_images_dir.mkdir(parents=True, exist_ok=True)
        self.base_videos_dir.mkdir(parents=True, exist_ok=True)
        
        # 初始化 GEM 客户端（需设置环境变量 TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY）
        _tid = os.getenv("TENCENTCLOUD_SECRET_ID")
        _tkey = os.getenv("TENCENTCLOUD_SECRET_KEY")
        if not _tid or not _tkey:
            raise ValueError("请在 .env 或环境变量中设置 TENCENTCLOUD_SECRET_ID 和 TENCENTCLOUD_SECRET_KEY（可参考 .env.example）")
        cred = credential.Credential(_tid, _tkey)
        http_profile = HttpProfile()
        http_profile.endpoint = "mps.tencentcloudapi.com"
        client_profile = ClientProfile()
        client_profile.httpProfile = http_profile
        self.gem_client = mps_client.MpsClient(cred, "ap-beijing", client_profile)
        
        # 初始化 Seedance 客户端
        _ark_key = os.getenv("ARK_API_KEY")
        if not _ark_key:
            raise ValueError("请在 .env 或环境变量中设置 ARK_API_KEY（可参考 .env.example）")
        self.seedance_client = Ark(
            base_url="https://ark.cn-beijing.volces.com/api/v3",
            api_key=_ark_key
        )
        
        # COS配置（用于上传裁剪后的图片）
        # GEM模型使用的COS存储桶：aigc-test-1307901228
        # 注意：可能需要检查这个bucket是否支持上传，或者需要使用其他bucket
        self.cos_bucket = "aigc-test-1307901228"  # GEM模型使用的bucket
        self.cos_region = "ap-beijing"  # 从GEM配置中获取
        self.cos_secret_id = os.getenv("TENCENTCLOUD_SECRET_ID") or _tid
        self.cos_secret_key = os.getenv("TENCENTCLOUD_SECRET_KEY") or _tkey
        
        # 初始化COS客户端（如果SDK可用）
        self.cos_client = None
        if COS_SDK_AVAILABLE:
            try:
                cos_config = CosConfig(
                    Region=self.cos_region,
                    SecretId=self.cos_secret_id,
                    SecretKey=self.cos_secret_key
                )
                self.cos_client = CosS3Client(cos_config)
            except Exception as e:
                print(f"⚠️ COS客户端初始化失败: {e}，将使用requests方式上传")
        
        # 七牛云配置已移除，现在使用Base64编码直接传递图片，无需上传
        
        # 延迟加载状态，需要episode和run_id才能确定文件路径
        self.status_file = None
        self.status = {}
    
    def _get_or_create_run_id(self, episode: str) -> str:
        """获取或创建指定episode的run_id
        
        优先级：
        1. 已缓存的run_id
        2. 初始化时提供的全局run_id
        3. 从现有状态文件中查找的run_id
        4. 从现有images目录中查找的run_id（新增）
        5. 生成新的run_id
        """
        # 如果已经缓存了该episode的run_id，直接返回
        if episode in self._episode_run_ids:
            return self._episode_run_ids[episode]
        
        # 如果初始化时提供了全局run_id，使用它
        if self.run_id:
            run_id = self.run_id
        else:
            # 尝试从现有的状态文件中查找run_id
            run_id = self._find_existing_run_id(episode)
            
            # 如果状态文件中找不到，尝试从images目录中查找
            if not run_id:
                run_id = self._find_existing_run_id_from_images(episode)
            
            # 如果都找不到，生成新的run_id（时间戳格式：YYYYMMDDHHMMSS）
            if not run_id:
                run_id = datetime.now().strftime("%Y%m%d%H%M%S")
        
        self._episode_run_ids[episode] = run_id
        return run_id
    
    def _find_existing_run_id_from_images(self, episode: str) -> Optional[str]:
        """从images目录中查找现有的run_id
        
        查找格式为 {episode}_{run_id} 的目录，返回最新的run_id
        """
        # 查找格式为 {episode}_{run_id} 的目录
        pattern = f"{episode}_*"
        image_dirs = list(self.base_images_dir.glob(pattern))
        
        if image_dirs:
            # 找到最新的目录（按修改时间排序）
            latest_dir = max(image_dirs, key=lambda p: p.stat().st_mtime)
            # 从目录名中提取run_id: {episode}_{run_id}
            dir_name = latest_dir.name
            if dir_name.startswith(f"{episode}_"):
                run_id = dir_name[len(f"{episode}_"):]
                if run_id:
                    print(f"📂 从images目录找到现有run_id: {run_id}")
                    return run_id
        
        return None
    
    def _find_existing_run_id(self, episode: str) -> Optional[str]:
        """查找现有的状态文件，提取run_id"""
        # 查找格式为 generation-status-{episode}-{run_id}.json 的文件
        pattern = f"generation-status-{episode}-*.json"
        status_files = list(self.project_root.glob(pattern))
        
        if status_files:
            # 找到最新的状态文件
            latest_file = max(status_files, key=lambda p: p.stat().st_mtime)
            # 从文件名中提取run_id: generation-status-{episode}-{run_id}.json
            match = re.search(rf'generation-status-{re.escape(episode)}-(.+)\.json', latest_file.name)
            if match:
                return match.group(1)
        
        return None
    
    def _get_status_file_path(self, episode: str) -> Path:
        """获取指定episode的状态文件路径"""
        run_id = self._get_or_create_run_id(episode)
        return self.project_root / f"generation-status-{episode}-{run_id}.json"
    
    def _get_images_dir(self, episode: str, image_type: str = "beatboard") -> Path:
        """获取指定episode和类型的图片目录路径
        
        Args:
            episode: 集数标识
            image_type: 图片类型，"beatboard"（网格大图）或 "sequence"（序列图片，从网格大图裁剪）
        """
        run_id = self._get_or_create_run_id(episode)
        if image_type == "beatboard":
            return self.base_images_dir / f"{episode}_{run_id}" / "beatboard"
        elif image_type == "sequence":
            return self.base_images_dir / f"{episode}_{run_id}" / "sequence"
        else:
            raise ValueError(f"未知的图片类型: {image_type}")
    
    def _get_videos_dir(self, episode: str) -> Path:
        """获取指定episode的视频目录路径"""
        run_id = self._get_or_create_run_id(episode)
        return self.base_videos_dir / f"videos_{episode}_{run_id}"
    
    def load_status(self, episode: str):
        """加载指定episode的任务状态"""
        self.status_file = self._get_status_file_path(episode)
        if self.status_file.exists():
            with open(self.status_file, 'r', encoding='utf-8') as f:
                self.status = json.load(f)
        else:
            self.status = {}
            # 在状态文件中记录run_id元数据
            run_id = self._get_or_create_run_id(episode)
            self.status["_metadata"] = {
                "episode": episode,
                "run_id": run_id,
                "created_at": datetime.now().isoformat()
            }
    
    def save_status(self):
        """保存任务状态"""
        if self.status_file is None:
            raise ValueError("状态文件路径未初始化，请先调用 load_status(episode)")
        
        # 确保目录存在
        self.status_file.parent.mkdir(parents=True, exist_ok=True)
        
        with open(self.status_file, 'w', encoding='utf-8') as f:
            json.dump(self.status, f, ensure_ascii=False, indent=2)
    
    def parse_beatboard_prompts(self, episode: str) -> List[str]:
        """解析16宫格网格提示词文件（固定4×4，共16个锚点）。
        按格子序号 1～16 顺序提取，保证返回的列表顺序与画面位置一致：
        格子1=第1行第1列(左上)，格子2=第1行第2列，……，格子16=第4行第4列(右下)。
        """
        file_path = self.project_root / "outputs" / f"beat-board-prompt-{episode}.md"
        if not file_path.exists():
            raise FileNotFoundError(f"网格提示词文件不存在: {file_path}")
        
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # 按格子序号 1～16 逐个提取，保证顺序与画面位置一致（左上→右下，先行后列）
        prompts = []
        for i in range(1, self.GRID_SIZE_16 + 1):
            # 兼容 ## 格子N 或 ### 格子N 标题
            # 锚点名称后可能有「**位置说明**」等块，再才是「**提示词**」；用 .*? 跳过中间内容
            grid_pattern = rf'#{{2,3}}\s*格子{i}.*?锚点{i}[：:][^\n]+\n.*?\*\*提示词\*\*[：:]\s*\n(.*?)(?=\n\n#|$)'
            match = re.search(grid_pattern, content, re.DOTALL)
            if not match:
                raise ValueError(f"未找到格子{i}的提示词。请确保 beat-board-prompt 中按格子1～16顺序书写，且每格包含「### 格子N - 锚点N：…」与「**提示词**：」块。")
            prompt = match.group(1).strip()
            if not prompt:
                raise ValueError(f"格子{i}的提示词为空。")
            prompts.append(prompt)
        
        print(f"✅ 解析到 {len(prompts)} 个锚点的提示词（按格子1～16顺序），将使用固定 {self.GRID_LAYOUT_16}（16宫格）布局")
        
        return prompts
    
    def parse_sequence_prompts(self, episode: str, sequence_num: Optional[int] = None) -> Dict[int, str]:
        """解析序列提示词（已废弃，现在直接从网格大图裁剪生成序列图片）
        
        Returns:
            Dict[int, str]: 格式为 {序列号: 提示词}
        """
        # 直接使用网格提示词文件，每个锚点对应一个序列
        file_path = self.project_root / "outputs" / f"beat-board-prompt-{episode}.md"
        if not file_path.exists():
            raise FileNotFoundError(f"网格提示词文件不存在: {file_path}")
        
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # 提取所有锚点的提示词
        sequences = {}
        # 逐个查找每个格子，因为正则表达式的非贪婪匹配可能有问题
        for i in range(1, 100):  # 最多查找100个格子
            # 匹配格式：### 格子X...锚点X：名称\n\n**提示词**：\n内容（允许名称和提示词之间有0个或多个换行）
            grid_pattern = rf'### 格子{i}.*?锚点{i}[：:]([^\n]+)\n+\*\*提示词\*\*：\s*\n(.*?)(?=\n\n###|\n###|$)'
            match = re.search(grid_pattern, content, re.DOTALL)
            if not match:
                break  # 没有更多格子了
            
            anchor_name = match.group(1).strip()
            prompt = match.group(2).strip()
            
            if sequence_num and i != sequence_num:
                continue
            
            if prompt:
                sequences[i] = prompt
        
        return sequences
    
    def _extract_section(self, content: str, section_name: str, until_pattern: str) -> str:
        """提取某节内容，并将换行符替换为句号"""
        pattern = rf'\*\*{section_name}\*\*[：:]\s*(.*?)(?={until_pattern})'
        match = re.search(pattern, content, re.DOTALL)
        if not match:
            return ""
        text = match.group(1).strip()
        text = re.sub(r'[\r\n]+', '。', text).strip('。')
        return text

    def parse_motion_prompts(self, episode: str, sequence_num: Optional[int] = None) -> Dict[int, List[Dict[str, Any]]]:
        """解析动态提示词文件，返回提示词和时长
        
        现在每个序列只有1个动态提示词，用于该序列的视频生成
        
        Returns:
            Dict[int, List[Dict]]: 格式为 {序列号: [{"prompt": "动态提示词", "duration": 5}]}
        """
        file_path = self.project_root / "outputs" / f"motion-prompt-{episode}.md"
        if not file_path.exists():
            raise FileNotFoundError(f"动态提示词文件不存在: {file_path}")
        
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # 提取序列（支持中文冒号和英文冒号，以及序列号前后的空格）
        sequences = {}
        pattern = r'### 序列\s*(\d+)\s*[：:]([^\n]+)'
        seq_matches = list(re.finditer(pattern, content))
        
        for i, match in enumerate(seq_matches):
            seq_num = int(match.group(1))
            if sequence_num and seq_num != sequence_num:
                continue
            
            start_pos = match.end()
            end_pos = seq_matches[i+1].start() if i+1 < len(seq_matches) else len(content)
            seq_content = content[start_pos:end_pos]
            
            # 提取该序列的1个动态提示词（用于该序列的视频生成）
            # 匹配格式：#### 视频1 或 #### 视频1（序列X->序列Y） 或 #### 间隔1 或 #### 镜头1（向后兼容）
            # 动态提示词可与内容在同一行或下一行，直到遇到“视频时长”
            # 提取各节内容，拼接为单行提示词（用句号分隔，无换行符，视频模型要求）
            parts = []
            s1 = self._extract_section(seq_content, "人物镜头说明", r"\n\*\*动态提示词\*\*")
            if s1:
                parts.append(s1)
            s2 = self._extract_section(seq_content, "动态提示词", r"\n\*\*视频时长")
            if s2:
                parts.append(s2)
            s3 = self._extract_section(seq_content, "秒级时间线", r"\n\*\*音频内容\*\*|\n\*\*角色对话\*\*|\n\*\*环境音效\*\*")
            if s3:
                parts.append(s3)
            s4 = self._extract_section(seq_content, "角色对话", r"\n\*\*环境音效\*\*|\n---|\Z")
            if s4 and s4 not in ("无", "无。"):
                parts.append(s4)
            s5 = self._extract_section(seq_content, "环境音效", r"\n---|\Z")
            if s5:
                parts.append(s5)
            prompt = "。".join(p for p in parts if p).strip("。")
            if not prompt and s2:
                prompt = s2
            duration_match = re.search(r'\*\*视频时长（秒）\*\*[：:]\s*(\d+)', seq_content)
            duration = int(duration_match.group(1)) if duration_match else 5
            duration = max(4, min(12, duration))
            if not duration_match:
                print(f"警告：序列{seq_num}未找到视频时长，使用默认值5秒")
            sequences[seq_num] = [{"prompt": prompt, "duration": duration}]
        
        return sequences

    def _sanitize_prompt_text(self, text: str) -> str:
        """移除emoji及零宽/方向控制符，避免上游API报“contains emoji”"""
        emoji_pattern = re.compile(
            r"[\U0001F300-\U0001FAFF\U0001F000-\U0001F02F\u2600-\u27BF\U0001F1E6-\U0001F1FF]+",
            flags=re.UNICODE,
        )
        control_pattern = re.compile(r"[\u200b-\u200f\u202a-\u202e]")
        text = emoji_pattern.sub("", text)
        text = control_pattern.sub("", text)
        return text
    
    def create_image_task(self, prompt: str, reference_image: Optional[str] = None, grid_layout: Optional[str] = None, reference_grid_position: Optional[Dict[str, int]] = None) -> str:
        """创建图片生成任务
        
        Args:
            prompt: 提示词（单个提示词或合并后的宫格提示词）
            reference_image: 参考图片URL（用于图生图）
            grid_layout: 宫格布局类型，"3x3"（9宫格）或 "2x2"（4宫格），如果提供则在提示词中说明布局要求
            reference_grid_position: 参考图片的格子位置，格式为{"row": 行号(1-based), "col": 列号(1-based)}，用于说明参考大图的哪个区域
        """
        # 在提示词末尾拼接指定文本
        # 强调单张图片，禁止拼接和网格布局
        suffix_text = "portrait orientation, vertical composition, tall framing, subject centered vertically, designed for mobile short-video, 竖版9:16, single standalone image, NO grid layout, NO multiple cells, NO stitching, NO montage, NO composite parts, single perspective, complete image without rotation or inversion or splitting."
        
        # 如果是宫格布局，在提示词前添加布局说明
        if grid_layout:
            # 解析网格布局（格式：RxC，如"3x3"、"4x5"等）
            if 'x' not in grid_layout:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            parts = grid_layout.split('x')
            if len(parts) != 2:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            try:
                rows = int(parts[0])
                cols = int(parts[1])
            except ValueError:
                raise ValueError(f"网格布局格式错误，行数和列数必须是整数，实际: {grid_layout}")
            
            total_cells = rows * cols
            # 计算所需的最小分辨率：每个格子至少需要1080像素宽才能裁剪后达到1080p
            # 对于4×5网格：宽度至少需要 5×1080 = 5400像素，高度至少需要 4×1920 = 7680像素
            # 但实际API可能不支持这么高的分辨率，所以在提示词中强调高分辨率
            min_cell_width = 1080  # 每个格子至少1080像素宽
            min_cell_height = 1920  # 每个格子至少1920像素高
            min_total_width = cols * min_cell_width
            min_total_height = rows * min_cell_height
            # 计算整体比例
            # 对于4×4网格：每个格子9:16，整体 = (4×9):(4×16) = 36:64 = 9:16
            overall_aspect_ratio = (cols * 9) / (rows * 16)
            # 为4×4网格生成详细的布局说明，并明确禁止任意两格合并（尤其第1格与第2格）
            if rows == 4 and cols == 4:
                grid_arrangement_text = (
                    f"For 4×4 grid layout - CRITICAL POSITION ORDER: "
                    f"Cell 1 (content from 1st prompt block) MUST be at TOP-LEFT (row 1, column 1). "
                    f"Cell 2 at row 1 column 2, Cell 3 at row 1 column 3, Cell 4 at row 1 column 4. "
                    f"Cell 5 at row 2 column 1, Cell 6 at row 2 column 2, Cell 7 at row 2 column 3, Cell 8 at row 2 column 4. "
                    f"Cell 9 at row 3 column 1, Cell 10 at row 3 column 2, Cell 11 at row 3 column 3, Cell 12 at row 3 column 4. "
                    f"Cell 13 at row 4 column 1, Cell 14 at row 4 column 2, Cell 15 at row 4 column 3, Cell 16 at row 4 column 4 (BOTTOM-RIGHT). "
                    f"Row 1 (top) = cells 1-4 left to right; Row 2 = cells 5-8; Row 3 = cells 9-12; Row 4 (bottom) = cells 13-16. "
                    f"Each of the 16 cells is a SEPARATE image. Cell 1 and Cell 2 must be TWO DIFFERENT images side by side (each 9:16). "
                    f"DO NOT merge any two cells. Place each cell's content at the position stated above. "
                )
            else:
                grid_arrangement_text = (
                    f"The {rows}×{cols} grid must be arranged with {rows} rows (horizontal) and {cols} columns (vertical). "
                    f"Row 1 contains cells 1-{cols}, Row 2 contains cells {cols+1}-{cols*2}, "
                    f"Row 3 contains cells {cols*2+1}-{cols*3}, Row 4 contains cells {cols*3+1}-{cols*4}. "
                    f"Each row must have exactly {cols} cells, each column must have exactly {rows} cells. "
                )
            
            grid_description = (
                f"Generate a STRICT {grid_layout} GRID LAYOUT with EXACTLY {total_cells} cells arranged in {rows} rows × {cols} columns. "
                f"{grid_arrangement_text}"
                f"\n\nCRITICAL CELL ASPECT RATIO - THIS IS THE MOST IMPORTANT REQUIREMENT: "
                f"EACH AND EVERY CELL MUST BE EXACTLY 9:16 PORTRAIT RATIO (width:height = 9:16 = 0.5625). "
                f"This means each cell is TALL and NARROW - like a vertical smartphone screen (NOT wide, NOT square, NOT 1:1, NOT 16:9). "
                f"Width = 9 units, Height = 16 units. Example: if a cell is 540px wide, it MUST be 960px tall (540÷9×16=960). "
                f"The 9:16 portrait ratio is ABSOLUTELY MANDATORY for EVERY SINGLE CELL - no exceptions, no variations, no deviations. "
                f"ALL {total_cells} CELLS must have the SAME 9:16 aspect ratio. "
                f"VERIFY: When you generate the grid, check that each cell has width:height ratio of exactly 9:16. "
                f"\n\nOVERALL IMAGE DIMENSIONS: "
                f"Since each cell is 9:16, the entire {rows}×{cols} grid must have overall aspect ratio of {cols*9}:{rows*16} = {overall_aspect_ratio:.3f}:1. "
                f"Generate at HIGH RESOLUTION (4K): minimum {min_total_width}×{min_total_height} pixels total, "
                f"ensuring each cell is at least {min_cell_width}×{min_cell_height} pixels for 1080p quality. "
                f"\n\nEACH CELL IS A SEPARATE IMAGE - DO NOT MERGE: "
                f"Cell 1 and Cell 2 must be TWO DIFFERENT images (each 9:16) placed side by side. "
                f"Never merge two or more cells into one image. All {total_cells} cells are independent; each cell is exactly one 9:16 portrait image. "
                f"\n\nGRID STRUCTURE REQUIREMENTS - CRITICAL FOR CROPPING: "
                f"NO BORDERS between cells. NO black borders. NO black lines. NO black frames. NO black dividers. NO GAPS. NO MARGINS. NO WHITE SPACE. "
                f"CRITICAL: Each cell must have ZERO black border, ZERO black line, ZERO gap - any visible line or strip between cells will cause black edges in cropped frames and is FORBIDDEN. "
                f"Any visible black line, strip, or bar between cells is FORBIDDEN - it would cause black edges in cropped images. "
                f"Cells must be edge-to-edge and SEAMLESS. Each cell touches adjacent cells with ZERO separation - no black strips, no black bars between cells. "
                f"The grid fills the entire image completely. Adjacent cells share boundaries directly with NO visual separator. "
                f"Cells are arranged in a perfect {rows}×{cols} grid pattern. When cropped, each cell must have no black edges. "
                f"\n\nABSOLUTELY FORBIDDEN ELEMENTS: "
                f"NO TEXT. NO SPEECH BUBBLES. NO DIALOGUE BOXES. NO CAPTIONS. NO WATERMARKS. NO LOGOS. NO WORDS. NO LETTERS. "
                f"This is NOT a comic book, manga, or graphic novel. This is PURE CINEMATIC PHOTOGRAPHY. "
                f"Every cell must be a clean photographic image WITHOUT any text, speech bubbles, dialogue boxes, or watermarks. "
                f"Text and speech bubbles are STRICTLY PROHIBITED. "
            )
            suffix_text = f"Generate as a {grid_layout} grid layout with {total_cells} separate scenes. {suffix_text}"
        else:
            grid_description = ""
        
        # 如果提供了参考图片，说明参考方式
        # 如果reference_grid_position存在，说明参考的是网格大图的某个格子
        # 如果不存在，说明参考的是已经裁剪好的单独图片
        reference_position_text = ""
        use_simple_prompt = False  # 标记是否使用简化提示词
        
        if reference_image:
            if reference_grid_position:
                # 参考网格大图的某个格子 - 使用非常明确和强调的提示词
                row = reference_grid_position.get("row", 1)
                col = reference_grid_position.get("col", 1)
                ref_grid_layout = reference_grid_position.get("grid_layout", "3x3")
                
                # 解析参考网格的行列数
                if 'x' in ref_grid_layout:
                    ref_rows = int(ref_grid_layout.split('x')[0])
                    ref_cols = int(ref_grid_layout.split('x')[1])
                else:
                    ref_rows = 3  # 默认3行
                    ref_cols = 3  # 默认3列
                
                position_num = (row - 1) * ref_cols + col  # 网格中的位置编号（1-N）
                
                # 使用极端强调的提示词，在开头和结尾都强烈禁止生成整个网格（不使用emoji，因为API不支持）
                # 关键策略：1) 开头使用极端禁止语言 2) 中间多次重复禁止 3) 结尾再次极端强调 4) 使用最简单直接的语言
                reference_position_text = (
                    f"CRITICAL WARNING: DO NOT GENERATE THE ENTIRE GRID! DO NOT SHOW ALL CELLS! "
                    f"The reference image is a {ref_grid_layout} grid with {ref_rows * ref_cols} cells. "
                    f"YOU MUST IGNORE {ref_rows * ref_cols - 1} CELLS. YOU MUST ONLY USE CELL NUMBER {position_num} (Row {row}, Column {col}). "
                    f"STOP! DO NOT GENERATE THE WHOLE GRID! DO NOT SHOW ALL {ref_rows * ref_cols} CELLS! "
                    f"I ONLY WANT ONE CELL: Row {row}, Column {col}. "
                    f"FORBIDDEN: No grid layout. No {ref_rows * ref_cols} cells. No multiple scenes. No grid lines. No borders. "
                    f"FORBIDDEN: Do NOT generate the entire grid. Do NOT show all cells. Do NOT create a grid. "
                    f"FORBIDDEN: Do NOT show multiple cells. Do NOT show the whole reference image. "
                    f"REQUIRED: Generate ONLY ONE single 9:16 portrait image. "
                    f"Generate ONLY the content from cell row {row}, column {col}. "
                    f"COPY EXACTLY what is in that ONE cell. Do NOT change anything. Do NOT modify. Do NOT create. "
                    f"Just COPY that ONE cell exactly as it appears. "
                    f"No stitching. No montages. No multiple images. ONE single seamless image ONLY. "
                    f"Output must be IDENTICAL to cell row {row}, column {col} in the reference image. "
                    f"Like cropping just that ONE cell from the grid. Nothing else. "
                    f"FINAL WARNING: ONE CELL ONLY! NOT THE WHOLE GRID! NOT ALL {ref_rows * ref_cols} CELLS! "
                    f"Generate ONLY cell row {row}, column {col}. Ignore all other cells completely. "
                )
                use_simple_prompt = True  # 标记使用简化提示词，忽略详细prompt
            else:
                # 参考已经裁剪好的单独图片
                reference_position_text = "Use the reference image as the visual reference for maintaining consistency in characters, scenes, and lighting. The reference image is a single 9:16 portrait image. "
        
        # 如果使用参考图片的网格位置，使用详细的位置说明和基础格式要求
        if use_simple_prompt:
            # 在最后再次极端强调，确保模型理解必须完全一致且单一画面（不使用emoji）
            final_emphasis = (
                " FINAL CRITICAL WARNING: ONE CELL ONLY! NOT THE WHOLE GRID! NOT ALL CELLS! "
                "Generate ONE single 9:16 portrait image from ONE cell only. "
                "NOT the whole grid. NOT all cells. NOT multiple scenes. NOT stitched images. NOT montages. "
                "NOT a grid layout. NOT multiple frames. NOT the entire reference image. "
                "REPRODUCE ONLY that ONE specific cell as a SINGLE, SEAMLESS image. "
                "Do NOT change anything. Be a copy machine. "
                "If you see a grid in the reference image, IGNORE all other cells completely. Generate ONLY the target cell. "
                "ONE CELL. ONE IMAGE. NOTHING ELSE. "
            )
            full_prompt = f"{reference_position_text}{final_emphasis}{suffix_text}"
        else:
            # 对于所有网格布局，在提示词中明确说明需要足够大的图片，确保裁剪后达到1080p
            if grid_layout:
                # 解析网格布局计算最小分辨率要求
                parts = grid_layout.split('x')
                grid_rows = int(parts[0])
                grid_cols = int(parts[1])
                min_cell_width = 1080
                min_cell_height = 1920
                min_total_width = grid_cols * min_cell_width
                min_total_height = grid_rows * min_cell_height
                size_requirement = (
                    f" CRITICAL RESOLUTION REQUIREMENT: Generate the entire {grid_layout} grid image at HIGH RESOLUTION (4K) "
                    f"(at least {min_total_width}x{min_total_height} pixels total). "
                    f"Each cell must be at least {min_cell_width}x{min_cell_height} pixels when cropped, "
                    f"ensuring 1080p (1080x1920) quality without upscaling blur. "
                    f"CRITICAL ASPECT RATIO: Each individual cell MUST maintain EXACTLY 9:16 portrait aspect ratio. "
                    f"EVERY SINGLE CELL must be a perfect 9:16 vertical portrait (width:height = 9:16 = 0.5625). "
                    f"This is MANDATORY - no exceptions. ALL {total_cells} CELLS must have the SAME 9:16 aspect ratio. "
                    f"When arranging cells in the {rows}×{cols} grid, ensure each cell maintains its 9:16 aspect ratio. "
                    f"GRID ARRANGEMENT: The grid must be arranged as {rows} rows × {cols} columns, with each cell being 9:16 portrait ratio. "
                    f"NO BORDERS - CRITICAL: NO black borders, NO black lines, NO black frames, NO black dividers between cells. Cells must be SEAMLESS and edge-to-edge. "
                    f"Any visible black line or strip between cells is FORBIDDEN - it would cause black edges in cropped images. "
                    f"Each cell must touch adjacent cells with ZERO gap - no black strips or black bars. The grid fills the image completely. "
                    f"Each cell must touch the edges of adjacent cells and the outer edges of the image. No empty borders or frames. "
                    f"CRITICAL: ABSOLUTELY NO TEXT, NO SPEECH BUBBLES, NO DIALOGUE BOXES, NO WATERMARKS, NO LOGOS: "
                    f"The image must NOT contain ANY text, speech bubbles, dialogue boxes, captions, watermarks, logos, signatures, or any written characters whatsoever. "
                    f"This is NOT a comic book or manga - it must be a pure cinematic photograph. "
                    f"Each cell must be a pure visual photograph without any textual elements, speech bubbles, or watermarks of any kind. "
                    f"This is ABSOLUTELY MANDATORY - the image must be COMPLETELY FREE of text, speech bubbles, dialogue boxes, and watermarks. "
                )
                full_prompt = f"{reference_position_text}{grid_description}{prompt} {suffix_text}{size_requirement}"
            else:
                full_prompt = f"{reference_position_text}{grid_description}{prompt} {suffix_text}"

        # 发送前清理emoji及控制符，避免API报错
        full_prompt = self._sanitize_prompt_text(full_prompt)
        
        # 计算合适的宽高比
        # 如果有网格布局，根据网格的行列数和每个小宫格9:16的比例计算整体宽高比
        # 如果没有网格布局，使用9:16（单独的9:16图片）
        if grid_layout:
            # 解析网格布局
            parts = grid_layout.split('x')
            rows = int(parts[0])
            cols = int(parts[1])
            
            # 每个小宫格是9:16比例，计算整体网格的宽高比
            # 宽度 = 列数 * 9，高度 = 行数 * 16
            # 简化比例：整体比例 = (cols*9):(rows*16)
            # 为了保持9:16的比例，我们需要确保整体网格的比例合理
            # 如果网格是4x4，那么整体应该是 (4*9):(4*16) = 36:64 = 9:16
            # 实际上，只要每个小格子是9:16，整体比例应该也是9:16（因为都是纵向的）
            # 但考虑到横向排列，我们需要计算：总宽度/总高度 = (cols*9)/(rows*16)
            
            # 计算整体宽高比（简化到最简分数）
            width_units = cols * 9
            height_units = rows * 16
            
            # 简化比例（求最大公约数）
            def gcd(a, b):
                while b:
                    a, b = b, a % b
                return a
            
            common_divisor = gcd(width_units, height_units)
            simplified_width = width_units // common_divisor
            simplified_height = height_units // common_divisor
            
            calculated_ratio = f"{simplified_width}:{simplified_height}"
            
            # API支持的宽高比列表
            supported_ratios = ['21:9', '16:9', '4:5', '5:4', '3:2', '2:3', '4:3', '1:1', '3:4', '9:16']
            
            # 如果计算出的比例不在支持列表中，选择最接近的支持比例
            if calculated_ratio in supported_ratios:
                aspect_ratio = calculated_ratio
            else:
                # 计算当前比例的数值
                calculated_value = simplified_width / simplified_height
                
                # 找到最接近的支持比例
                best_ratio = "9:16"  # 默认值
                min_diff = float('inf')
                
                for ratio_str in supported_ratios:
                    ratio_parts = ratio_str.split(':')
                    ratio_value = int(ratio_parts[0]) / int(ratio_parts[1])
                    diff = abs(ratio_value - calculated_value)
                    if diff < min_diff:
                        min_diff = diff
                        best_ratio = ratio_str
                
                aspect_ratio = best_ratio
                print(f"⚠️ 计算出的宽高比 {calculated_ratio} 不在支持列表中，使用最接近的支持比例 {aspect_ratio}")
        else:
            # 没有网格布局，是单独的9:16图片
            aspect_ratio = "9:16"
        
        req = models.CreateAigcImageTaskRequest()
        # 如果有网格布局，使用4K分辨率；否则使用1080P
        resolution = "4K" if grid_layout else "1080P"
        params = {
            "Prompt": full_prompt,
            "ModelName": "GEM",
            "ModelVersion": "3.0",
            "ExtraParameters": {
                "AspectRatio": aspect_ratio,
                "Resolution": resolution
            },
            "OutputConfig": {
                "CosOutput": {
                    "Bucket": "aigc-test-1307901228",
                    "Region": "ap-beijing",
                    "Dir": "images/"
                }
            }
        }
        
        if reference_image:
            params["ImageInfos"] = [{"ImageUrl": reference_image}]
        
        req.from_json_string(json.dumps(params))
        resp = self.gem_client.CreateAigcImageTask(req)
        result = json.loads(resp.to_json_string())
        return result.get("TaskId", "")
    
    def _calculate_optimal_grid(self, num_prompts: int) -> tuple:
        """计算最优的网格布局（行数和列数）
        
        目标：兼顾「最少空格」与「整体比例可被API支持」。
        GEM支持的画幅比例有限（21:9, 16:9, 4:5, 5:4, 3:2, 2:3, 4:3, 1:1, 3:4, 9:16），
        当宫格整体比例不在此列表时，API会自动近似，导致小格被拉伸。这里优先选择整体比例落在支持列表内的布局。
        
        示例：
        - 1个锚点 → (1, 1)
        - 4个锚点 → (2, 2)
        - 9个锚点 → (3, 3)
        - 17个锚点 → 自动挑选满足支持比例且浪费最少的布局
        
        Returns:
            (rows, cols)
        """
        if num_prompts <= 0:
            raise ValueError(f"提示词数量必须大于0，实际: {num_prompts}")
        
        supported_ratios = {
            "21:9": 21 / 9,
            "16:9": 16 / 9,
            "4:5": 4 / 5,
            "5:4": 5 / 4,
            "3:2": 3 / 2,
            "2:3": 2 / 3,
            "4:3": 4 / 3,
            "1:1": 1.0,
            "3:4": 3 / 4,
            "9:16": 9 / 16,
        }
        
        def simplify_ratio(w: int, h: int) -> str:
            def gcd(a, b):
                while b:
                    a, b = b, a % b
                return a
            g = gcd(w, h)
            return f"{w // g}:{h // g}"
        
        best = None
        # 搜索行数从1到num_prompts（上限25左右，可接受）
        for rows in range(1, num_prompts + 1):
            cols = (num_prompts + rows - 1) // rows  # 向上取整
            total_cells = rows * cols
            waste = total_cells - num_prompts
            
            width_units = cols * 9
            height_units = rows * 16
            ratio_str = simplify_ratio(width_units, height_units)
            ratio_val = width_units / height_units
            
            # 计算与支持比例的距离
            closest_supported = min(supported_ratios.values(), key=lambda v: abs(v - ratio_val))
            aspect_penalty = abs(closest_supported - ratio_val)
            
            # 次要指标：浪费格子越少越好；再次考虑接近平方（行列差值）
            square_penalty = abs(rows - cols)
            
            score = (aspect_penalty, waste, square_penalty)
            if (best is None) or (score < best[0]):
                best = (score, (rows, cols))
        
        return best[1]
    
    def _combine_grid_prompts(self, prompts: List[str], grid_layout: str = None) -> str:
        """合并多个提示词为宫格布局提示词
        
        Args:
            prompts: 提示词列表
            grid_layout: 网格布局字符串，格式为"RxC"（如"3x3"、"4x4"、"5x4"等）
                        如果为None，则自动计算最优布局
        """
        num_prompts = len(prompts)
        
        if grid_layout is None:
            # 自动计算最优布局
            rows, cols = self._calculate_optimal_grid(num_prompts)
        else:
            # 解析布局字符串
            if 'x' not in grid_layout:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            parts = grid_layout.split('x')
            if len(parts) != 2:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            try:
                rows = int(parts[0])
                cols = int(parts[1])
            except ValueError:
                raise ValueError(f"网格布局格式错误，行数和列数必须是整数，实际: {grid_layout}")
        
        total_cells = rows * cols
        if num_prompts > total_cells:
            raise ValueError(f"提示词数量({num_prompts})超过网格容量({total_cells})，布局: {rows}x{cols}")
        
        # 网格必须无缝无黑边，裁剪后的序列图才不会有黑边
        # 空间顺序：格子序号与画面位置一一对应，左上→右下先行后列（与裁剪顺序一致）
        SPATIAL_ORDER = (
            "CRITICAL SPATIAL ORDER - YOU MUST FOLLOW THIS: "
            "Cell 1 is at TOP-LEFT (row 1, column 1). Cell 2 is to the RIGHT of Cell 1 (row 1, column 2). "
            "Cells 1-4 fill row 1 left to right. Cells 5-8 fill row 2 left to right. "
            "Cells 9-12 fill row 3 left to right. Cells 13-16 fill row 4 left to right. "
            "Cell 16 is at BOTTOM-RIGHT (row 4, column 4). "
            "The following blocks are in this exact order: 1st block = Cell 1 (top-left), 2nd = Cell 2, ..., 16th = Cell 16 (bottom-right). "
            "Place each block's content at this exact position. "
        )
        # 跨格子人物一致性：同一人物在所有格子中必须长相完全一致，避免同人不同脸
        GLOBAL_CONSISTENCY = (
            "CRITICAL - CHARACTER CONSISTENCY ACROSS ALL CELLS: "
            "The same character appearing in multiple cells MUST look identical in every cell "
            "(same face shape, same facial features, same hair, same costume, same distinctive marks). "
            "Use the exact same character description phrase for each character in every cell where they appear. "
        )
        # 使用强分隔符明确「每格独立、禁止合并」：第1格和第2格必须是两张独立的9:16图并排，不能合并成一张
        CELL_SEP = " | [NEXT CELL - SEPARATE 9:16 IMAGE, DO NOT MERGE WITH PREVIOUS CELL] | "
        prompt_parts = []
        for i, prompt in enumerate(prompts):
            row = i // cols + 1
            col = i % cols + 1
            cell_num = i + 1
            # 为每个Cell明确：独立一格、9:16、禁止与相邻格合并
            prefix = f"Cell {row}-{col} (Cell {cell_num} of {total_cells}, ONE cell only, MUST be exactly 9:16 portrait ratio, width:height=9:16, tall and narrow, DO NOT merge with any adjacent cell, seamless edge-to-edge with adjacent cells, ZERO black border or black line around or between cells, NO black borders): "
            prompt_parts.append(prefix + prompt.strip())
        
        # 如果有空位，为每个空位添加纯白背景提示词
        if num_prompts < total_cells:
            for empty_idx in range(num_prompts, total_cells):
                empty_row = empty_idx // cols + 1
                empty_col = empty_idx % cols + 1
                empty_cell_num = empty_idx + 1
                prompt_parts.append(f"Cell {empty_row}-{empty_col} (Cell {empty_cell_num} of {total_cells}, ONE cell only, MUST be exactly 9:16 portrait ratio, width:height=9:16, tall and narrow): Pure white background, no objects, no characters, completely blank white space.")

        combined = CELL_SEP.join(prompt_parts)
        return SPATIAL_ORDER + GLOBAL_CONSISTENCY + combined
    
    def get_image_task_status(self, task_id: str) -> Dict:
        """获取图片生成任务状态"""
        req = models.DescribeAigcImageTaskRequest()
        params = {"TaskId": task_id}
        req.from_json_string(json.dumps(params))
        resp = self.gem_client.DescribeAigcImageTask(req)
        return json.loads(resp.to_json_string())
    
    def _image_to_base64(self, image_path: Union[str, Path]) -> str:
        """将本地图片转换为Base64编码
        
        Args:
            image_path: 图片路径（本地文件路径）
            
        Returns:
            Base64编码字符串，格式：data:image/png;base64,{base64_string}
        """
        image_path = Path(image_path)
        if not image_path.exists():
            raise FileNotFoundError(f"图片文件不存在: {image_path}")
        
        # 读取图片文件
        with open(image_path, 'rb') as f:
            image_data = f.read()
        
        # 获取图片格式（从文件扩展名）
        ext = image_path.suffix.lower()
        if ext == '.png':
            image_format = 'png'
        elif ext in ['.jpg', '.jpeg']:
            image_format = 'jpeg'
        elif ext == '.gif':
            image_format = 'gif'
        elif ext == '.webp':
            image_format = 'webp'
        else:
            # 默认使用PNG
            image_format = 'png'
        
        # 转换为Base64
        base64_string = base64.b64encode(image_data).decode('utf-8')
        
        # 返回符合Seedance API要求的格式
        return f"data:image/{image_format};base64,{base64_string}"
    
    def create_video_task(self, motion_prompt: str, first_frame_image: Union[str, Path], last_frame_image: Optional[Union[str, Path]] = None, duration: int = 5, use_base64: bool = True) -> str:
        """创建视频生成任务（首帧生视频）
        
        Args:
            motion_prompt: 动态提示词
            first_frame_image: 首帧图片（可以是URL或本地路径）
            last_frame_image: 尾帧图片（已废弃，保留参数仅为向后兼容）
            duration: 视频时长（秒），范围4-12，默认5
            use_base64: 是否优先使用Base64编码（如果图片是本地路径），默认True
        """
        # 限制时长在4-12秒范围内
        if duration is None:
            duration = 5
        duration = max(4, min(12, duration))
        
        # 视频模型要求提示词无换行符，将换行替换为句号
        motion_prompt = re.sub(r'[\r\n]+', '。', (motion_prompt or '').strip()).strip('。')
        
        # 组合动态提示词和参数
        text_prompt = f"{motion_prompt} --rs 720p --rt 9:16 --dur {duration} --seed 11 --cf false --wm false"
        
        # 处理首帧图片
        first_frame_value = first_frame_image
        if use_base64:
            # 检查是否是本地路径
            first_frame_path = Path(first_frame_image)
            if first_frame_path.exists():
                # 使用Base64编码
                first_frame_value = self._image_to_base64(first_frame_path)
                print(f"✅ 首帧图片使用Base64编码（大小: {first_frame_path.stat().st_size / 1024 / 1024:.2f}MB）")
        
        # 构建内容列表
        # 根据Seedance API，首帧生视频使用role字段
        # 如果值是Base64格式（以data:image开头），直接使用；否则作为URL
        if first_frame_value.startswith('data:image'):
            # Base64格式
            content = [
                {"type": "text", "text": text_prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": first_frame_value},
                    "role": "first_frame"
                }
            ]
        else:
            # URL格式
            content = [
                {"type": "text", "text": text_prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": first_frame_value},
                    "role": "first_frame"
                }
            ]
        
        # 注意：已改为首帧生视频，不再使用尾帧图片
        # last_frame_image 参数保留仅为向后兼容，但不再使用
        
        create_result = self.seedance_client.content_generation.tasks.create(
            model="doubao-seedance-1-5-pro-251215",
            content=content,
            generate_audio=True
        )
        
        # 解析返回的 task_id
        result_dict = create_result.__dict__ if hasattr(create_result, '__dict__') else {}
        task_id = result_dict.get('task_id', '') or result_dict.get('id', '')
        return task_id
    
    def get_video_task_status(self, task_id: str) -> Dict:
        """获取视频生成任务状态"""
        resp = self.seedance_client.content_generation.tasks.get(task_id=task_id)
        
        # 将Pydantic模型对象转换为字典
        if hasattr(resp, 'model_dump'):
            result = resp.model_dump()
        elif hasattr(resp, 'dict'):
            result = resp.dict()
        elif hasattr(resp, '__dict__'):
            # 递归处理对象
            def obj_to_dict(obj):
                if hasattr(obj, 'model_dump'):
                    return obj.model_dump()
                elif hasattr(obj, 'dict'):
                    return obj.dict()
                elif hasattr(obj, '__dict__'):
                    return {k: obj_to_dict(v) for k, v in obj.__dict__.items() if not k.startswith('_')}
                elif isinstance(obj, (list, tuple)):
                    return [obj_to_dict(item) for item in obj]
                elif isinstance(obj, dict):
                    return {k: obj_to_dict(v) for k, v in obj.items()}
                else:
                    return obj
            result = obj_to_dict(resp)
        else:
            result = {}
        
        return result
    
    def download_video(self, video_url: str, save_path: Path) -> bool:
        """下载视频文件
        
        Args:
            video_url: 视频URL
            save_path: 保存路径（包含文件名）
            
        Returns:
            True if successful, False otherwise
        """
        try:
            print(f"开始下载视频: {video_url[:80]}...")
            response = requests.get(video_url, stream=True, timeout=60)
            response.raise_for_status()
            
            # 确保目录存在
            save_path.parent.mkdir(parents=True, exist_ok=True)
            
            # 下载文件
            with open(save_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
            
            file_size = save_path.stat().st_size / (1024 * 1024)  # MB
            print(f"✅ 视频下载完成: {save_path.name} ({file_size:.2f} MB)")
            return True
            
        except Exception as e:
            print(f"❌ 视频下载失败: {e}")
            return False
    
    def download_image(self, image_url: str, save_path: Path) -> bool:
        """下载图片文件
        
        Args:
            image_url: 图片URL
            save_path: 保存路径（包含文件名）
            
        Returns:
            True if successful, False otherwise
        """
        try:
            print(f"开始下载图片: {image_url[:80]}...")
            response = requests.get(image_url, stream=True, timeout=60)
            response.raise_for_status()
            
            # 确保目录存在
            save_path.parent.mkdir(parents=True, exist_ok=True)
            
            # 下载文件
            with open(save_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
            
            file_size = save_path.stat().st_size / (1024 * 1024)  # MB
            print(f"✅ 图片下载完成: {save_path.name} ({file_size:.2f} MB)")
            return True
            
        except Exception as e:
            print(f"❌ 图片下载失败: {e}")
            return False
    
    
    def _upload_image_to_smms(self, local_image_path: Path) -> Optional[str]:
        """使用sm.ms免费图床API上传图片（备选方案）
        
        使用sm.ms API（免费，无需注册，但需要登录，限制：单文件5MB）
        
        Args:
            local_image_path: 本地图片路径
            
        Returns:
            图片的URL，如果上传失败返回None
        """
        try:
            print(f"尝试使用sm.ms免费图床上传: {local_image_path.name}")
            
            # 检查文件大小（sm.ms限制5MB）
            file_size_mb = local_image_path.stat().st_size / (1024 * 1024)
            if file_size_mb > 5:
                print(f"⚠️ 图片大小({file_size_mb:.2f}MB)超过sm.ms限制(5MB)")
                return None
            
            # 使用sm.ms API上传（v2需要登录，v1可能不需要）
            with open(local_image_path, 'rb') as f:
                files = {'smfile': f}
                # 尝试使用v1 API（无需登录）
                response = requests.post('https://sm.ms/api/v1/upload', files=files, timeout=30)
            
            if response.status_code == 200:
                result = response.json()
                if result.get('code') == 'success':
                    image_url = result.get('data', {}).get('url')
                    if image_url:
                        print(f"✅ 图片已上传到sm.ms: {image_url}")
                        return image_url
                    else:
                        print(f"⚠️ 上传成功但未获取到URL: {result}")
                else:
                    error_msg = result.get('msg', '未知错误')
                    print(f"⚠️ sm.ms上传失败: {error_msg}")
            else:
                print(f"⚠️ sm.ms API请求失败: HTTP {response.status_code}")
            
            return None
            
        except Exception as e:
            print(f"⚠️ sm.ms上传失败: {e}")
            return None
    
    def crop_grid_image(self, image_path: Path, grid_layout: str, output_dir: Path, prefix: str = "", max_cells: Optional[int] = None) -> List[Path]:
        """裁剪宫格图片为多个9:16的小图（已废弃，现在使用图生图方式生成单独的9:16图片）
        
        注意：此函数已不再使用。现在的工作流程是：
        1. 生成一张大的宫格图片
        2. 参考大图的对应位置，为每个锚点生成单独的9:16图片（图生图）
        
        Args:
            image_path: 宫格图片路径
            grid_layout: 宫格布局，格式为"RxC"（如"3x3"、"4x4"、"5x4"等）
            output_dir: 输出目录
            prefix: 文件名前缀
            max_cells: 最大裁剪单元格数量（如果为None，则裁剪所有单元格）
            
        Returns:
            裁剪后的图片路径列表
        """
        try:
            # 解析网格布局
            if 'x' not in grid_layout:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            parts = grid_layout.split('x')
            if len(parts) != 2:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            try:
                rows = int(parts[0])
                cols = int(parts[1])
            except ValueError:
                raise ValueError(f"网格布局格式错误，行数和列数必须是整数，实际: {grid_layout}")
            
            # 打开图片
            img = Image.open(image_path)
            img_width, img_height = img.size
            
            output_dir.mkdir(parents=True, exist_ok=True)
            cropped_paths = []
            
            cell_width = img_width // cols
            cell_height = img_height // rows
            
            # 计算9:16的比例
            # Seedance要求宽度至少300px，所以需要确保宽度>=300
            target_aspect = 9 / 16
            min_width = 300  # Seedance要求的最小宽度
            
            # 先以高度计算宽度
            target_height = cell_height
            target_width = int(target_height * target_aspect)
            
            # 如果宽度不足300px，需要放大
            if target_width < min_width:
                # 以最小宽度300px为准，重新计算高度
                target_width = min_width
                target_height = int(target_width / target_aspect)
                # 如果高度超过单元格高度，以单元格高度为准，再调整宽度
                if target_height > cell_height:
                    target_height = cell_height
                    target_width = int(target_height * target_aspect)
                    # 如果还是不够300px，说明原始图片太小，需要放大
                    if target_width < min_width:
                        scale = min_width / target_width
                        target_width = min_width
                        target_height = int(target_height * scale)
            
            # 如果计算出的宽度超过了单元格宽度，以宽度为准
            if target_width > cell_width:
                target_width = cell_width
                target_height = int(target_width / target_aspect)
            
            # 计算要裁剪的单元格数量
            total_cells = rows * cols
            cells_to_crop = min(total_cells, max_cells) if max_cells is not None else total_cells
            
            for cell_idx in range(cells_to_crop):
                row = cell_idx // cols
                col = cell_idx % cols
                
                # 计算裁剪区域（居中裁剪）
                left = col * cell_width + (cell_width - target_width) // 2
                top = row * cell_height + (cell_height - target_height) // 2
                right = left + target_width
                bottom = top + target_height
                
                # 裁剪图片
                cropped = img.crop((left, top, right, bottom))
                
                # Seedance要求：宽度≥300px 且 保持9:16比例
                if cropped.width < min_width:
                    # 如果宽度不足，需要放大
                    # 保持9:16比例，以宽度为准
                    new_width = min_width
                    new_height = int(new_width / target_aspect)  # 300 * 16/9 ≈ 533
                    
                    # 检查当前裁剪的图片是否接近9:16比例
                    current_aspect = cropped.width / cropped.height if cropped.height > 0 else 0
                    if abs(current_aspect - target_aspect) < 0.01:
                        # 已经是9:16比例，直接按比例放大
                        cropped = cropped.resize((new_width, new_height), Image.Resampling.LANCZOS)
                    else:
                        # 不是9:16比例，先裁剪到9:16，再放大
                        # 以宽度为准，计算高度
                        target_height_for_width = int(cropped.width / target_aspect)
                        if target_height_for_width <= cropped.height:
                            # 可以裁剪到9:16
                            crop_top = (cropped.height - target_height_for_width) // 2
                            cropped = cropped.crop((0, crop_top, cropped.width, crop_top + target_height_for_width))
                        # 然后放大到目标尺寸
                        cropped = cropped.resize((new_width, new_height), Image.Resampling.LANCZOS)
                
                # 验证最终尺寸和比例
                final_aspect = cropped.width / cropped.height if cropped.height > 0 else 0
                if cropped.width < min_width or abs(final_aspect - target_aspect) > 0.01:
                    print(f"⚠️ 警告：裁剪后图片尺寸 {cropped.width}x{cropped.height} 可能不符合要求")
                
                # 保存
                grid_num = cell_idx + 1
                output_path = output_dir / f"{prefix}grid{grid_num}.png"
                cropped.save(output_path, 'PNG')
                cropped_paths.append(output_path)
                print(f"✅ 裁剪完成: {output_path.name} ({cropped.width}x{cropped.height})")
            
            return cropped_paths
            
        except Exception as e:
            print(f"❌ 图片裁剪失败: {e}")
            return []
    
    def _enhance_image_quality(self, image: Image.Image, use_super_resolution: bool = True) -> Image.Image:
        """增强图片质量（超分辨率处理）
        
        Args:
            image: PIL图片对象
            use_super_resolution: 是否使用超分辨率处理（默认True）
            
        Returns:
            增强后的PIL图片对象
        """
        if not use_super_resolution:
            return image
        
        enhanced = image.copy()
        
        # 1. 轻微锐化（使用UnsharpMask）
        enhanced = enhanced.filter(ImageFilter.UnsharpMask(radius=1, percent=120, threshold=3))
        
        # 2. 增强对比度（轻微提升，避免过度处理）
        enhancer = ImageEnhance.Contrast(enhanced)
        enhanced = enhancer.enhance(1.05)  # 提升5%对比度
        
        # 3. 增强清晰度（锐度）
        enhancer = ImageEnhance.Sharpness(enhanced)
        enhanced = enhancer.enhance(1.1)  # 提升10%锐度
        
        return enhanced
    
    def crop_and_resize_grid_image(self, image_path: Path, grid_layout: str, output_dir: Path, 
                                    target_width: int = 1080, target_height: int = 1920, 
                                    prefix: str = "seq", max_cells: Optional[int] = None,
                                    use_super_resolution: bool = True,
                                    inset_pixels: int = 12) -> List[Dict[str, Any]]:
        """裁剪网格图片为多个9:16的小图，并放大到指定尺寸（默认1080p）
        
        裁剪时对每个小格四边向内做内缩（默认12像素），可去掉格线处的黑边/缝隙，
        避免裁剪出的序列图边缘出现黑框感；内缩后再等比缩放到目标尺寸，输出仍为严格9:16。
        
        Args:
            image_path: 网格图片路径
            grid_layout: 网格布局，格式为"RxC"（如"3x3"、"4x4"、"5x4"等）
            output_dir: 输出目录
            target_width: 目标宽度（默认1080，即1080p）
            target_height: 目标高度（默认1920，即1080p的9:16比例）
            prefix: 文件名前缀（默认"seq"）
            max_cells: 最大裁剪单元格数量（如果为None，则裁剪所有单元格，跳过空位）
            use_super_resolution: 是否使用超分辨率处理提升图片质量（默认True）
            inset_pixels: 每个小格四边向内内缩的像素数（默认12），用于去掉格线黑边/缝隙；设为0则不做内缩
            
        Returns:
            List[Dict]: 每个字典包含 {"sequence": 序列号, "image_path": 路径, "width": 宽度, "height": 高度}
        """
        try:
            # 解析网格布局
            if 'x' not in grid_layout:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            parts = grid_layout.split('x')
            if len(parts) != 2:
                raise ValueError(f"网格布局格式错误，应为'RxC'（如'3x3'），实际: {grid_layout}")
            try:
                rows = int(parts[0])
                cols = int(parts[1])
            except ValueError:
                raise ValueError(f"网格布局格式错误，行数和列数必须是整数，实际: {grid_layout}")
            
            # 打开图片
            img = Image.open(image_path)
            img_width, img_height = img.size
            
            output_dir.mkdir(parents=True, exist_ok=True)
            cropped_results = []
            
            # 使用浮点数精确计算每个单元格的尺寸，避免整数除法导致的精度丢失
            cell_width_float = img_width / cols
            cell_height_float = img_height / rows
            
            # 计算9:16的比例
            target_aspect = target_width / target_height  # 9/16 = 0.5625
            
            # 计算要裁剪的单元格数量
            total_cells = rows * cols
            cells_to_crop = min(total_cells, max_cells) if max_cells is not None else total_cells
            
            for cell_idx in range(cells_to_crop):
                row = cell_idx // cols
                col = cell_idx % cols
                
                # 计算每个单元格的精确边界（使用浮点数，然后四舍五入）
                cell_left = col * cell_width_float
                cell_top = row * cell_height_float
                cell_right = (col + 1) * cell_width_float
                cell_bottom = (row + 1) * cell_height_float
                
                # 单元格的实际尺寸（浮点数）
                actual_cell_width = cell_right - cell_left
                actual_cell_height = cell_bottom - cell_top
                
                # 计算裁剪区域（居中裁剪，保持9:16比例）
                # 先以单元格高度计算宽度
                crop_height = actual_cell_height
                crop_width = crop_height * target_aspect
                
                # 如果计算出的宽度超过单元格宽度，以宽度为准
                if crop_width > actual_cell_width:
                    crop_width = actual_cell_width
                    crop_height = crop_width / target_aspect
                
                # 居中裁剪（使用浮点数计算，然后四舍五入到整数）
                center_x = cell_left + actual_cell_width / 2
                center_y = cell_top + actual_cell_height / 2
                
                left = int(round(center_x - crop_width / 2))
                top = int(round(center_y - crop_height / 2))
                right = int(round(center_x + crop_width / 2))
                bottom = int(round(center_y + crop_height / 2))
                
                # 确保裁剪区域在图片范围内
                left = max(0, min(left, img_width - 1))
                top = max(0, min(top, img_height - 1))
                right = max(left + 1, min(right, img_width))
                bottom = max(top + 1, min(bottom, img_height))
                
                # 四边向内内缩，去掉格线处的黑边/缝隙，避免裁剪图边缘出现黑框感
                if inset_pixels > 0:
                    w, h = right - left, bottom - top
                    need = 2 * inset_pixels
                    if w > need and h > need:
                        left = left + inset_pixels
                        top = top + inset_pixels
                        right = right - inset_pixels
                        bottom = bottom - inset_pixels
                    left = max(0, min(left, img_width - 1))
                    top = max(0, min(top, img_height - 1))
                    right = max(left + 1, min(right, img_width))
                    bottom = max(top + 1, min(bottom, img_height))
                
                # 裁剪图片
                cropped = img.crop((left, top, right, bottom))
                
                # 放大到目标尺寸（使用高质量的重采样算法）
                resized = cropped.resize((target_width, target_height), Image.Resampling.LANCZOS)
                
                # 应用超分辨率处理提升图片质量
                if use_super_resolution:
                    resized = self._enhance_image_quality(resized, use_super_resolution=True)
                    print(f"   ✨ 已应用超分辨率处理提升清晰度")
                
                # 保存
                sequence_num = cell_idx + 1
                output_path = output_dir / f"{prefix}{sequence_num}.png"
                resized.save(output_path, 'PNG', quality=95)
                
                cropped_results.append({
                    "sequence": sequence_num,
                    "image_path": str(output_path.relative_to(self.project_root)),
                    "width": target_width,
                    "height": target_height,
                    "row": row + 1,
                    "col": col + 1
                })
                
                print(f"✅ 裁剪并放大完成: {output_path.name} ({target_width}x{target_height})")
            
            return cropped_results
            
        except Exception as e:
            print(f"❌ 图片裁剪和放大失败: {e}")
            import traceback
            traceback.print_exc()
            return []
    
    # upload_to_qiniu方法已移除，现在使用Base64编码直接传递图片，无需上传
    
    def generate_beatboard(self, episode: str, max_retries: int = 3, poll_interval: int = 5) -> Dict:
        """生成16宫格网格图片（固定4×4布局，共16个锚点，只生成一张图片）"""
        # 加载状态文件（会自动创建或查找run_id）
        self.load_status(episode)
        
        # 获取图片目录（自动创建）
        images_dir = self._get_images_dir(episode, "beatboard")
        images_dir.mkdir(parents=True, exist_ok=True)
        
        prompts = self.parse_beatboard_prompts(episode)
        total_prompts = len(prompts)
        
        key = f"{episode}_beatboard"
        if key not in self.status:
            self.status[key] = {"task": None, "status": "pending", "grid_images": []}
        
        # 检查是否已有完成的任务
        if self.status[key].get("status") == "completed" and self.status[key].get("grid_image_path"):
            print(f"网格图片已完成，跳过生成")
            return {
                "episode": episode,
                "type": "beatboard",
                "status": "completed",
                "grid_images": self.status[key].get("grid_images", [])
            }
        
        # 固定16宫格：4×4布局
        rows, cols = 4, 4
        grid_layout = self.GRID_LAYOUT_16
        total_cells = self.GRID_SIZE_16
        
        print(f"📊 总共 {total_prompts} 个锚点，将生成 1 张 {rows}×{cols}（16宫格）网格图片")
        
        # 合并所有提示词为一张网格图片
        combined_prompt = self._combine_grid_prompts(prompts, grid_layout)
        
        # 创建图片生成任务（只生成一张图片）
        retry_count = 0
        success = False
        task_result = None
        
        while retry_count <= max_retries and not success:
            try:
                print(f"创建网格图片任务（{grid_layout}布局，尝试 {retry_count + 1}/{max_retries + 1}）...")
                task_id = self.create_image_task(combined_prompt, grid_layout=grid_layout)
                print(f"网格图片任务已创建，TaskId: {task_id}")
                
                # 更新状态
                self.status[key]["task_id"] = task_id
                self.status[key]["status"] = "processing"
                self.status[key]["grid_layout"] = grid_layout
                self.status[key]["rows"] = rows
                self.status[key]["cols"] = cols
                self.save_status()
                
                # 轮询等待任务完成
                task_result = self._poll_image_task_until_done(task_id, f"beatboard_{grid_layout}", 100, poll_interval, combined_prompt)
                
                if task_result["status"] == "completed":
                    success = True
                    image_url = task_result.get("image_url")
                    print(f"✅ 网格图片任务完成，图片URL: {image_url}")
                    
                    # 下载网格图片
                    grid_image_path = images_dir / f"beatboard_{grid_layout}.png"
                    if self.download_image(image_url, grid_image_path):
                        print(f"✅ 网格图片已下载: {grid_image_path}")
                        
                        # 保存大图信息
                        self.status[key]["grid_image_url"] = image_url
                        self.status[key]["grid_image_path"] = str(grid_image_path.relative_to(self.project_root))
                        self.status[key]["total_anchors"] = total_prompts
                        
                        # 构建grid_images信息（只记录网格位置，不生成小图片）
                        grid_images = []
                        for anchor_idx in range(total_prompts):
                            anchor_num = anchor_idx + 1
                            row = (anchor_idx // cols) + 1  # 行号（1-based）
                            col = (anchor_idx % cols) + 1  # 列号（1-based）
                            grid_images.append({
                                "anchor": anchor_num,
                                "grid_position": anchor_idx + 1,  # 在网格中的位置（1-N）
                                "row": row,
                                "col": col,
                                "status": "completed"
                            })
                        
                        # 更新状态
                        self.status[key]["task"] = task_result
                        self.status[key]["status"] = "completed"
                        self.status[key]["grid_images"] = grid_images
                        self.save_status()
                        
                        print(f"✅ 网格图片生成完成：1张大图（{rows}×{cols}布局，{total_prompts}个锚点）")
                    else:
                        raise ValueError("图片下载失败")
                else:
                    retry_count += 1
                    if retry_count <= max_retries:
                        print(f"⚠️ 网格图片任务失败，准备重试...")
                        time.sleep(3)
                    
            except Exception as e:
                error_str = str(e)
                print(f"❌ 创建网格图片任务失败: {e}")
                retry_count += 1
                if retry_count <= max_retries:
                    wait_time = 10 if "RequestLimitExceeded" in error_str or "concurrency" in error_str.lower() else 5
                    print(f"准备重试（{retry_count}/{max_retries}），等待 {wait_time} 秒...")
                    time.sleep(wait_time)
                else:
                    self.status[key]["status"] = "failed"
                    self.status[key]["error"] = str(e)
                    self.status[key]["retry_count"] = retry_count
                    self.save_status()
                    raise
        
        # 更新总体状态
        grid_images = self.status[key].get("grid_images", [])
        return {
            "episode": episode,
            "type": "beatboard",
            "status": "completed" if success else "failed",
            "grid_images": grid_images,
            "total_anchors": total_prompts,
            "grid_layout": grid_layout,
            "rows": rows,
            "cols": cols
        }
    
    def _poll_image_task_until_done(self, task_id: str, grid_num: str, max_poll_errors: int, poll_interval: int, prompt: str) -> Dict:
        """轮询图片任务直到完成或失败
        
        Args:
            task_id: 任务ID
            grid_num: 格子编号（用于日志）
            max_poll_errors: 轮询API错误的最大重试次数（默认10次，防止无限等待）
            poll_interval: 轮询间隔（秒）
            prompt: 提示词
        """
        result = {
            "grid": grid_num,
            "task_id": task_id,
            "status": "processing",
            "prompt": prompt
        }
        
        poll_error_count = 0
        max_poll_errors = max_poll_errors if max_poll_errors > 0 else 100  # 默认最多轮询100次（约8分钟）
        
        while poll_error_count < max_poll_errors:
            try:
                status_info = self.get_image_task_status(task_id)
                status = status_info.get("Status", "").upper()
                
                if status == "DONE":
                    image_urls = status_info.get("ImageUrls", [])
                    if image_urls:
                        result["status"] = "completed"
                        result["image_url"] = image_urls[0]
                        result["all_image_urls"] = image_urls
                        return result
                    else:
                        result["status"] = "failed"
                        result["error"] = "任务完成但无图片URL"
                        return result
                
                elif status in ["FAILED", "ERROR"]:
                    result["status"] = "failed"
                    result["error"] = status_info.get("Message", "任务失败")
                    return result
                
                elif status in ["PROCESSING", "PENDING"]:
                    print(f"格子{grid_num}任务处理中，{poll_interval}秒后再次检查...")
                    time.sleep(poll_interval)
                    poll_error_count = 0  # 正常轮询，重置错误计数
                else:
                    print(f"格子{grid_num}任务状态未知: {status}，继续等待...")
                    time.sleep(poll_interval)
                    poll_error_count = 0
                    
            except Exception as e:
                print(f"轮询格子{grid_num}任务状态时出错: {e}")
                poll_error_count += 1
                if poll_error_count < max_poll_errors:
                    time.sleep(poll_interval)
                else:
                    result["status"] = "failed"
                    result["error"] = f"轮询失败（连续错误{poll_error_count}次）: {str(e)}"
                    return result
        
        # 达到最大轮询次数（超时）
        result["status"] = "failed"
        result["error"] = f"轮询超时，已达到最大轮询次数（{max_poll_errors}次）"
        return result
    
    def crop_and_upload_sequences(self, episode: str, target_width: int = 1080, target_height: int = 1920) -> Dict:
        """裁剪16宫格网格图片为序列图片
        
        功能：
        - 直接对生成的16宫格大图进行裁剪，将每个小宫格裁剪出来
        - 每个小宫格保持9:16比例（width:height = 9:16）
        - 放大到目标分辨率（默认1080×1920，即9:16比例）
        - 只裁剪有内容的格子，跳过空位
        
        注意：现在使用Base64编码直接传递图片，无需上传到云存储
        
        Args:
            episode: 集数标识
            target_width: 目标宽度（默认1080，即1080p）
            target_height: 目标高度（默认1920，9:16比例）
            
        Returns:
            包含所有序列图片信息的字典
        """
        # 加载状态文件
        self.load_status(episode)
        
        # 检查网格图片是否已完成
        beatboard_key = f"{episode}_beatboard"
        if beatboard_key not in self.status or self.status[beatboard_key].get("status") != "completed":
            raise ValueError(f"请先完成网格图片生成（/generate-beatboard {episode}）")
        
        grid_image_path = self.status[beatboard_key].get("grid_image_path")
        if not grid_image_path:
            raise ValueError(f"网格图片路径不存在")
        
        grid_layout = self.status[beatboard_key].get("grid_layout", "4x4")
        grid_images = self.status[beatboard_key].get("grid_images", [])
        # 只计算有锚点的（排除空位）
        # 空位的判断：如果grid_images中有anchor字段，且anchor <= total_anchors，则是有内容的
        # 或者根据节拍拆解文件中的锚点数量来判断
        total_anchors = self.status[beatboard_key].get("total_anchors", len(grid_images))
        # 从节拍拆解文件中读取实际锚点数量
        try:
            breakdown_file = self.project_root / "outputs" / f"beat-breakdown-{episode}.md"
            if breakdown_file.exists():
                with open(breakdown_file, 'r', encoding='utf-8') as f:
                    content = f.read()
                    # 查找"锚点总数"行
                    import re
                    match = re.search(r'\*\*锚点总数\*\*：\s*(\d+)', content)
                    if match:
                        total_anchors = int(match.group(1))
        except Exception as e:
            print(f"⚠️ 无法读取节拍拆解文件，使用默认值: {e}")
        
        print(f"📊 开始裁剪网格图片：{grid_layout}布局，共{total_anchors}个锚点")
        
        # 获取输出目录
        images_dir = self._get_images_dir(episode, "sequence")
        images_dir.mkdir(parents=True, exist_ok=True)
        
        # 构建完整路径
        grid_image_full_path = self.project_root / grid_image_path
        
        if not grid_image_full_path.exists():
            raise ValueError(f"网格图片文件不存在: {grid_image_full_path}")
        
        # 裁剪并放大（默认每格四边内缩12像素，去掉格线黑边/缝隙，避免裁剪后序列图边缘出现黑框）
        cropped_results = self.crop_and_resize_grid_image(
            grid_image_full_path,
            grid_layout,
            images_dir,
            target_width=target_width,
            target_height=target_height,
            prefix="seq",
            max_cells=total_anchors,  # 只裁剪有锚点的格子（跳过空位）
            inset_pixels=12
        )
        
        if not cropped_results:
            raise ValueError("裁剪失败，未生成任何图片")
        
        print(f"✅ 裁剪完成，共{len(cropped_results)}张图片")
        
        # 更新状态文件（现在使用Base64编码，无需上传）
        for result in cropped_results:
            sequence_num = result["sequence"]
            
            # 更新状态文件
            key = f"{episode}_sequence_{sequence_num}"
            if key not in self.status:
                self.status[key] = {}
            self.status[key]["status"] = "completed"
            self.status[key]["image_path"] = result["image_path"]
            # image_url字段保留为空，因为现在使用Base64编码，直接从本地路径读取
            self.status[key]["image_url"] = None
            self.status[key]["width"] = target_width
            self.status[key]["height"] = target_height
        
        self.save_status()
        
        return {
            "episode": episode,
            "type": "crop_and_upload",
            "total": len(cropped_results),
            "uploaded": len(cropped_results),  # 所有图片都已准备好（使用Base64）
            "results": cropped_results
        }
    
    def generate_sequence(self, episode: str, sequence_num: Optional[int] = None, max_retries: int = 3, poll_interval: int = 5) -> Dict:
        """生成序列图片（为每个序列生成1张9:16图片，参考大图的对应位置，保持和大图相应部分完全一样）
        
        Args:
            episode: 集数标识
            sequence_num: 指定序列号，如果为None则生成所有序列（序列数量=锚点总数）
            max_retries: 失败任务的最大重试次数（默认3次）
            poll_interval: 轮询间隔（秒，默认5秒）
        """
        # 加载状态文件（会自动创建或查找run_id）
        self.load_status(episode)
        
        # 检查网格图片是否已完成
        beatboard_key = f"{episode}_beatboard"
        if beatboard_key not in self.status or self.status[beatboard_key].get("status") != "completed":
            raise ValueError(f"请先完成网格图片生成（/generate-beatboard {episode}）")
        
        grid_images = self.status[beatboard_key].get("grid_images", [])
        if len(grid_images) == 0:
            raise ValueError(f"网格图片不完整，未找到任何图片")
        
        total_anchors = len(grid_images)
        grid_layout = self.status[beatboard_key].get("grid_layout", "3x3")
        rows = self.status[beatboard_key].get("rows", 3)
        cols = self.status[beatboard_key].get("cols", 3)
        print(f"📊 网格状态：共 {total_anchors} 个锚点，使用 {grid_layout} 网格布局（{rows}行×{cols}列）")
        
        # 获取图片目录（自动创建）
        images_dir = self._get_images_dir(episode, "sequence")
        images_dir.mkdir(parents=True, exist_ok=True)
        
        sequences = self.parse_sequence_prompts(episode, sequence_num)
        all_tasks = []
        
        for seq_num, prompt in sequences.items():
            if seq_num < 1:
                print(f"⚠️ 序列号{seq_num}无效，跳过")
                continue
            
            # 找到对应的锚点信息（seq_num对应锚点编号）
            anchor_info = None
            for img_info in grid_images:
                if img_info.get("anchor") == seq_num:
                    anchor_info = img_info
                    break
            
            if not anchor_info:
                raise ValueError(f"序列{seq_num}（锚点{seq_num}）对应的网格图片未找到")
            
            # 获取对应的网格位置信息
            grid_row = anchor_info.get("row", ((seq_num - 1) // cols) + 1)  # 行号（1-based）
            grid_col = anchor_info.get("col", ((seq_num - 1) % cols) + 1)   # 列号（1-based）
            grid_position = anchor_info.get("grid_position", seq_num)  # 在网格中的位置（1-N）
            
            # 查找网格整体图片URL
            reference_image_url = self.status[beatboard_key].get("grid_image_url")
            if not reference_image_url:
                raise ValueError(f"网格整体图片未生成或URL不存在，请先完成16宫格网格图片生成")
            
            print(f"序列{seq_num}（锚点{seq_num}）将参考网格的第{grid_row}行第{grid_col}列（位置{grid_position}）")
            print(f"参考图片URL: {reference_image_url[:60]}...")
            
            key = f"{episode}_sequence_{seq_num}"
            if key not in self.status:
                self.status[key] = {"task": None, "status": "pending", "grid_images": []}
            
            # 检查是否已完成
            if self.status[key].get("status") == "completed" and self.status[key].get("image_path"):
                print(f"序列{seq_num}已完成，跳过")
                all_tasks.append({
                    "sequence": seq_num,
                    "status": "completed",
                    "image_path": self.status[key]["image_path"],
                    "image_url": self.status[key].get("image_url")
                })
                continue
            
            # 为序列生成1张9:16图片（参考大图的对应位置，保持和大图相应部分完全一样）
            seq_image_path = images_dir / f"seq{seq_num}.png"
            
            # 获取该序列的提示词（从sequences字典中获取，但实际不会使用，因为使用简化提示词）
            # 注意：当使用reference_grid_position时，create_image_task会使用简化提示词，忽略这里的prompt
            sequence_prompt = prompt  # 从sequences字典中获取的提示词
            
            # 创建单独的9:16图片生成任务（参考大图的对应位置）
            print(f"  生成序列{seq_num}的图片（参考大图第{grid_row}行第{grid_col}列）...")
            
            retry_count = 0
            success = False
            
            while retry_count <= max_retries and not success:
                try:
                    task_id = self.create_image_task(
                        sequence_prompt,
                        reference_image=reference_image_url,
                        reference_grid_position={"row": grid_row, "col": grid_col, "grid_layout": grid_layout}
                    )
                    
                    # 轮询等待任务完成
                    task_result = self._poll_image_task_until_done(
                        task_id,
                        f"seq{seq_num}",
                        100,
                        poll_interval,
                        sequence_prompt
                    )
                    
                    if task_result["status"] == "completed":
                        success = True
                        image_url = task_result.get("image_url")
                        
                        # 下载图片
                        if self.download_image(image_url, seq_image_path):
                            # 更新状态
                            self.status[key]["status"] = "completed"
                            self.status[key]["image_path"] = str(seq_image_path.relative_to(self.project_root))
                            self.status[key]["image_url"] = image_url
                            self.status[key]["task"] = task_result
                            self.save_status()
                            
                            print(f"✅ 序列{seq_num}图片完成")
                            
                            all_tasks.append({
                                "sequence": seq_num,
                                "status": "completed",
                                "image_path": str(seq_image_path.relative_to(self.project_root)),
                                "image_url": image_url
                            })
                        else:
                            raise ValueError("图片下载失败")
                    else:
                        retry_count += 1
                        if retry_count <= max_retries:
                            print(f"⚠️ 序列{seq_num}图片任务失败，准备重试...")
                            time.sleep(3)
                        else:
                            self.status[key]["status"] = "failed"
                            self.status[key]["error"] = task_result.get("error", "未知错误")
                            self.save_status()
                            all_tasks.append({
                                "sequence": seq_num,
                                "status": "failed",
                                "error": task_result.get("error", "未知错误")
                            })
                            
                except Exception as e:
                    error_str = str(e)
                    print(f"❌ 创建序列{seq_num}图片任务失败: {e}")
                    retry_count += 1
                    if retry_count <= max_retries:
                        wait_time = 10 if "RequestLimitExceeded" in error_str or "concurrency" in error_str.lower() else 5
                        print(f"准备重试（{retry_count}/{max_retries}），等待 {wait_time} 秒...")
                        time.sleep(wait_time)
                    else:
                        self.status[key]["status"] = "failed"
                        self.status[key]["error"] = str(e)
                        self.save_status()
                        all_tasks.append({
                            "sequence": seq_num,
                            "status": "failed",
                            "error": str(e)
                        })
                
                # 每个序列之间稍作延迟，避免API限流
                if seq_num < max(sequences.keys()):
                    time.sleep(1)
        
        self.save_status()
        
        completed_count = sum(1 for t in all_tasks if t.get("status") == "completed")
        failed_count = sum(1 for t in all_tasks if t.get("status") == "failed")
        
        return {
            "episode": episode,
            "type": "sequence",
            "tasks": all_tasks,
            "summary": {
                "total": len(sequences),
                "completed": completed_count,
                "failed": failed_count
            }
        }
    
    def generate_video(self, episode: str, sequence_num: Optional[int] = None, max_retries: int = 3) -> Dict:
        """生成视频（首帧生视频，使用序列图片作为首帧）
        
        Args:
            episode: 集数标识
            sequence_num: 序列号，如果为None则生成所有序列的视频；如果指定，则生成该序列的视频
            max_retries: 失败任务的最大重试次数（默认3次）
        """
        # 加载状态文件（会自动创建或查找run_id）
        self.load_status(episode)
        
        # 获取视频目录（自动创建）
        videos_dir = self._get_videos_dir(episode)
        videos_dir.mkdir(parents=True, exist_ok=True)
        
        if sequence_num is None:
            # 生成所有相邻序列之间的视频
            return self._generate_all_videos(episode, max_retries)
        
        # 生成指定序列的视频
        return self._generate_single_video(episode, sequence_num, max_retries)
    
    def _generate_single_video(self, episode: str, sequence_num: int, max_retries: int = 3) -> Dict:
        """生成单个视频（首帧生视频，使用序列X的图片作为首帧）
        
        Args:
            episode: 集数标识
            sequence_num: 序列号（作为首帧）
            max_retries: 最大重试次数
        """
        key = f"{episode}_video_{sequence_num}"
        
        # 检查是否已有任务
        if key in self.status:
            existing = self.status[key]
            if existing.get("status") == "completed" and existing.get("video_url"):
                print(f"序列{sequence_num}的视频已完成，跳过")
                return {"episode": episode, "type": "video", "sequence": sequence_num, "task_id": existing.get("task_id"), "status": "completed"}
        
        # 获取序列的图片
        sequence_key = f"{episode}_sequence_{sequence_num}"
        
        if sequence_key not in self.status:
            raise ValueError(f"序列{sequence_num}的图片未生成，请先执行 crop-and-upload 命令")
        
        if self.status[sequence_key].get("status") != "completed":
            raise ValueError(f"序列{sequence_num}的图片未完成")
        
        # 获取首帧图片信息
        start_image_info = {
            "image_path": self.status[sequence_key].get("image_path"),
            "image_url": self.status[sequence_key].get("image_url")
        }
        
        # 获取首帧图片路径
        start_image_path = self.project_root / start_image_info.get("image_path", "")
        
        if not start_image_path.exists():
            raise ValueError(f"序列{sequence_num}的首帧图片文件不存在: {start_image_path}")
        
        # 优先使用本地图片路径转换为Base64，避免URL访问问题
        # 如果本地图片存在，直接使用本地路径（会自动转换为Base64）
        # 否则尝试使用URL
        first_frame_image = str(start_image_path)  # 优先使用本地路径
        
        # 获取图片URL（作为备选）
        first_frame_url = start_image_info.get("image_url")
        
        print(f"使用首帧生视频: 序列{sequence_num}")
        if start_image_path.exists():
            print(f"首帧图片: {start_image_path.name} (使用Base64编码)")
        elif first_frame_url:
            print(f"首帧URL: {first_frame_url[:60]}...")
        
        # 解析动态提示词（序列sequence_num到sequence_num+1）
        motion_prompts = self.parse_motion_prompts(episode, sequence_num)
        
        if sequence_num not in motion_prompts:
            raise ValueError(f"序列{sequence_num}的动态提示词不存在")
        
        # 获取动态提示词和时长（现在每个序列只有1个动态提示词）
        video_data = motion_prompts[sequence_num][0]  # 每个序列只有1个动态提示词
        motion_prompt = video_data.get("prompt", "") if isinstance(video_data, dict) else video_data
        duration = video_data.get("duration", 5) if isinstance(video_data, dict) else 5
        # 确保 duration 不是 None，并且是整数
        if duration is None:
            duration = 5
        try:
            duration = int(duration)
        except (ValueError, TypeError):
            duration = 5
        
        # 创建视频任务（首帧生视频，带重试）
        # 优先使用Base64编码（如果本地图片存在）
        if max_retries is None:
            max_retries = 3
        retry_count = 0
        while retry_count <= max_retries:
            try:
                print(f"创建序列{sequence_num}的视频任务（时长{duration}秒，尝试 {retry_count + 1}/{max_retries + 1}）...")
                task_id = self.create_video_task(motion_prompt, first_frame_image, None, duration, use_base64=True)
                print(f"序列{sequence_num}的视频任务已创建，task_id: {task_id}")
                
                if key not in self.status:
                    self.status[key] = {
                        "task_id": task_id, 
                        "status": "processing", 
                        "first_frame_url": first_frame_url,
                        "sequence": sequence_num,
                        "video_url": None,
                        "local_path": None,
                        "retry_count": 0
                    }
                else:
                    self.status[key]["task_id"] = task_id
                    self.status[key]["status"] = "processing"
                    if "retry_count" not in self.status[key]:
                        self.status[key]["retry_count"] = 0
                
                self.save_status()
                
                return {"episode": episode, "type": "video", "sequence": sequence_num, "task_id": task_id}
                
            except Exception as e:
                print(f"❌ 创建序列{sequence_num}的视频任务失败: {e}")
                retry_count += 1
                if retry_count <= max_retries:
                    print(f"准备重试（{retry_count}/{max_retries}）...")
                    time.sleep(3)
                else:
                    if key not in self.status:
                        self.status[key] = {"task_id": "", "status": "failed", "error": str(e), "retry_count": retry_count}
                    else:
                        self.status[key]["status"] = "failed"
                        self.status[key]["error"] = str(e)
                    self.save_status()
                    raise
    
    def _poll_and_download_video(self, episode: str, sequence_num: int, task_id: str, status_key: str, poll_interval: int = 10, max_poll_count: int = 60):
        """轮询视频任务状态，完成后自动下载
        
        Args:
            episode: 集数标识
            sequence_num: 序列号（首帧）
            task_id: 任务ID
            status_key: 状态文件中的key
            poll_interval: 轮询间隔（秒）
            max_poll_count: 最大轮询次数
        """
        poll_count = 0
        while poll_count < max_poll_count:
            try:
                status_info = self.get_video_task_status(task_id)
                
                # 从返回的字典中获取状态和视频URL
                status = status_info.get('status', '').lower() if isinstance(status_info, dict) else ''
                
                # 视频URL在content.video_url中
                video_url = None
                if isinstance(status_info, dict):
                    content = status_info.get('content', {})
                    if isinstance(content, dict):
                        video_url = content.get('video_url') or content.get('videoUrl')
                
                # 检查是否完成（注意：Seedance API返回的是"succeeded"，不是"completed"）
                if status and (status in ['succeeded', 'completed', 'done', 'success']):
                    if video_url:
                        # 下载视频
                        videos_dir = self._get_videos_dir(episode)
                        video_filename = f"{episode}_seq{sequence_num}.mp4"
                        video_path = videos_dir / video_filename
                        
                        if self.download_video(video_url, video_path):
                            # 更新状态
                            if status_key in self.status:
                                self.status[status_key]["status"] = "completed"
                                self.status[status_key]["video_url"] = video_url
                                self.status[status_key]["local_path"] = str(video_path.relative_to(self.project_root))
                            self.save_status()
                            return
                    else:
                        print(f"⚠️ 序列{sequence_num}的视频任务完成但无视频URL")
                        if status_key in self.status:
                            self.status[status_key]["status"] = "completed"
                            self.status[status_key]["error"] = "任务完成但无视频URL"
                        self.save_status()
                        return
                
                elif status and status.lower() in ['failed', 'error', 'fail']:
                    error_msg = "任务失败"
                    if isinstance(status_info, dict):
                        error_msg = status_info.get('message') or status_info.get('error', error_msg)
                    print(f"❌ 序列{sequence_num}的视频任务失败: {error_msg}")
                    if status_key in self.status:
                        self.status[status_key]["status"] = "failed"
                        self.status[status_key]["error"] = error_msg
                    self.save_status()
                    return
                
                # 继续轮询
                poll_count += 1
                if poll_count % 6 == 0:  # 每6次（约1分钟）打印一次进度
                    print(f"序列{sequence_num}的视频处理中... ({poll_count * poll_interval}秒)")
                time.sleep(poll_interval)
                
            except Exception as e:
                print(f"轮询序列{sequence_num}的视频任务状态时出错: {e}")
                poll_count += 1
                if poll_count < max_poll_count:
                    time.sleep(poll_interval)
                else:
                    print(f"⚠️ 序列{sequence_num}的视频轮询超时")
                    if status_key in self.status:
                        self.status[status_key]["status"] = "timeout"
                        self.status[status_key]["error"] = "轮询超时"
                    self.save_status()
                    return
        
        # 达到最大轮询次数
        print(f"⚠️ 序列{sequence_num}的视频轮询超时（{max_poll_count * poll_interval}秒）")
        if status_key in self.status:
            self.status[status_key]["status"] = "timeout"
            self.status[status_key]["error"] = f"轮询超时（{max_poll_count * poll_interval}秒）"
        self.save_status()
    
    def _generate_sequence_all_videos(self, episode: str, sequence_num: int, max_retries: int) -> Dict:
        """生成指定序列所有视频（3个视频，对应4张图片之间的3个间隔：1-2、2-3、3-4）"""
        results = []
        for video_num in range(1, 4):  # 1-3
            try:
                result = self._generate_single_video(episode, sequence_num, video_num, max_retries)
                results.append(result)
                # 视频之间稍作延迟
                if video_num < 3:
                    time.sleep(2)
            except Exception as e:
                print(f"序列{sequence_num}视频{video_num}生成失败: {e}")
                results.append({
                    "episode": episode,
                    "type": "video",
                    "sequence": sequence_num,
                    "video_num": video_num,
                    "status": "failed",
                    "error": str(e)
                })
        
        return {"episode": episode, "type": "videos", "sequence": sequence_num, "results": results}
    
    def _generate_all_videos(self, episode: str, max_retries: int) -> Dict:
        """生成所有序列的视频（首帧生视频，每个序列生成1个视频）"""
        # 查找所有已完成的序列
        sequences = {}
        for key in self.status.keys():
            if key.startswith(f"{episode}_sequence_"):
                seq_num = int(key.split("_")[-1])
                seq_data = self.status[key]
                if seq_data.get("status") == "completed":
                    sequences[seq_num] = seq_data
        
        if not sequences:
            raise ValueError(f"没有找到已完成的序列，请先执行 crop-and-upload {episode} 命令生成序列图片")
        
        total_sequences = len(sequences)
        total_videos = total_sequences  # 每个序列生成1个视频
        print(f"📊 将生成 {total_sequences} 个序列的视频（首帧生视频），共 {total_videos} 个视频（序列1, 序列2, ..., 序列{total_sequences}）")
        
        all_results = []
        for seq_num in sorted(sequences.keys()):
            try:
                # 生成该序列的视频
                result = self._generate_single_video(episode, seq_num, max_retries)
                all_results.append(result)
                # 序列之间稍作延迟
                if seq_num < max(sequences.keys()):
                    time.sleep(2)
            except Exception as e:
                print(f"序列{seq_num}的视频生成失败: {e}")
                all_results.append({
                    "episode": episode,
                    "type": "video",
                    "sequence": seq_num,
                    "status": "failed",
                    "error": str(e)
                })
        
        return {"episode": episode, "type": "all_videos", "results": all_results}
    
    def check_and_download_videos(self, episode: str, poll_interval: int = 10, max_poll_count: int = 60) -> Dict:
        """检查所有视频任务状态，持续轮询并下载已完成的视频
        
        Args:
            episode: 集数标识
            poll_interval: 轮询间隔（秒）
            max_poll_count: 最大轮询次数（默认60次，即10分钟）
            
        Returns:
            下载结果统计
        """
        # 加载状态文件（会自动创建或查找run_id）
        self.load_status(episode)
        
        # 获取视频目录（自动创建）
        videos_dir = self._get_videos_dir(episode)
        videos_dir.mkdir(parents=True, exist_ok=True)
        
        video_keys = [key for key in self.status.keys() if key.startswith(f"{episode}_video_")]
        
        if not video_keys:
            return {"episode": episode, "total": 0, "downloaded": 0, "processing": 0, "failed": 0}
        
        results = {"downloaded": 0, "processing": 0, "failed": 0, "total": len(video_keys)}
        poll_count = 0
        
        # 持续轮询直到所有视频都下载完成或达到最大轮询次数
        while poll_count < max_poll_count:
            all_done = True
            poll_count += 1
            
            for key in sorted(video_keys):
                video_data = self.status[key]
                status = video_data.get("status", "processing")
                task_id = video_data.get("task_id")
                video_url = video_data.get("video_url")
                local_path = video_data.get("local_path")
                
                # 如果已有本地文件，跳过
                if local_path and (self.project_root / local_path).exists():
                    continue
                
                # 如果已完成但未下载
                if status == "completed" and video_url and not local_path:
                    # 解析序列号（key格式：ep1_video_1，表示序列1的视频）
                    parts = key.split("_")
                    if len(parts) >= 3:
                        seq_num = int(parts[2])
                        video_filename = f"{episode}_seq{seq_num}.mp4"
                        video_path = videos_dir / video_filename
                        
                        if self.download_video(video_url, video_path):
                            video_data["local_path"] = str(video_path.relative_to(self.project_root))
                            self.save_status()
                            print(f"✅ 视频下载完成: {video_filename}")
                            results["downloaded"] += 1
                        continue
                
                # 如果还在处理中，轮询状态
                if status == "processing" and task_id:
                    all_done = False
                    try:
                        status_info = self.get_video_task_status(task_id)
                        
                        # 从返回的字典中获取状态和视频URL
                        status_value = status_info.get('status', '').lower() if isinstance(status_info, dict) else ''
                        
                        # 视频URL在content.video_url中
                        video_url_new = None
                        if isinstance(status_info, dict):
                            content = status_info.get('content', {})
                            if isinstance(content, dict):
                                video_url_new = content.get('video_url') or content.get('videoUrl')
                        
                        # 检查是否完成（注意：Seedance API返回的是"succeeded"）
                        if status_value and (status_value in ['succeeded', 'completed', 'done', 'success']):
                            if video_url_new:
                                # 下载视频
                                parts = key.split("_")
                                if len(parts) >= 3:
                                    seq_num = int(parts[2])
                                    video_filename = f"{episode}_seq{seq_num}.mp4"
                                    video_path = videos_dir / video_filename
                                    
                                    if self.download_video(video_url_new, video_path):
                                        video_data["status"] = "completed"
                                        video_data["video_url"] = video_url_new
                                        video_data["local_path"] = str(video_path.relative_to(self.project_root))
                                        self.save_status()
                                        print(f"✅ 视频下载完成: {video_filename}")
                                        results["downloaded"] += 1
                                        continue
                            else:
                                print(f"⚠️ {key}任务完成但无视频URL")
                                video_data["status"] = "failed"
                                video_data["error"] = "任务完成但无视频URL"
                                self.save_status()
                                results["failed"] += 1
                        elif status_value and status_value.lower() in ['failed', 'error', 'fail']:
                            # 任务失败
                            error_msg = status_info.get('message') or status_info.get('error', '任务失败')
                            print(f"❌ {key}任务失败: {error_msg}")
                            video_data["status"] = "failed"
                            video_data["error"] = error_msg
                            self.save_status()
                            results["failed"] += 1
                        else:
                            # 还在处理中
                            if poll_count % 6 == 0:  # 每6次（约1分钟）打印一次进度
                                print(f"⏳ {key}处理中... (已轮询{poll_count * poll_interval}秒)")
                    except Exception as e:
                        print(f"⚠️ 轮询{key}状态时出错: {e}")
                        # 继续处理其他任务
                
                # 如果任务状态为failed，不再处理
                elif status == "failed":
                    results["failed"] += 1
            
            # 检查是否所有视频都已下载
            all_downloaded = True
            for key in video_keys:
                video_data = self.status[key]
                local_path = video_data.get("local_path")
                if not (local_path and (self.project_root / local_path).exists()):
                    all_downloaded = False
                    break
            
            if all_downloaded:
                print(f"✅ 所有视频已下载完成！")
                break
            
            # 如果还有任务在处理，继续轮询
            if all_done or poll_count < max_poll_count:
                time.sleep(poll_interval)
        
        # 最终统计
        results["episode"] = episode
        results["poll_count"] = poll_count
        results["total_poll_time"] = poll_count * poll_interval
        return results
    
    def check_generation_status(self, episode: str) -> Dict:
        """检查生成任务状态"""
        # 加载状态文件（会自动创建或查找run_id）
        self.load_status(episode)
        
        status_info = {
            "episode": episode,
            "run_id": self._get_or_create_run_id(episode),
            "beatboard": {"status": "not_started", "tasks": []},
            "sequences": {},
            "videos": {}
        }
        
        # 检查网格大图
        beatboard_key = f"{episode}_beatboard"
        if beatboard_key in self.status:
            status_info["beatboard"] = self.status[beatboard_key]
        
        # 检查序列图片（从网格大图裁剪）
        for key, value in self.status.items():
            if key.startswith(f"{episode}_sequence_"):
                seq_num = int(key.split("_")[-1])
                status_info["sequences"][seq_num] = value
        
        # 检查视频（格式：ep1_video_{序列号}_{视频编号}）
        for key, value in self.status.items():
            if key.startswith(f"{episode}_video_"):
                parts = key.split("_")
                if len(parts) == 4:  # ep1_video_1_1 格式（序列号_视频编号）
                    seq_num = int(parts[2])
                    video_num = int(parts[3])
                    if seq_num not in status_info["videos"]:
                        status_info["videos"][seq_num] = {}
                    status_info["videos"][seq_num][video_num] = value
        
        return status_info
    
    def _get_video_duration_seconds(self, video_path: Path) -> float:
        """使用 ffprobe 获取视频时长（秒）。"""
        try:
            result = subprocess.run(
                [
                    'ffprobe',
                    '-v', 'error',
                    '-show_entries', 'format=duration',
                    '-of', 'default=noprint_wrappers=1:nokey=1',
                    str(video_path),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            return float(result.stdout.strip())
        except (subprocess.CalledProcessError, ValueError, FileNotFoundError) as e:
            raise ValueError(f"无法获取视频时长 {video_path}: {e}") from e

    def _build_concat_with_xfade_cmd(
        self,
        video_files: List[Path],
        output_file: Path,
        crossfade_seconds: float,
    ) -> List[str]:
        """构建带 xfade 交叉淡化的 ffmpeg 命令（多输入 + filter_complex）。"""
        durations = []
        for vf in video_files:
            d = self._get_video_duration_seconds(vf)
            if d < crossfade_seconds:
                raise ValueError(
                    f"视频 {vf.name} 时长 {d:.2f}s 小于交叉淡化时长 {crossfade_seconds}s，请减小 --crossfade 或跳过该片段"
                )
            durations.append(d)
        # 计算每个 xfade 的 offset：第 i 段与第 i+1 段过渡开始时，第一路已播放的时间
        # offset_i = sum(durations[0:i+1]) - (i+1)*crossfade_seconds
        offsets = []
        s = 0.0
        for i in range(len(durations) - 1):
            s += durations[i]
            offsets.append(s - (i + 1) * crossfade_seconds)
        # 构建 filter_complex：视频链 [0][1]xfade -> [v1], [v1][2]xfade -> [v2], ...
        # 音频链 [0:a][1:a]acrossfade -> [a1], [a1][2:a]acrossfade -> [a2], ...
        video_filters = []
        audio_filters = []
        for i in range(len(video_files) - 1):
            if i == 0:
                in_v = "[0:v]"
                in_a = "[0:a]"
            else:
                in_v = f"[v{i}]"
                in_a = f"[a{i}]"
            next_idx = i + 1
            off = offsets[i]
            # 不指定 transition，使用 xfade 默认（fade）；部分 ffmpeg 下 transition=fade 会报错 "No such filter: ''"
            video_filters.append(
                f"{in_v}[{next_idx}:v]xfade=duration={crossfade_seconds}:offset={off}[v{next_idx}]"
            )
            audio_filters.append(
                f"{in_a}[{next_idx}:a]acrossfade=d={crossfade_seconds}[a{next_idx}]"
            )
        last_i = len(video_files) - 1
        # 不再在 filter_complex 中使用 format=yuv420p（部分 ffmpeg 会报 "No such filter: ''"），
        # 改为用编码器 -pix_fmt yuv420p 保证输出兼容性
        # 音频链最后输出为 [a{last_i}]
        # 注意：分号后不要加空格，否则 ffmpeg 可能解析出空滤镜名 "No such filter: ''"
        filter_complex = ";".join(video_filters) + ";" + ";".join(audio_filters)
        # 构建命令：-i 每个文件，-filter_complex，-map [v{last_i}] -map [a{N}]
        cmd = ["ffmpeg"]
        for vf in video_files:
            cmd.extend(["-i", str(vf)])
        cmd.extend([
            "-filter_complex", filter_complex,
            "-map", f"[v{last_i}]",
            "-map", f"[a{last_i}]",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "medium",
            "-crf", "23",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            "-y",
            str(output_file),
        ])
        return cmd

    def concat_videos(self, episode: str, crossfade_seconds: float = 0.5) -> Dict:
        """使用 ffmpeg 将所有视频按顺序合成为一个完整视频。
        
        默认使用重新编码并开启 0.5 秒交叉淡化，消除交界跳变且切换顺滑；
        传入 crossfade_seconds=0 可改为硬切（仅重新编码，无淡化）。
        
        Args:
            episode: 集数标识
            crossfade_seconds: 相邻片段之间的交叉淡化时长（秒），默认 0.5；0 表示硬切
            
        Returns:
            包含合成结果的字典
        """
        # 加载状态文件
        self.load_status(episode)
        
        # 获取视频目录
        videos_dir = self._get_videos_dir(episode)
        videos_dir.mkdir(parents=True, exist_ok=True)
        
        # 查找所有已下载的视频文件
        video_keys = [key for key in self.status.keys() if key.startswith(f"{episode}_video_")]
        if not video_keys:
            raise ValueError(f"未找到任何视频任务，请先执行 generate-video 和 download-videos 命令")
        
        # 收集所有视频文件路径，按序列号数字排序（而不是字符串排序）
        # 格式：ep1_video_1, ep1_video_2, ... ep1_video_12
        # 需要按照序列号排序
        def get_sequence_number(key):
            """从key中提取序列号，用于排序"""
            # key格式：ep1_video_1，提取序列号
            parts = key.split('_')
            if len(parts) >= 3:
                try:
                    return int(parts[2])  # 提取序列号
                except (ValueError, IndexError):
                    return 0
            return 0
        
        # 按照序列号数字排序
        sorted_keys = sorted(video_keys, key=get_sequence_number)
        
        video_files = []
        for key in sorted_keys:
            video_data = self.status[key]
            local_path = video_data.get("local_path")
            if local_path:
                full_path = self.project_root / local_path
                if full_path.exists():
                    video_files.append(full_path)
                else:
                    print(f"⚠️ 警告：视频文件不存在: {full_path}")
            else:
                print(f"⚠️ 警告：视频 {key} 未下载")
        
        if not video_files:
            raise ValueError(f"未找到任何已下载的视频文件，请先执行 download-videos 命令")
        
        print(f"📊 找到 {len(video_files)} 个视频文件，准备合成...")
        
        # 创建临时文件列表（ffmpeg concat需要）
        concat_list_file = videos_dir / "concat_list.txt"
        with open(concat_list_file, 'w', encoding='utf-8') as f:
            for video_file in video_files:
                # 使用绝对路径，并转义特殊字符
                abs_path = video_file.resolve()
                # ffmpeg concat格式：file '路径'
                f.write(f"file '{abs_path}'\n")
        
        # 输出文件路径
        output_file = videos_dir / f"{episode}_complete.mp4"
        
        print(f"🎬 开始合成视频...")
        print(f"   输入文件数: {len(video_files)}")
        print(f"   输出文件: {output_file.name}")
        if crossfade_seconds > 0:
            print(f"   交叉淡化: {crossfade_seconds} 秒（切换更顺滑）")
        else:
            print(f"   模式: 重新编码（消除交界异样，无交叉淡化）")
        
        try:
            if crossfade_seconds > 0 and len(video_files) >= 2:
                # 使用 xfade + acrossfade 做交叉淡化，需重新编码
                ffmpeg_cmd = self._build_concat_with_xfade_cmd(
                    video_files, output_file, crossfade_seconds
                )
            else:
                # 仅重新编码，不用 -c copy，避免交界处关键帧/编码不一致导致的跳变
                ffmpeg_cmd = [
                    'ffmpeg',
                    '-f', 'concat',
                    '-safe', '0',
                    '-i', str(concat_list_file),
                    '-c:v', 'libx264',
                    '-preset', 'medium',
                    '-crf', '23',
                    '-c:a', 'aac',
                    '-b:a', '128k',
                    '-movflags', '+faststart',
                    '-y',
                    str(output_file),
                ]
            
            result = subprocess.run(
                ffmpeg_cmd,
                capture_output=True,
                text=True,
                check=True,
                timeout=3600,
            )
            
            # 检查输出文件是否存在
            if output_file.exists():
                file_size_mb = output_file.stat().st_size / (1024 * 1024)
                print(f"✅ 视频合成完成: {output_file.name} ({file_size_mb:.2f} MB)")
                
                # 更新状态文件
                concat_key = f"{episode}_concatenated"
                if concat_key not in self.status:
                    self.status[concat_key] = {}
                self.status[concat_key]["status"] = "completed"
                self.status[concat_key]["output_path"] = str(output_file.relative_to(self.project_root))
                self.status[concat_key]["total_videos"] = len(video_files)
                self.status[concat_key]["file_size_mb"] = file_size_mb
                self.save_status()
                
                return {
                    "episode": episode,
                    "type": "concatenated",
                    "status": "completed",
                    "output_path": str(output_file.relative_to(self.project_root)),
                    "total_videos": len(video_files),
                    "file_size_mb": file_size_mb
                }
            else:
                raise ValueError("视频合成失败：输出文件不存在")
                
        except subprocess.CalledProcessError as e:
            error_msg = f"ffmpeg执行失败: {e.stderr}"
            print(f"❌ {error_msg}")
            raise ValueError(error_msg)
        except FileNotFoundError:
            error_msg = "ffmpeg未安装或不在PATH中，请先安装ffmpeg"
            print(f"❌ {error_msg}")
            raise ValueError(error_msg)
        finally:
            # 清理临时文件
            if concat_list_file.exists():
                concat_list_file.unlink()

