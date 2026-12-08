# -*- coding: UTF-8 -*-
"""火山故事音频处理工具。"""

from __future__ import annotations

import asyncio
import math
import re
import shutil
import subprocess

from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam, HuoshanToyStoryScriptResult
from backend.app.cloud.schema.resource.script import ScriptLine
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v3 import tts_v3_service
from backend.common.exception import errors
from backend.common.providers.ali_oss import oss_client
from backend.utils.timezone import timezone


def mix_audio_with_bgm(
        speech_path: Path,
        background_url: str,
        output_path: Path,
        *,
        bgm_volume: float = 0.5,
        fade_in_seconds: float = 2.0,
        fade_out_seconds: float = 4.0,
) -> str:
    if not speech_path.exists():
        raise ValueError(f'语音文件不存在：{speech_path}')
    if bgm_volume < 0:
        raise ValueError('背景音乐音量不能小于 0')
    if urlparse(background_url).scheme not in {'http', 'https'}:
        raise ValueError(f'背景音乐地址无效：{background_url}')

    ffmpeg_path = _resolve_ffmpeg_executable()
    speech_duration = _probe_duration_seconds(ffmpeg_path, speech_path)
    fade_out_start = max(0.0, speech_duration - fade_out_seconds)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_path, '-y', '-v', 'error', '-i', str(speech_path),
        '-stream_loop', '-1', '-i', background_url, '-filter_complex',
        ('[1:a]volume={0:.3f},afade=t=in:st=0:d={1:.3f},'
         'afade=t=out:st={2:.3f}:d={3:.3f}[bg];'
         '[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2[aout]').format(
            bgm_volume, max(0.0, fade_in_seconds), fade_out_start, max(0.0, fade_out_seconds),
        ),
        '-map', '[aout]', '-c:a', 'libmp3lame', '-b:a', '128k', str(output_path),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'背景音乐混音失败：{detail or output_path}') from exc
    return 'ffmpeg-amix'


def _resolve_ffmpeg_executable() -> str:
    system_ffmpeg = shutil.which('ffmpeg')
    if system_ffmpeg:
        return system_ffmpeg

    try:
        from imageio_ffmpeg import get_ffmpeg_exe
    except ImportError as exc:
        raise RuntimeError('背景音乐混音需要 ffmpeg 或 imageio-ffmpeg') from exc

    return get_ffmpeg_exe()


def _probe_duration_seconds(ffmpeg_path: str, path: Path) -> float:
    command = [
        ffmpeg_path,
        '-v',
        'info',
        '-i',
        str(path),
        '-f',
        'null',
        '-',
    ]
    completed = subprocess.run(command, capture_output=True, text=True)
    stderr = completed.stderr or ''
    marker = 'Duration: '
    start = stderr.find(marker)
    if start < 0:
        return 0.0

    raw = stderr[start + len(marker):].split(',', 1)[0].strip()
    parts = raw.split(':')
    if len(parts) != 3:
        return 0.0

    try:
        hours = float(parts[0])
        minutes = float(parts[1])
        seconds = float(parts[2])
    except ValueError:
        return 0.0

    return hours * 3600.0 + minutes * 60.0 + seconds


def probe_audio_duration(path: Path) -> float:
    """获取音频文件时长，单位为秒。"""
    return _probe_duration_seconds(_resolve_ffmpeg_executable(), path)


def concatenate_audio_segments(segment_paths: list[Path], output_path: Path) -> None:
    """在不重新编码的情况下合并多个 MP3 音频片段。"""
    if not segment_paths:
        raise ValueError('至少需要一个音频片段')
    if any(not path.exists() for path in segment_paths):
        raise ValueError('所有音频片段都必须存在')

    ffmpeg_path = _resolve_ffmpeg_executable()
    concat_file = output_path.with_suffix('.concat.txt')
    concat_lines = []
    for path in segment_paths:
        escaped_path = path.resolve().as_posix().replace("'", "'\\''")
        concat_lines.append(f"file '{escaped_path}'\n")
    concat_file.write_text(''.join(concat_lines), encoding='utf-8')
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        command = [
            ffmpeg_path,
            '-y',
            '-v',
            'error',
            '-f',
            'concat',
            '-safe',
            '0',
            '-i',
            str(concat_file),
            '-c',
            'copy',
            str(output_path),
        ]
        subprocess.run(
            command,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'音频合并失败：{detail or output_path}') from exc
    finally:
        concat_file.unlink(missing_ok=True)


