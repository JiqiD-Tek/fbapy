"""统一已有 MongoDB 文档的时间字段并清理停用字段（MongoDB 5.0+）。

部署新查询逻辑前运行：python -m backend.scripts.migrate_mongo_documents
可重复运行，不删除文档，不改变文档主键。
"""

import asyncio

from backend.app.cloud.service.device.store.event_store import event_store
from backend.common.log import log
from backend.database.mongo import mongo


async def migrate() -> None:
    """逐集合将 BSON Date 截断到秒；事件时间优先保留 created_time，缺失时使用 ts。"""
    try:
        await mongo.init()
        if not mongo.ready:
            raise RuntimeError('请先启用并配置 MongoDB')
        for collections in event_store.COLLECTIONS.values():
            for kind, name in collections.items():
                collection = mongo.collection(name)
                if kind == 'event':
                    # 不处理时间格式异常的记录，避免将错误值写成空时间。
                    filters = {'$or': [{'created_time': {'$type': 'date'}}, {'ts': {'$type': 'date'}}]}
                    source_time = {'$cond': [
                        {'$eq': [{'$type': '$created_time'}, 'date']}, '$created_time', '$ts',
                    ]}
                    fields = {
                        'created_time': {'$dateTrunc': {'date': source_time, 'unit': 'second'}},
                        'toy_ids': {'$ifNull': ['$toy_ids', {'$cond': [
                            {'$and': [
                                {'$in': [{'$type': '$toy_id'}, ['int', 'long']]},
                                {'$gt': ['$toy_id', 0]},
                            ]},
                            ['$toy_id'], [],
                        ]}]},
                    }
                    pipeline = [
                        {'$set': fields},
                        {'$unset': ['ts', 'model', 'category', 'event_id', 'toy_id']},
                    ]
                else:
                    filters = {'created_time': {'$type': 'date'}}
                    pipeline = [{'$set': {
                        'created_time': {'$dateTrunc': {'date': '$created_time', 'unit': 'second'}},
                    }}]
                result = await collection.update_many(filters, pipeline)
                log.info('MongoDB 文档规范迁移完成，collection={}，匹配={}，修改={}',
                         name, result.matched_count, result.modified_count)
    except Exception:
        log.opt(exception=True).error('MongoDB 文档规范迁移失败，可修复后重新运行')
        raise
    finally:
        await mongo.aclose()


if __name__ == '__main__':
    asyncio.run(migrate())
