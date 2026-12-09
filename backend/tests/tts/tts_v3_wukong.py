# -*- coding: UTF-8 -*-
"""使用 TTS V3 和孙悟空复刻音色生成一段 MP3。"""

import asyncio

from pathlib import Path

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts.tts_v3 import TTSV3Service


async def main() -> None:
    """等待合成完成，将完整音频保存到脚本所在目录。"""
    speaker = 'S_xKcK2x2X1'
    text = '俺老孙来也！小朋友，今天咱们一起去花果山探险。遇到困难别害怕，动动脑筋，勇敢向前，办法总比困难多！'
    output_file = Path(__file__).with_suffix('.mp3')

    service = TTSV3Service()
    print(f'TTS V3 孙悟空，speaker: {speaker}')
    audio = await service.synthesize(HuoshanStreamTTSParam(
        speaker=speaker, text=text, speech_rate=0, loudness_rate=0,
    ))
    output_file.write_bytes(audio)
    print(f'音频保存至 {output_file.resolve()}，{len(audio)} bytes')


if __name__ == '__main__':
    asyncio.run(main())
