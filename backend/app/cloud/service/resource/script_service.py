# -*- coding: UTF-8 -*-
"""剧本服务。"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.crud.resource.crud_script import script_dao
from backend.app.cloud.crud.resource.crud_script_album import script_album_dao
from backend.app.cloud.model import Baby, Script
from backend.app.cloud.schema.resource.script import (
    CreateScriptParam,
    ScriptResourceType,
    UpdateScriptFavoriteParam,
    UpdateScriptParam,
)
from backend.common.exception import errors
from backend.common.pagination import paging_data


class ScriptService:
    @staticmethod
    async def get_script(*, db: AsyncSession, pk: int) -> Script:
        script = await script_dao.get(db, pk)
        if not script:
            raise errors.NotFoundError(msg='剧本不存在')
        return script

    @staticmethod
    async def get_random_script(
            *, db: AsyncSession, scene: str, toy_ids: list[int],
    ) -> Script | None:
        """短按播放入口：按场景和完整玩偶集合随机查询可播放剧本。"""
        normalized_toy_ids = sorted(set(toy_ids))
        if not normalized_toy_ids or any(toy_id <= 0 for toy_id in normalized_toy_ids):
            raise errors.RequestError(msg='玩偶 ID 列表不能为空，且必须为正整数')
        return await script_dao.get_random(db, scene=scene, toy_ids=normalized_toy_ids)

    @staticmethod
    async def get_script_list(
            *, db: AsyncSession, title: str | None = None, author: str | None = None,
            status: int | None = None, baby_id: int | None = None, favorite: int | None = None,
            album_id: int | None = None, content_types: list[int] | None = None,
            resource_type: ScriptResourceType | None = None,
            scene: str | None = None,
    ) -> dict[str, Any]:
        stmt = await script_dao.get_select(
            title=title, author=author, status=status, baby_id=baby_id, favorite=favorite,
            album_id=album_id, content_types=ScriptService._normalize_content_types(content_types),
            resource_type=resource_type, scene=scene,
        )
        return await paging_data(db, stmt)

    @staticmethod
    async def create_script(*, db: AsyncSession, obj: CreateScriptParam) -> Script:
        """统一保存关联玩偶，普通创建与 AI 生成共用该入口。"""
        if not obj.title.strip():
            raise errors.RequestError(msg='剧本标题不能为空')
        await ScriptService._ensure_baby_exists(db=db, baby_id=obj.baby_id)
        album_id = obj.album_id
        if album_id is not None:
            album = await script_album_dao.get(db, album_id)
            if not album:
                raise errors.NotFoundError(msg='剧本专辑不存在')
        toy_ids = sorted(set(obj.toy_ids) | {line.toy_id for line in obj.content})
        return await script_dao.create(db, obj.model_copy(update={'toy_ids': toy_ids}))

    @staticmethod
    async def update_script(*, db: AsyncSession, pk: int, obj: UpdateScriptParam) -> int:
        script = await ScriptService.get_script(db=db, pk=pk)
        payload = obj.model_dump(exclude_unset=True)
        if not payload:
            raise errors.RequestError(msg='更新内容不能为空')
        if 'title' in payload and (payload['title'] is None or not payload['title'].strip()):
            raise errors.RequestError(msg='剧本标题不能为空')
        if 'baby_id' in payload:
            await ScriptService._ensure_baby_exists(db=db, baby_id=payload['baby_id'])
        target_album_id = payload.get('album_id', script.album_id)
        if 'album_id' in payload:
            payload['album_id'] = target_album_id
        content = payload.get('content', script.content)
        if 'content' in payload or 'toy_ids' in payload:
            # 只改元数据时保留原列表；修改内容时使用本次参与列表和新台词重新计算。
            payload['toy_ids'] = sorted(set(payload.get('toy_ids') or []) | {line['toy_id'] for line in content})
        if target_album_id is not None:
            album = await script_album_dao.get(db, target_album_id)
            if not album:
                raise errors.NotFoundError(msg='剧本专辑不存在')
        if 'content' in payload:
            payload['content'] = [line.model_dump(mode='python') for line in obj.content or []]
        return await script_dao.update(db, pk, payload)

    @staticmethod
    async def update_script_favorite(
            *, db: AsyncSession, user_id: int, pk: int, obj: UpdateScriptFavoriteParam,
    ) -> int:
        result = await db.execute(
            select(Baby.id).where(
                Baby.id == obj.baby_id,
                Baby.user_id == user_id,
                Baby.deleted == 0,
            ).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise errors.RequestError(msg='宝宝不存在或不属于当前用户')
        script = await ScriptService.get_script(db=db, pk=pk)
        if script.baby_id != obj.baby_id:
            raise errors.RequestError(msg='剧本不属于当前宝宝')
        return await script_dao.update(db, pk, {'favorite': obj.favorite}) or 1

    @staticmethod
    async def delete_script(*, db: AsyncSession, pk: int) -> int:
        await ScriptService.get_script(db=db, pk=pk)
        return await script_dao.delete(db, pk)

    @staticmethod
    async def _ensure_baby_exists(*, db: AsyncSession, baby_id: int | None) -> None:
        if baby_id is None:
            return
        result = await db.execute(
            select(Baby.id).where(Baby.id == baby_id, Baby.deleted == 0).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise errors.NotFoundError(msg='宝宝不存在')

    @staticmethod
    def _normalize_ids(value: list[int] | None) -> list[int] | None:
        return sorted(dict.fromkeys(map(int, value))) if value else None

    @staticmethod
    def _normalize_content_types(value: list[int] | None) -> list[int] | None:
        normalized = ScriptService._normalize_ids(value)
        if normalized and any(item < 1 or item > 5 for item in normalized):
            raise errors.RequestError(msg='内容类型必须是 1 到 5')
        return normalized


script_service: ScriptService = ScriptService()