class ScriptAudioBuilder:
    """玩偶剧本音频构建器，负责分段合成、时间轴和完整音频上传。"""

    @staticmethod
    def format_timestamp(seconds: float) -> str:
        milliseconds = max(0, round(seconds * 1000))
        hours, remainder = divmod(milliseconds, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        seconds_part, milliseconds_part = divmod(remainder, 1000)
        return f'{hours:02d}:{minutes:02d}:{seconds_part:02d}.{milliseconds_part:03d}'

    @staticmethod
    def parse_timestamp(value: str | None) -> float:
        if not value:
            return 0.0
        match = re.fullmatch(r'(\d+):(\d{2}):(\d{2})(?:\.(\d{1,3}))?', value.strip())
        if not match:
            return 0.0
        hours, minutes, seconds = (int(match.group(index)) for index in (1, 2, 3))
        milliseconds = int((match.group(4) or '').ljust(3, '0') or 0)
        if minutes >= 60 or seconds >= 60:
            return 0.0
        return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000

    @classmethod
    def get_content_duration(cls, content: list[ScriptLine]) -> int:
        """根据剧本内容最后一个结束时间计算总时长，单位为秒。"""
        end_at = max((cls.parse_timestamp(line.end_at) for line in content), default=0.0)
        return math.ceil(end_at) if end_at > 0 else 0

    async def build(
            self,
            result: HuoshanToyStoryScriptResult,
    ) -> tuple[list[ScriptLine], str]:
        """按台词顺序读取音频，计算时间轴，拼接后上传完整 MP3。"""
        if not result.lines:
            raise errors.GatewayError(msg=f'玩偶故事剧本没有台词，task_id={result.task_id}')

        toy_map = {toy.toy_id: toy for toy in result.toys}
        segment_paths: list[Path] = []
        content: list[ScriptLine] = []
        current_offset = 0.0

        with TemporaryDirectory(prefix='huoshan_script_') as temp_dir:
            temp_path = Path(temp_dir)
            for index, line in enumerate(result.lines):
                token = str(line.tts_token or '').strip()
                if not token:
                    raise errors.GatewayError(
                        msg=(
                            f'玩偶故事剧本台词缺少 tts_token，task_id={result.task_id}，'
                            f'toy_id={line.toy_id}'
                        )
                    )
                toy = toy_map.get(line.toy_id)
                if toy is None:
                    raise errors.GatewayError(msg=f'缺少玩偶信息，toy_id={line.toy_id}')

                if not line.tts_status:
                    await tts_v3_service.query_and_wait(
                        obj=HuoshanStreamTTSParam(
                            text=line.text,
                            speaker=toy.speaker,
                            resource_id=toy.resource_id,
                            speech_rate=toy.speech_rate or 0,
                            loudness_rate=toy.loudness_rate or 0,
                        ),
                        request_id=token,
                    )

                audio_data = await tts_cache.get_audio_bytes(request_id=token)
                if not audio_data:
                    raise errors.GatewayError(
                        msg=f'玩偶故事剧本台词未返回音频，task_id={result.task_id}，line={index}'
                    )

                segment_path = temp_path / f'{index:04d}.mp3'
                segment_path.write_bytes(audio_data)
                segment_paths.append(segment_path)
                duration = await asyncio.to_thread(probe_audio_duration, segment_path)
                if duration <= 0:
                    raise errors.GatewayError(
                        msg=f'玩偶故事剧本台词音频时长无效，task_id={result.task_id}，line={index}'
                    )

                content.append(ScriptLine(
                    toy_id=line.toy_id,
                    text=line.text,
                    start_at=self.format_timestamp(current_offset),
                    end_at=self.format_timestamp(current_offset + duration),
                ))
                current_offset += duration

            output_path = temp_path / 'complete.mp3'
            await asyncio.to_thread(concatenate_audio_segments, segment_paths, output_path)
            output_audio = output_path.read_bytes()

        date_path = timezone.now().strftime('%Y%m%d')
        oss_key = f'cloud/huoshan/script/{date_path}/{result.task_id}.mp3'
        play_url = await oss_client.upload_bytes(key=oss_key, data=output_audio)
        if not play_url:
            raise errors.GatewayError(msg='完整玩偶故事剧本音频上传失败')
        return content, play_url


script_audio_builder = ScriptAudioBuilder()
