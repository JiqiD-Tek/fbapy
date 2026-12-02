# -*- coding: UTF-8 -*-
"""直接使用 TTSStreamV3Service 合成并保存 MP3。"""

import asyncio
from pathlib import Path

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_stream_v3 import TTSStreamV3Service


async def main() -> None:
    # 只需修改这里；凭证由 service 从项目配置读取。
    speaker = 'S_GKcK2x2X1'
    text = '[sad]原以为这次没机会了。[happy]刚收到通知，我们入选了！'
    speech_rate = 0
    loudness_rate = 0
    output_file = Path(__file__).with_name('tts_stream_v3.mp3')

    service = TTSStreamV3Service()
    result = await service.submit(HuoshanStreamTTSParam(
        speaker=speaker, text=text, speech_rate=speech_rate, loudness_rate=loudness_rate,
    ))
    print(f'request_id: {result.request_id}')
    audio = await tts_cache.get_audio_bytes(request_id=result.request_id)
    if not audio:
        raise RuntimeError(f'未收到音频，请根据 request_id 检查 service 日志：{result.request_id}')
    output_file.write_bytes(audio)
    print(f'音频保存至 {output_file.resolve()}，{len(audio)} bytes')


if __name__ == '__main__':
    asyncio.run(main())
