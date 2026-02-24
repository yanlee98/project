#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成任务命令行工具
"""

import sys
import json
import time
from pathlib import Path

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.generation import GenerationTaskManager


def main():
    if len(sys.argv) < 2:
        print("用法:")
        print("  python tools/cli.py generate-beatboard <episode> [run_id]")
        print("  python tools/cli.py crop-and-upload <episode> [run_id]  # 裁剪16宫格大图为序列图片（每个小宫格9:16比例）")
        print("  python tools/cli.py generate-video <episode> [sequence_num] [run_id]")
        print("  python tools/cli.py generate-sequence <episode> [sequence_num] [run_id]  # 已废弃，使用crop-and-upload代替")
        print("  python tools/cli.py status <episode> [run_id]")
        print("  python tools/cli.py poll image <task_id>")
        print("  python tools/cli.py poll video <task_id>")
        print("  python tools/cli.py download-videos <episode> [run_id]")
        print("  python tools/cli.py concat-videos <episode> [run_id] [--crossfade 秒数]  # 合并视频，可选交叉淡化")
        print("\n注意: run_id 为可选参数，如果不提供则自动生成时间戳")
        return
    
    command = sys.argv[1]
    
    # 解析可选的 run_id 参数（从命令中提取）
    run_id = None
    # 大多数命令的第2个参数是episode，第3个以后可能是其他参数
    # run_id 通常是最后一个可选参数
    
    manager = GenerationTaskManager(run_id=run_id)
    
    if command == "generate-beatboard":
        if len(sys.argv) < 3:
            print("错误：需要指定集数，例如: python tools/cli.py generate-beatboard ep1")
            return
        episode = sys.argv[2]
        result = manager.generate_beatboard(episode)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    
    elif command == "generate-sequence":
        if len(sys.argv) < 3:
            print("错误：需要指定集数，例如: python tools/cli.py generate-sequence ep1 [序列号]")
            return
        episode = sys.argv[2]
        sequence_num = int(sys.argv[3]) if len(sys.argv) > 3 else None
        result = manager.generate_sequence(episode, sequence_num)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    
    elif command == "generate-video":
        if len(sys.argv) < 3:
            print("错误：需要指定集数")
            print("用法:")
            print("  python tools/cli.py generate-video ep1          # 生成所有序列的视频（首帧生视频）")
            print("  python tools/cli.py generate-video ep1 1        # 生成指定序列的视频（首帧生视频）")
            print("  注意：现在使用首帧生视频方式，每个序列生成1个视频")
            return
        episode = sys.argv[2]
        sequence_num = int(sys.argv[3]) if len(sys.argv) > 3 else None
        result = manager.generate_video(episode, sequence_num)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    
    elif command == "status":
        if len(sys.argv) < 3:
            print("错误：需要指定集数，例如: python tools/cli.py status ep1")
            return
        episode = sys.argv[2]
        status = manager.check_generation_status(episode)
        print(json.dumps(status, ensure_ascii=False, indent=2))
    
    elif command == "poll":
        if len(sys.argv) < 4:
            print("错误：需要指定类型和TaskId，例如: python tools/cli.py poll image <task_id>")
            return
        task_type = sys.argv[2]
        task_id = sys.argv[3]
        
        if task_type == "image":
            result = manager.get_image_task_status(task_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif task_type == "video":
            result = manager.get_video_task_status(task_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"错误：未知的任务类型: {task_type}")
    
    elif command == "download-videos":
        if len(sys.argv) < 3:
            print("错误：需要指定集数，例如: python tools/cli.py download-videos ep1")
            return
        episode = sys.argv[2]
        result = manager.check_and_download_videos(episode)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    
    elif command == "crop-and-upload":
        if len(sys.argv) < 3:
            print("错误：需要指定集数，例如: python tools/cli.py crop-and-upload ep4")
            print("功能：直接对生成的16宫格大图进行裁剪，将每个小宫格裁剪出来，裁剪出来的图片也是9:16比例")
            return
        episode = sys.argv[2]
        result = manager.crop_and_upload_sequences(episode)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    
    elif command == "concat-videos":
        if len(sys.argv) < 3:
            print("错误：需要指定集数，例如: python tools/cli.py concat-videos ep1")
            print("可选: --crossfade <秒数>  默认 0.1 秒交叉淡化；传 0 可关闭淡化改为硬切")
            return
        episode = sys.argv[2]
        crossfade_seconds = 0.1  # 默认 0.1 秒交叉淡化
        args = sys.argv[3:]
        for i, arg in enumerate(args):
            if arg == "--crossfade" and i + 1 < len(args):
                try:
                    crossfade_seconds = float(args[i + 1])
                    if crossfade_seconds < 0:
                        crossfade_seconds = 0.0
                except ValueError:
                    pass
                break
        result = manager.concat_videos(episode, crossfade_seconds=crossfade_seconds)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    
    else:
        print(f"错误：未知的命令: {command}")


if __name__ == "__main__":
    main()

