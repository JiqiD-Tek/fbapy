# -*- coding: UTF-8 -*-
"""使用 TTS V2 和孙悟空复刻音色生成一段 MP3。"""

import asyncio

from pathlib import Path

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.config import ICL_RESOURCE_ID_V2
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v2 import TTSV2Service


async def main() -> None:
    """等待合成完成，将完整音频保存到脚本所在目录。"""
    speaker = 'S_xKcK2x2X1'
    text = '俺老孙来也！小朋友，今天咱们一起去花果山探险。遇到困难别害怕，动动脑筋，勇敢向前，办法总比困难多！'
    output_file = Path(__file__).with_suffix('.mp3')

    service = TTSV2Service()
    request_id = await tts_cache.create_new_request()
    print(f'TTS V2 孙悟空，request_id: {request_id}')
    await service.query_and_wait(
        HuoshanStreamTTSParam(
            speaker=speaker, text=text, resource_id=ICL_RESOURCE_ID_V2,
            speech_rate=0, loudness_rate=0,
        ),
        request_id=request_id,
    )
    audio = await tts_cache.get_audio_bytes(request_id=request_id)
    if not audio:
        raise RuntimeError(f'未收到音频，请根据 request_id 检查 service 日志：{request_id}')
    output_file.write_bytes(audio)
    print(f'音频保存至 {output_file.resolve()}，{len(audio)} bytes')


if __name__ == '__main__':
    asyncio.run(main())
