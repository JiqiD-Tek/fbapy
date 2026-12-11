"""调用 Seedance 参考图生视频，指定 9:16 并打印最终视频链接。

在项目根目录运行：python -m backend.scripts.seedance_image_to_video
"""

import asyncio
import sys

from backend.app.cloud.service.resource.huoshan.seedance.schemas import SeedanceCreateTaskParam
from backend.app.cloud.service.resource.huoshan.seedance.service import seedance_service
from backend.common.exception import errors


async def main() -> None:
    """使用参考图模式指定竖屏比例，创建任务并每 10 秒查询生成结果。"""
    image_url = 'https://arkdocs.tos-cn-beijing.volces.com/images/video-generation/i2v_foxrgirl.png'
    prompt = '女孩温柔地抱着狐狸，狐狸轻轻眨眼，微风吹动女孩的头发，镜头缓缓拉远，自然环境音，无字幕。'

    try:
        created = await seedance_service.create_task(SeedanceCreateTaskParam(
            content=[
                {'type': 'text', 'text': prompt},
                {'type': 'image_url', 'image_url': {'url': image_url}, 'role': 'reference_image'},
            ],
            omni_reference_task_type='reference',
            resolution='720p', ratio='9:16', duration=5, generate_audio=True, watermark=True,
        ))
        print(f'视频任务已创建：{created.id}', flush=True)
        async with asyncio.timeout(30 * 60):
            while True:
                result = await seedance_service.get_task(created.id)
                print(f'当前任务状态：{result.status}', flush=True)
                if result.status == 'succeeded':
                    print(result.content.video_url)
                    return
                if result.status in ('failed', 'cancelled', 'expired'):
                    detail = result.error.model_dump() if result.error else result.status
                    raise errors.GatewayError(msg='视频任务未能成功生成', data=detail)
                await asyncio.sleep(10)
    except errors.BaseExceptionError as exc:
        print(f'图生视频失败：{exc.msg}', file=sys.stderr)
        if exc.data:
            print(exc.data, file=sys.stderr)
        raise SystemExit(1) from None
    except TimeoutError:
        print(f'视频生成等待超时，可使用任务 ID 继续查询：{created.id}', file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    asyncio.run(main())
