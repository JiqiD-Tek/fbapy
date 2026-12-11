"""调用 Seedream 图生图并打印最终图片链接。"""

from __future__ import annotations

import asyncio
import sys

from backend.app.cloud.service.resource.huoshan.seedream.schemas import SeedreamImageToImageParam
from backend.app.cloud.service.resource.huoshan.seedream.service import seedream_service
from backend.common.exception import errors


async def main() -> None:
    """使用指定参考图完成一次图生图请求。"""
    image_url = 'https://media.jiqid.com/cloud/jpg/20261211/202612111634_7cebdd.jpg'
    prompt = '将人物转换成精致的漫画风格，保留人物姿态和面部特征'

    try:
        result = await seedream_service.image_to_image(
            SeedreamImageToImageParam(
                image=image_url,
                prompt=prompt,
                size='1440x2560',  # 9:16
                output_format='png',
                background='auto',
                response_format='url',
                watermark=True,
            )
        )
    except errors.BaseExceptionError as exc:
        print(f'图生图失败：{exc.msg}', file=sys.stderr)
        if exc.data:
            print(exc.data, file=sys.stderr)
        raise SystemExit(1) from None
    urls = [item.url for item in result.data if item.url]
    if not urls:
        print('Seedream 没有返回图片链接', file=sys.stderr)
        raise SystemExit(1)
    print('\n'.join(urls))


if __name__ == '__main__':
    asyncio.run(main())
