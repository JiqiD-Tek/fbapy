"""将旧 u_device_chat 导入 js61_chats，可重复运行，不删除原记录。

运行方式：python -m backend.scripts.migrate_device_chats
"""

import asyncio
import json

from sqlalchemy import text

from backend.app.cloud.service.device.store.event_store import event_store
from backend.common.model import TimeZone
from backend.database.db import async_db_session, dispose_database
from backend.database.mongo import mongo
from backend.utils.timezone import timezone


async def migrate() -> None:
    try:
        await mongo.init()
        if not mongo.ready:
            raise RuntimeError('请先启用并配置 MongoDB')
        last_id = 0
        count = 0
        while True:
            async with async_db_session() as db:
                rows = (await db.execute(text("""
                    SELECT c.id, d.did, d.model, c.user_id, c.baby_id, c.content, c.created_time
                    FROM u_device_chat AS c
                    JOIN u_device AS d ON d.id = c.device_id
                    WHERE c.id > :last_id AND c.deleted = 0
                    ORDER BY c.id
                    LIMIT 500
                """).columns(created_time=TimeZone()), {'last_id': last_id})).mappings().all()
            if not rows:
                break
            for row in rows:
                created_time = row['created_time']
                if created_time.tzinfo is None:
                    created_time = created_time.replace(tzinfo=timezone.tz_info)
                content = row['content']
                await event_store.save_chat(row['model'], {
                    '_id': f"legacy:{row['id']}",
                    'did': row['did'],
                    'user_id': row['user_id'],
                    'baby_id': row['baby_id'],
                    'content': json.loads(content) if isinstance(content, str) else content,
                    'created_time': created_time,
                })
                count += 1
            last_id = rows[-1]['id']
        print(f'已导入 {count} 条聊天记录')
    finally:
        await mongo.aclose()
        await dispose_database()


if __name__ == '__main__':
    asyncio.run(migrate())
