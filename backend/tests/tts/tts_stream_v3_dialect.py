# -*- coding: UTF-8 -*-
"""直接使用 TTSStreamV3Service，逐个合成多种方言并保存 MP3。"""

import asyncio
from pathlib import Path

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_stream_v3 import TTSStreamV3Service


async def main() -> None:
    # 只需修改这里；保留要试听的方言即可，每个方言单独合成一个文件。
    speaker = 'S_GKcK2x2X1'
    text = '大家好，今天的天气很好，我们一起出去走走，晚上回来吃饭。'
    speech_rate = 0
    loudness_rate = 0
    output_dir = Path(__file__).parent
    dialects = [
        ('普通话', 'zh'),
        ('粤语', 'yue'),
        ('北京话', 'zh-CN-x-beijing'),
        ('长沙话', 'zh-CN-x-changsha'),
        ('东北话', 'zh-CN-x-dongbei'),
        ('河南话', 'zh-CN-x-henan'),
        ('湖北话', 'zh-CN-x-hubei'),
        ('客家话', 'zh-CN-x-kejia'),
        ('闽南语', 'zh-CN-x-minnan'),
        ('南昌话', 'zh-CN-x-nanchang'),
        ('南京话', 'zh-CN-x-nanjing'),
        ('陕西话', 'zh-CN-x-shaanxi'),
        ('山东话', 'zh-CN-x-shandong'),
        ('上海话', 'zh-CN-x-shanghai'),
        ('四川话', 'zh-CN-x-sichuan'),
        ('台湾口音', 'zh-CN-x-taiwan'),
        ('唐山话', 'zh-CN-x-tangshan'),
        ('天津话', 'zh-CN-x-tianjin'),
    ]

    service = TTSStreamV3Service()
    failed = []
    for name, language_code in dialects:
        print(f'开始合成：{name}（{language_code}）')
        try:
            result = await service.submit(HuoshanStreamTTSParam(
                speaker=speaker, text=text, speech_rate=speech_rate, loudness_rate=loudness_rate,
                language_code=language_code,
            ))
            print(f'request_id: {result.request_id}')
            audio = await tts_cache.get_audio_bytes(request_id=result.request_id)
            if not audio:
                raise RuntimeError(f'未收到音频，请检查 service 日志：{result.request_id}')
            output_file = output_dir / f'tts_stream_v3_{language_code}.mp3'
            output_file.write_bytes(audio)
            print(f'{name}音频保存至 {output_file.resolve()}，{len(audio)} bytes')
        except Exception as exc:
            failed.append(name)
            print(f'{name}合成失败：{exc}')
    if failed:
        raise RuntimeError(f'以下方言合成失败：{"、".join(failed)}')


if __name__ == '__main__':
    asyncio.run(main())
