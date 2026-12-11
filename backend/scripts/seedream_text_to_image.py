"""调用 Seedream 文生图并打印最终图片链接。"""

from __future__ import annotations

import asyncio
import sys

from backend.app.cloud.service.resource.huoshan.seedream.schemas import SeedreamTextToImageParam
from backend.app.cloud.service.resource.huoshan.seedream.service import seedream_service
from backend.common.exception import errors


async def main() -> None:
    """使用提示词完成一次文生图请求。"""
    prompt = '蓝天白云下的绿色草地，一只可爱的小狐狸，精致的儿童绘本插画风格'

    try:
        result = await seedream_service.text_to_image(
            SeedreamTextToImageParam(
                prompt=prompt,
                size='1440x2560',  # 9:16
                output_format='png',
                background='auto',
                response_format='url',
                watermark=True,
            )
        )
    except errors.BaseExceptionError as exc:
        print(f'文生图失败：{exc.msg}', file=sys.stderr)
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
