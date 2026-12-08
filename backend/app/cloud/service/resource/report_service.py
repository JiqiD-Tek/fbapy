# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : report_service.py
@Author  : OpenAI
@Date    : 2026/04/27
"""

from __future__ import annotations

import asyncio
import json

from datetime import date, datetime, time, timedelta
from typing import Any, ClassVar, Literal, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.crud.crud_toy import toy_dao
from backend.app.cloud.crud.resource.crud_script import script_dao
from backend.app.cloud.model import Baby
from backend.app.cloud.schema.device.toy import GetToyDetail
from backend.app.cloud.schema.resource.report import (
    PlaybackStat,
    ReportFeedback,
    ReportFeedbackSection,
    ReportOverview,
    ReportRadarDimension,
    ReportTrendPoint,
    UsageReport,
)
from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.device.store.event_store import event_store
from backend.common.log import log
from backend.common.providers.doubao import DEFAULT_DOUBAO_MINI_MODEL, doubao_provider
from backend.common.providers.viking_memory import viking_memory_client
from backend.database.redis import redis_client
from backend.utils.timezone import timezone

ACTIVE_DURATION_SECONDS = 300
TextRecord = tuple[datetime, str | None]


class DailyUsageStats(TypedDict):
    """每日和周期汇总共用的用量结构。"""

    chat_count: int
    active_count: int
    play_count: int
    create_count: int
    play_prefs: dict[str, int]
    toy_counts: dict[int, int]


class ReportWindowData(TypedDict):
    """一个统计周期的事实数据与分析文本。"""

    daily_stats: dict[date, DailyUsageStats]
    totals: DailyUsageStats
    user_messages: list[dict[str, str]]
    story_topics: list[dict[str, str]]
    profile_memories: str


class ReportService:
    """生成使用报告：校验归属、查询周期数据、汇总统计、生成分析并缓存。"""

    # 统计窗口与输入上限
    REPORT_COMPARE_DAYS: ClassVar[int] = 7
    REPORT_DAYS: ClassVar[int] = REPORT_COMPARE_DAYS * 2
    REPORT_PROFILE_LIMIT: ClassVar[int] = 20
    # 以下限制仅控制大模型输入，不影响业务统计。
    REPORT_INPUT_LIMIT: ClassVar[int] = 100
    REPORT_TEXT_LIMIT: ClassVar[int] = 500

    USAGE_CACHE_PREFIX: ClassVar[str] = 'fba:report:usage'
    RADAR_LABELS: ClassVar[tuple[str, ...]] = ('表达', '情感', '专注', '想象', '逻辑')
    PLAYBACK_LABELS: ClassVar[dict[int, str]] = {1: '语言', 2: '科学', 3: '社会', 4: '艺术', 5: '健康'}

    # 大模型提示词与输出结构
    REPORT_ANALYSIS_SYSTEM_PROMPT: ClassVar[str] = (
        '你是儿童成长报告分析助手。'
        '你的任务是根据输入数据生成稳定、保守、可直接解析的 JSON 结果。'
        '只输出 JSON，不要输出 Markdown、代码块、解释或额外文本。'
        '如果证据不足，使用保守判断，不要编造细节。'
        'current_week_radar 和 previous_week_radar 的 label 必须严格使用：表达、情感、专注、想象、逻辑。'
        '表达=口头表达、词汇使用与主动交流；情感=情绪表达与回应；专注=持续参与与注意保持；想象=联想、代入与创造表达；逻辑=因果理解、顺序组织与简单推理。'
        'value 范围只能是 0 到 100。'
        'current_week_radar 只依据本周数据，previous_week_radar 只依据上周数据。'
        '两组雷达数据必须分别评估，不要直接复制相同分数。'
        'notes 使用简短中文句子；advice 使用自然、具体、可执行的中文建议。'
        '面向用户描述时间范围时，只使用“本周”和“上周”，不要使用“最近 7 天”“前 7 天”、'
        '“最近7天”“前7天”“前一周”或“上一阶段”等表达。'
    )
    REPORT_OUTPUT_TEMPLATE: ClassVar[dict[str, Any]] = {
        'current_week_radar': [{'label': label, 'value': 0} for label in RADAR_LABELS],
        'previous_week_radar': [{'label': label, 'value': 0} for label in RADAR_LABELS],
        'feedback': {
            'overview': {'notes': [], 'advice': []},
            'interaction': {'notes': [], 'advice': []},
            'playback': {'notes': [], 'advice': []},
        },
    }

    # 防止同一进程内重复生成报告
    _usage_report_lock: ClassVar[asyncio.Lock] = asyncio.Lock()

    # 对外接口
    async def get_usage_report(
            self,
            *,
            db: AsyncSession,
            user_id: int,
            baby_id: int,
    ) -> UsageReport:
        """校验宝宝归属后读取当天报告，缓存不可用时仍返回实时生成的报告。"""
        baby = await baby_service.get(db=db, user_id=user_id, pk=baby_id)
        start_time, end_time = self._resolve_report_window()
        # 日期属于缓存键，生成过程中跨过午夜也不会把旧周期报告当作新周期报告。
        cache_key = f'{self.USAGE_CACHE_PREFIX}:{baby_id}:{end_time.date().isoformat()}'
        cached_report = await self._get_cached_report(cache_key)
        if cached_report is not None:
            return cached_report

        async with self._usage_report_lock:
            cached_report = await self._get_cached_report(cache_key)
            if cached_report is not None:
                return cached_report

            report = await self._build_usage_report(db=db, baby=baby, start_time=start_time, end_time=end_time)
            await self._cache_report(cache_key, report, expires_at=end_time + timedelta(days=1))
            return report

    async def _build_usage_report(
            self,
            *,
            db: AsyncSession,
            baby: Baby,
            start_time: datetime,
            end_time: datetime,
    ) -> UsageReport:
        """先读取 SQL 故事记录，再并行收集两周的外部数据，最后组装报告。"""
        current_week_start = start_time + timedelta(days=self.REPORT_COMPARE_DAYS)
        # 同一个 AsyncSession 不能并发查询；完整周期只读取一次 SQL 数据。
        generated_scripts = await self._query_generated_scripts(
            db=db, baby_id=baby.id, start_time=start_time, end_time=end_time,
        )
        previous_data, current_data = await asyncio.gather(
            self._query_window_data(
                baby_id=baby.id, start_time=start_time, end_time=current_week_start,
                generated_scripts=generated_scripts,
            ),
            self._query_window_data(
                baby_id=baby.id, start_time=current_week_start, end_time=end_time, generated_scripts=generated_scripts,
            ),
        )
        current_totals = current_data['totals']
        previous_totals = previous_data['totals']
        current_week_favorite_toy_id = self._favorite_toy(current_totals['toy_counts'])
        previous_week_favorite_toy_id = self._favorite_toy(previous_totals['toy_counts'])
        favorite_toys = await self._query_favorite_toys(
            db=db,
            toy_ids=[
                toy_id
                for toy_id in (current_week_favorite_toy_id, previous_week_favorite_toy_id)
                if toy_id is not None
            ],
        )

        current_week_radar, previous_week_radar, feedback = await self._build_by_llm(
            baby_id=baby.id,
            baby_name=baby.name or '宝贝',
            current=current_data,
            previous=previous_data,
        )

        return UsageReport(
            overview=ReportOverview(
                current_week_chat_count=current_totals['chat_count'],
                current_week_favorite_toy=favorite_toys.get(current_week_favorite_toy_id),
                current_week_play_count=current_totals['play_count'],
                current_week_create_count=current_totals['create_count'],
                previous_week_chat_count=previous_totals['chat_count'],
                previous_week_favorite_toy=favorite_toys.get(previous_week_favorite_toy_id),
                previous_week_play_count=previous_totals['play_count'],
                previous_week_create_count=previous_totals['create_count'],
            ),
            current_week_radar=current_week_radar,
            previous_week_radar=previous_week_radar,
            current_week_trend=self._build_trend(current_data['daily_stats']),
            previous_week_trend=self._build_trend(previous_data['daily_stats']),
            playback_stats=self._build_play_prefs(current_totals['play_prefs']),
            feedback=feedback,
        )

    @classmethod
    async def _query_window_data(
            cls,
            *,
            baby_id: int,
            start_time: datetime,
            end_time: datetime,
            generated_scripts: list[TextRecord],
    ) -> ReportWindowData:
        """并行读取 MongoDB 和画像数据，合并当前周期的故事记录，只汇总一次周统计。"""
        rows, chat_records, profile_memories = await asyncio.gather(
            cls._query_usage_rows(baby_id=baby_id, start_time=start_time, end_time=end_time),
            cls._query_chat_records(baby_id=baby_id, start_time=start_time, end_time=end_time),
            cls._query_profile_memories(
                baby_id=baby_id, start_time=start_time, end_time=end_time,
            ),
        )
        scripts = [record for record in generated_scripts if start_time <= record[0] < end_time]
        daily_stats = cls._aggregate_daily_usage(rows, start_time.date(), end_time.date())
        for created_time, _ in chat_records:
            usage = daily_stats.get(created_time.date())
            if usage is None:
                continue
            usage['chat_count'] += 1
        for created_time, _ in scripts:
            usage = daily_stats.get(created_time.date())
            if usage is not None:
                usage['create_count'] += 1

        return {
            'daily_stats': daily_stats,
            'totals': cls._merge_daily_usage(daily_stats),
            'user_messages': cls._format_records(chat_records, field='content'),
            'story_topics': cls._format_records(scripts, field='topic'),
            'profile_memories': profile_memories,
        }

    @staticmethod
    async def _query_usage_rows(
            *,
            baby_id: int,
            start_time: datetime,
            end_time: datetime,
            model: str = 'js61',
    ) -> list[dict[str, Any]]:
        """查询完整周期的设备事件，不使用接口分页上限截断统计。"""
        try:
            return await event_store.query_events(
                model=model,
                baby_id=baby_id,
                start_time=start_time,
                end_time=end_time,
                limit=None,
            )
        except Exception as ex:
            log.opt(exception=True).warning(
                '查询报告事件记录失败，baby_id={}，model={}，start_time={}，end_time={}, ex={}',
                baby_id, model, start_time, end_time, ex,
            )
            return []

    @staticmethod
    async def _query_chat_records(
            *,
            baby_id: int,
            start_time: datetime,
            end_time: datetime,
    ) -> list[TextRecord]:
        """读取聊天时间与用户消息，供对话次数统计和报告分析使用。"""
        try:
            records = await event_store.query_chats(
                baby_id=baby_id, start_time=start_time, end_time=end_time,
            )
            chat_records: list[TextRecord] = []
            for created_time, raw_content in records:
                content = raw_content if isinstance(raw_content, dict) else {}
                user_message = content.get('user_message')
                chat_records.append((created_time, user_message or None))
            return chat_records
        except Exception as ex:
            log.opt(exception=True).warning(
                '查询报告聊天记录失败，baby_id={}，start_time={}，end_time={}, ex={}', baby_id, start_time, end_time, ex,
            )
            return []

    @staticmethod
    async def _query_generated_scripts(
            *,
            db: AsyncSession,
            baby_id: int,
            start_time: datetime,
            end_time: datetime,
    ) -> list[TextRecord]:
        """一次查询完整报告周期的故事记录，之后在内存中按周拆分。"""
        try:
            records = await script_dao.get_generated_topics_by_time_range(
                db, baby_id=baby_id, start_time=start_time, end_time=end_time, limit=None,
            )
            return list(records)
        except Exception as exc:
            log.warning('查询宝宝的 AI 剧本创作记录失败，宝宝 ID={}，错误={}', baby_id, exc)
            return []

    @classmethod
    async def _query_profile_memories(
            cls,
            *,
            baby_id: int,
            start_time: datetime,
            end_time: datetime,
    ) -> str:
        """按周期读取画像记忆，仅作为分析补充，不参与用量统计。"""
        try:
            raw = await viking_memory_client.query_profile_memories(
                user_id=str(baby_id),
                query=None,
                limit=cls.REPORT_PROFILE_LIMIT,
                assistant_id=None,
                start_time=start_time,
                end_time=end_time,
            )
            return cls._limit_text(viking_memory_client.format_profile_memories(raw))
        except Exception as exc:
            log.warning('查询宝宝画像记忆失败，宝宝 ID={}，错误={}', baby_id, exc)
            return ''

    @staticmethod
    async def _query_favorite_toys(
            *,
            db: AsyncSession,
            toy_ids: list[int],
    ) -> dict[int, GetToyDetail]:
        """一次查询两周排名玩偶的详情，历史禁用玩偶仍可展示。"""
        ordered_toy_ids = list(dict.fromkeys(toy_ids))
        if not ordered_toy_ids:
            return {}

        try:
            toys = await toy_dao.get_by_ids(db, ids=ordered_toy_ids, enabled_only=False)
            return {int(toy.id): GetToyDetail.model_validate(toy) for toy in toys}
        except Exception as exc:
            log.warning('查询报告中的玩偶信息失败，错误={}', exc)
            return {}

    @staticmethod
    def _new_daily_usage() -> DailyUsageStats:
        """每次返回独立的计数字典，避免不同日期共享可变状态。"""
        return {
            'chat_count': 0,
            'active_count': 0,
            'play_count': 0,
            'create_count': 0,
            'play_prefs': {},
            'toy_counts': {},
        }

    @classmethod
    def _aggregate_daily_usage(
            cls,
            rows: list[dict[str, Any]],
            start_date: date,
            end_date: date,
    ) -> dict[date, DailyUsageStats]:
        """按事件汇总每日用量；每条事件中每个玩偶计一次，聊天记录不参与玩偶计数。"""
        daily_usage = {
            start_date + timedelta(days=offset): cls._new_daily_usage()
            for offset in range((end_date - start_date).days)
        }
        for row in rows:
            event_time = row.get('created_time')
            if not isinstance(event_time, datetime):
                continue
            event_date = timezone.from_datetime(event_time).date() if event_time.tzinfo else event_time.date()
            if event_date not in daily_usage:
                continue
            usage = daily_usage[event_date]
            for toy_id in set(row.get('toy_ids') or []):
                usage['toy_counts'][toy_id] = usage['toy_counts'].get(toy_id, 0) + 1
            service = str(row.get('service') or '').strip().lower()
            if service == 'active':
                usage['active_count'] += 1
            elif service != 'play':
                continue
            else:
                usage['play_count'] += 1
                payload = row.get('payload')
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except json.JSONDecodeError:
                        payload = None
                content_type = payload.get('content_type') if isinstance(payload, dict) else None
                if isinstance(content_type, int) and not isinstance(content_type, bool) and content_type > 0:
                    label = cls.PLAYBACK_LABELS.get(content_type, '创作')
                    usage['play_prefs'][label] = usage['play_prefs'].get(label, 0) + 1
        return daily_usage

    @classmethod
    def _merge_daily_usage(cls, daily_stats: dict[date, DailyUsageStats]) -> DailyUsageStats:
        """汇总日统计，供报告展示和分析共同使用。"""
        merged_usage = cls._new_daily_usage()
        for daily_usage in daily_stats.values():
            merged_usage['chat_count'] += daily_usage['chat_count']
            merged_usage['active_count'] += daily_usage['active_count']
            merged_usage['play_count'] += daily_usage['play_count']
            merged_usage['create_count'] += daily_usage['create_count']
            for label, count in daily_usage['play_prefs'].items():
                merged_usage['play_prefs'][label] = merged_usage['play_prefs'].get(label, 0) + count
            for toy_id, count in daily_usage['toy_counts'].items():
                merged_usage['toy_counts'][toy_id] = merged_usage['toy_counts'].get(toy_id, 0) + count
        return merged_usage

    @staticmethod
    def _favorite_toy(toy_counts: dict[int, int]) -> int | None:
        """按设备事件中的玩偶次数排名，同次数时取较小 ID 保持结果稳定。"""
        return min(toy_counts, key=lambda toy_id: (-toy_counts[toy_id], toy_id), default=None)

    @staticmethod
    def _build_trend(daily_stats: dict[date, DailyUsageStats]) -> list[ReportTrendPoint]:
        return [
            ReportTrendPoint(
                date=current_date.isoformat(),
                chat_count=usage['chat_count'],
                duration=usage['active_count'] * ACTIVE_DURATION_SECONDS,
                play_count=usage['play_count'],
                create_count=usage['create_count'],
            )
            for current_date, usage in daily_stats.items()
        ]

    @staticmethod
    def _build_play_prefs(play_prefs: dict[str, int]) -> list[PlaybackStat]:
        return [
            PlaybackStat(label=label, count=count)
            for label, count in sorted(play_prefs.items(), key=lambda item: (-item[1], item[0]))
        ]

    @classmethod
    def _format_records(
            cls,
            records: list[TextRecord],
            *,
            field: Literal['content', 'topic'],
    ) -> list[dict[str, str]]:
        """聊天和故事统一按时间升序展示，选取最近的有效文本作为分析样本。"""
        messages = [
            {'time': created_time.isoformat(timespec='seconds'), field: text}
            for created_time, message in sorted(records, key=lambda item: item[0])
            if (text := cls._limit_text(message))
        ]
        return messages[-cls.REPORT_INPUT_LIMIT:]

    @classmethod
    def _limit_text(cls, value: Any) -> str:
        text = str(value or '').strip()
        return text[:cls.REPORT_TEXT_LIMIT]

    @classmethod
    async def _build_by_llm(
            cls,
            *,
            baby_id: int,
            baby_name: str,
            current: ReportWindowData,
            previous: ReportWindowData,
    ) -> tuple[list[ReportRadarDimension], list[ReportRadarDimension], ReportFeedback]:
        """有事实数据时生成分析；模型失败不影响已计算的用量和玩偶排名。"""
        has_activity = any(
            any((
                data['totals']['chat_count'], data['totals']['active_count'],
                data['totals']['play_count'], data['totals']['create_count'],
            ))
            or data['totals']['toy_counts'] or data['user_messages'] or data['story_topics'] or data['profile_memories']
            for data in (current, previous)
        )
        if not has_activity:
            return cls._build_default_report_sections()

        try:
            prompt = cls._build_report_prompt(baby_name=baby_name, current=current, previous=previous)
            llm_content = await doubao_provider.chat(
                [
                    {'role': 'system', 'content': cls.REPORT_ANALYSIS_SYSTEM_PROMPT},
                    {'role': 'user', 'content': prompt},
                ],
                model_name=DEFAULT_DOUBAO_MINI_MODEL,
                reasoning_effort='minimal',
                temperature=0.1,
            )
            return cls._parse_llm_response(llm_content)
        except Exception as ex:
            log.opt(exception=True).warning('生成大模型报告分析失败，baby_id={}, ex={}', baby_id, ex)
            return cls._build_default_report_sections()

    @classmethod
    def _build_llm_usage(
            cls,
            data: ReportWindowData,
    ) -> dict[str, Any]:
        """使用已汇总的周统计构建分析输入，不截断统计数据。"""
        usage = data['totals']
        return {
            'overview': {
                'chat_count': usage['chat_count'],
                'duration': usage['active_count'] * ACTIVE_DURATION_SECONDS,
                'play_count': usage['play_count'],
                'create_count': usage['create_count'],
                'play_prefs': [item.model_dump() for item in cls._build_play_prefs(usage['play_prefs'])],
            },
            'daily_activity': [item.model_dump() for item in cls._build_trend(data['daily_stats'])],
        }

    @classmethod
    def _build_report_prompt(
            cls,
            *,
            baby_name: str,
            current: ReportWindowData,
            previous: ReportWindowData,
    ) -> str:
        """只将汇总数据和经过长度限制的文本作为分析依据。"""

        def encode(value: Any) -> str:
            return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

        return f'''你是儿童成长报告分析助手，请根据下方事实生成一份简洁、审慎、可执行的成长报告。

【宝宝信息】
宝宝称呼：{baby_name}

【分析任务】
1. 对比本周与上周的变化，判断趋势时优先依据使用统计数据。
2. feedback.overview 分析整体成长表现，feedback.interaction 分析用户与 AI 的互动表现，feedback.playback 分析内容播放偏好。
3. 用户聊天内容用于了解用户主动表达和兴趣；AI 故事创作主题用于了解用户提出过的创作方向。
4. 宝宝画像记忆用于补充了解兴趣、偏好和成长表现，但不能替代对应时间段内的实际使用统计。

【数据来源与事实边界】
- 使用统计来自设备事件记录。
- 用户聊天内容每条包含 time 和 content。
- 故事创作主题每条包含 time 和 topic。
- 宝宝画像记忆已按照本周和上周的时间范围分别查询。
- 故事创作主题只表示用户发起过创作请求，不表示故事已经播放或听完。
- 只能使用输入中的事实，不要根据玩偶 ID、主题或单条消息臆测用户的年龄、性格、家庭情况或发展结论。
- 数据为空、样本较少或前后差异不足时，使用保守表述和保守评分。

【输出要求】
- 只输出 JSON，不要输出 Markdown、解释、代码块或额外文字。
- JSON 顶层只能包含 current_week_radar、previous_week_radar、feedback 三个字段，结构必须严格参考下面的模板。
- current_week_radar 表示本周，previous_week_radar 表示上周，两组数据必须独立依据对应时间段进行评估。
- 两组雷达数据必须各包含五个维度，label 只能使用：表达、情感、专注、想象、逻辑。
- 所有 value 必须是 0 到 100 的整数。
- 每个 notes 输出 1 到 2 条简短中文句子；每个 advice 输出 1 条具体、自然、可执行的中文建议。
- 数据不足时可表述为“本周暂无相关记录”或“上周暂无相关记录，因此暂不能判断变化”。
- 不要在 JSON 中增加模板之外的字段，不要输出 favorite_toy 等原始统计字段。

【JSON 模板】
{encode(cls.REPORT_OUTPUT_TEMPLATE)}

【本周数据】
使用统计：{encode(cls._build_llm_usage(current))}
用户聊天内容：{encode(current['user_messages'])}
AI 故事创作主题：{encode(current['story_topics'])}
宝宝画像记忆：{current['profile_memories'] or '暂无相关记录'}

【上周数据】
使用统计：{encode(cls._build_llm_usage(previous))}
用户聊天内容：{encode(previous['user_messages'])}
AI 故事创作主题：{encode(previous['story_topics'])}
宝宝画像记忆：{previous['profile_memories'] or '暂无相关记录'}
'''

    @classmethod
    def _parse_llm_response(
            cls,
            content: str,
    ) -> tuple[list[ReportRadarDimension], list[ReportRadarDimension], ReportFeedback]:
        """验证分析结果；缺少内容时使用默认值，非法雷达维度或分数按分析失败处理。"""
        fallback_current_radar, fallback_previous_radar, fallback_feedback = cls._build_default_report_sections()

        if not content:
            return fallback_current_radar, fallback_previous_radar, fallback_feedback

        try:
            payload = json.loads(content)
            if not isinstance(payload, dict):
                raise ValueError('报告分析结果必须是 JSON 对象')

            feedback_data = payload.get('feedback')
            radars = []
            for field, fallback in (
                    ('current_week_radar', fallback_current_radar),
                    ('previous_week_radar', fallback_previous_radar),
            ):
                items = payload.get(field)
                if not items:
                    radars.append(fallback)
                    continue
                dimensions = [ReportRadarDimension.model_validate(item) for item in items]
                by_label = {item.label: item for item in dimensions}
                if len(dimensions) != len(cls.RADAR_LABELS) or set(by_label) != set(cls.RADAR_LABELS):
                    raise ValueError(f'{field} 必须包含五个指定且不重复的维度')
                if any(not 0 <= item.value <= 100 for item in dimensions):
                    raise ValueError(f'{field} 分数必须在 0 到 100 之间')
                radars.append([by_label[label] for label in cls.RADAR_LABELS])
            feedback = (
                ReportFeedback.model_validate(feedback_data)
                if isinstance(feedback_data, dict)
                else fallback_feedback
            )
            return radars[0], radars[1], feedback
        except Exception as exc:
            log.warning('解析大模型报告分析结果失败，错误={}', exc)
            return fallback_current_radar, fallback_previous_radar, fallback_feedback

    @classmethod
    def _build_default_report_sections(
            cls,
    ) -> tuple[list[ReportRadarDimension], list[ReportRadarDimension], ReportFeedback]:
        """无数据或分析失败时返回独立的零分雷达和保守建议。"""
        feedback = ReportFeedback(
            overview=ReportFeedbackSection(
                notes=['这一阶段的使用记录还比较有限，孩子在整体成长表现上的变化还需要放在更连续的陪伴中慢慢观察。'],
                advice=['先保持稳定、放松的陪伴节奏，在聊天、共读和游戏中多关注孩子愿意回应的内容。'],
            ),
            interaction=ReportFeedbackSection(
                notes=['从目前有限的互动记录来看，孩子在表达、回应和持续参与上的表现，还需要更多日常互动来继续观察。'],
                advice=['多采用开放式提问和轮流回应的方式，鼓励孩子多说一点、多回应一点。'],
            ),
            playback=ReportFeedbackSection(
                notes=['现阶段可参考的收听记录还不多，孩子对内容类型和收听方式的偏好仍可以在后续陪伴中慢慢看见。'],
                advice=['提供不同主题和节奏的内容，顺着孩子愿意重复收听的内容继续延展。'],
            ),
        )

        return (
            [ReportRadarDimension(label=label, value=0) for label in cls.RADAR_LABELS],
            [ReportRadarDimension(label=label, value=0) for label in cls.RADAR_LABELS],
            feedback,
        )

    @classmethod
    def _resolve_report_window(cls) -> tuple[datetime, datetime]:
        """以今天零点为结束，取此前两个完整的 7 天周期。"""
        end_time = datetime.combine(timezone.now().date(), time.min, tzinfo=timezone.tz_info)
        return end_time - timedelta(days=cls.REPORT_DAYS), end_time

    @staticmethod
    async def _get_cached_report(key: str) -> UsageReport | None:
        """读取并验证报告缓存，Redis 故障或缓存损坏时按未命中处理。"""
        try:
            payload = await redis_client.get(key)
            return UsageReport.model_validate_json(payload) if payload else None
        except Exception as ex:
            log.opt(exception=True).warning('读取使用报告缓存失败，key={}, ex={}', key, ex)
            return None

    @staticmethod
    async def _cache_report(key: str, report: UsageReport, *, expires_at: datetime) -> None:
        """缓存到报告周期对应的次日零点，写入失败不影响本次返回。"""
        try:
            ttl = int((expires_at - timezone.now()).total_seconds())
            if ttl > 0:
                await redis_client.set(key, report.model_dump_json(), ex=ttl)
        except Exception as ex:
            log.opt(exception=True).warning('写入使用报告缓存失败，key={}, ex={}', key, ex)


report_service = ReportService()
