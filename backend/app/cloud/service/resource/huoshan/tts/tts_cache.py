# -*- coding: UTF-8 -*-
"""火山语音合成音频缓存。"""
import asyncio
import time
import uuid

from collections import deque
from cachetools import TTLCache
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import AsyncGenerator

from backend.common.exception import errors
from backend.common.log import log


@dataclass
class _AudioBuffer:
    queue: asyncio.Queue[bytes]
    finished: bool = False
    read_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class TTSCache:
    """TTS语音合成缓存系统（线程安全 + 自动过期） """

    def __init__(self, maxsize: int = 10, ttl: float = 3600):
        """初始化TTS缓存

        参数:
            maxsize: 最大缓存容量（按请求数计算）
                    建议值：
                    - 小型应用：50-100
                    - 中型应用：100-500
                    - 大型应用：500+
            ttl: 缓存存活时间(秒)，默认1小时
                 建议根据业务需求调整：
                 - 实时性要求高：300-900秒
                 - 内容更新频率低：3600+秒

        实现说明：
        - 使用asyncio时间戳保证事件循环一致性
        - 双层级缓存结构（请求ID -> 音频队列）
        """
        self._audio_buffers: TTLCache[str, _AudioBuffer] = TTLCache(
            maxsize=maxsize,
            ttl=ttl,
            timer=time.monotonic,
        )
        self._lock = asyncio.Lock()  # 异步互斥锁

    async def create_new_request(self, maxsize: int = 10_000) -> str:
        """创建新的语音合成请求会话
        """
        async with self._lock:
            request_id = f"tts_{uuid.uuid4().hex}"
            self._audio_buffers[request_id] = _AudioBuffer(asyncio.Queue(maxsize=maxsize))
            return request_id

    def is_finished(self, request_id: str) -> bool:
        """仅在完整音频仍保留在缓存时返回 True，供重复提交复用。"""
        buffer = self._audio_buffers.get(request_id)
        return buffer is not None and buffer.finished

    @asynccontextmanager
    async def stream_audio_generator(
            self,
            request_id: str,
            timeout: float | None = 30.,
    ) -> AsyncGenerator[AsyncGenerator[bytes, None], None]:
        """流式音频生成器上下文管理器（带数据缓存和恢复功能）
        """
        target_id = str(request_id).strip()
        if not target_id:
            raise ValueError("必须指定有效的请求ID")

        buffer = self._audio_buffers.get(target_id)
        if buffer is None:
            raise ValueError(f"请求{target_id}对应的音频队列不存在")
        queue = buffer.queue

        log.debug(f"读取音频长度: {queue.qsize()}")

        async def _generator() -> AsyncGenerator[bytes, None]:
            cache = deque()
            try:
                while True:
                    chunk = await asyncio.wait_for(
                        queue.get(),
                        timeout=timeout
                    )
                    cache.append(chunk)

                    if chunk == b"":  # 结束信号
                        if self._audio_buffers.get(target_id) is not buffer:
                            raise errors.GatewayError(msg=f'语音合成失败或缓存已过期，request_id={target_id}')
                        log.debug(f"读取音频结束信号")
                        break

                    yield chunk

            except asyncio.CancelledError:
                log.info(f"客户端中断连接，request_id={target_id}")
            except Exception as e:
                log.error(f"音频流生成异常 - {e}", exc_info=True)
                raise
            finally:
                # 同一请求的读取串行执行，恢复已读前缀，避免播放和拼接分别拿走一部分音频。
                remaining = []
                while not queue.empty():
                    remaining.append(queue.get_nowait())
                for data in [*cache, *remaining]:
                    queue.put_nowait(data)
                log.debug(f"恢复音频长度: {queue.qsize()}")

        async with buffer.read_lock:
            generator = _generator()
            try:
                yield generator
            finally:
                await generator.aclose()
                log.debug(f"音频流生成器关闭，request_id={target_id}")

    async def get_audio_bytes(self, *, request_id: str) -> bytes:
        """等待音频流结束并读取完整音频，保留缓存以供重复读取。"""
        chunks: list[bytes] = []
        try:
            async with self.stream_audio_generator(request_id=request_id) as stream:
                async for chunk in stream:
                    chunks.append(chunk)
        except ValueError as exc:
            raise errors.NotFoundError(msg=f'语音合成任务不存在，request_id={request_id}') from exc
        return b''.join(chunks)

    async def append_audio_delta(
            self,
            delta: bytes,
            *,
            request_id: str,
    ) -> None:
        """向当前语音请求队列追加音频数据块
        """
        target_id = str(request_id).strip()
        if not target_id:
            raise ValueError("必须指定有效的请求ID")

        buffer = self._audio_buffers.get(target_id)
        if buffer is None:
            raise ValueError(f"请求{target_id}对应的音频队列不存在")
        queue = buffer.queue

        try:
            # 使用put_nowait避免阻塞，队列满时会抛出QueueFull异常
            queue.put_nowait(delta)
        except asyncio.QueueFull:
            log.error(f"音频队列已满，丢弃数据块 (request_id={target_id})")
        except Exception as e:
            log.error(f"追加音频数据异常 - {e}", exc_info=True)
            raise

    async def finish_request(self, *, request_id: str) -> None:
        target_id = str(request_id).strip()
        if not target_id:
            return

        with suppress(Exception):
            await self.append_audio_delta(b'', request_id=target_id)
            buffer = self._audio_buffers.get(target_id)
            if buffer is not None:
                buffer.finished = True

    async def discard_request(self, *, request_id: str) -> None:
        """合成失败时丢弃不完整音频，并结束已经开始等待的读取方。"""
        async with self._lock:
            buffer = self._audio_buffers.pop(request_id, None)
            if buffer is not None:
                queue = buffer.queue
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(b'')


tts_cache = TTSCache(maxsize=10000, ttl=1800)
