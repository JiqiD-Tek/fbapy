"""报告的玩偶次数只来自设备事件，聊天用于对话次数与内容。"""

import asyncio

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.app.cloud.crud.crud_toy import toy_dao
from backend.app.cloud.crud.resource.crud_script import script_dao
from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.device.store.event_store import event_store
from backend.app.cloud.service.resource.report_service import ReportService
from backend.database.redis import redis_client
from backend.utils.timezone import timezone


def test_chat_does_not_contribute_to_toy_counts(monkeypatch):
    async def run():
        start = datetime(2026, 12, 1, tzinfo=timezone.tz_info)
        monkeypatch.setattr(event_store, 'query_chats', AsyncMock(return_value=[
            (start, {'user_message': '你好', 'replies': [
                {'toy_id': 1}, {'toy_id': 1}, {'toy_id': 2}, {'toy_id': '2'},
            ]}),
            (start + timedelta(seconds=1), {'user_message': '再说一个', 'replies': [{'toy_id': 2}]}),
        ]))
        monkeypatch.setattr(ReportService, '_query_usage_rows', AsyncMock(return_value=[]))
        monkeypatch.setattr(ReportService, '_query_profile_memories', AsyncMock(return_value=''))
        data = await ReportService._query_window_data(
            baby_id=1, start_time=start, end_time=start + timedelta(days=7), generated_scripts=[],
        )
        assert data['totals']['toy_counts'] == {}
        assert data['daily_stats'][start.date()]['toy_counts'] == {}
        assert ReportService._favorite_toy(data['totals']['toy_counts']) is None
        assert data['daily_stats'][start.date()]['chat_count'] == 2
        assert len(data['user_messages']) == 2

    asyncio.run(run())


def test_each_event_counts_each_toy_once_across_services():
    start = datetime(2026, 12, 1, tzinfo=timezone.tz_info)
    end = start + timedelta(days=7)
    rows = [
        {'created_time': start, 'service': 'play', 'toy_ids': [1, 1, 2]},
        {'created_time': start, 'service': 'active', 'toy_ids': [2]},
        {'created_time': start + timedelta(days=1), 'service': 'chat', 'toy_ids': [2, 3]},
        {'created_time': start, 'service': 'play'},
        {'created_time': start - timedelta(seconds=1), 'toy_ids': [9]},
        {'created_time': end, 'toy_ids': [9]},
    ]
    stats = ReportService._aggregate_daily_usage(rows, start.date(), end.date())
    assert stats[start.date()]['toy_counts'] == {1: 1, 2: 2}
    assert stats[(start + timedelta(days=1)).date()]['toy_counts'] == {2: 1, 3: 1}
    counts = ReportService._merge_daily_usage(stats)['toy_counts']
    assert counts == {1: 1, 2: 3, 3: 1}
    assert ReportService._favorite_toy(counts) == 2
    assert ReportService._favorite_toy({3: 1, 1: 1}) == 1


def test_usage_report_returns_weekly_favorite_toy_details_from_events(monkeypatch):
    async def run():
        start = datetime(2026, 12, 1, tzinfo=timezone.tz_info)
        split = start + timedelta(days=7)
        end = start + timedelta(days=14)
        rows = [
            {'created_time': split - timedelta(seconds=1), 'service': 'play', 'toy_ids': [1]},
            {'created_time': split, 'service': 'play', 'toy_ids': [2, 2, 3]},
            {'created_time': split + timedelta(seconds=1), 'service': 'play', 'toy_ids': [2]},
        ]

        async def query_events(**kwargs):
            assert kwargs['limit'] is None
            return [row for row in rows if kwargs['start_time'] <= row['created_time'] < kwargs['end_time']]

        # 聊天回复中的玩偶 3 再多，也不能改变从设备事件计算的排名。
        async def query_chats(**kwargs):
            return [(kwargs['start_time'], {'user_message': '你好', 'replies': [{'toy_id': 3}] * 10})]

        monkeypatch.setattr(event_store, 'query_events', query_events)
        monkeypatch.setattr(event_store, 'query_chats', query_chats)
        monkeypatch.setattr(ReportService, '_resolve_report_window', staticmethod(lambda: (start, end)))
        query_scripts = AsyncMock(return_value=[
            (split - timedelta(seconds=1), '上周的故事'),
            (split, '本周的故事'),
            (end, '下个周期的故事'),
        ])
        monkeypatch.setattr(script_dao, 'get_generated_topics_by_time_range', query_scripts)
        monkeypatch.setattr(ReportService, '_query_profile_memories', AsyncMock(return_value=''))
        monkeypatch.setattr(ReportService, '_build_by_llm', AsyncMock(
            return_value=ReportService._build_default_report_sections(),
        ))
        monkeypatch.setattr(baby_service, 'get', AsyncMock(return_value=SimpleNamespace(id=1, name='宝贝')))
        query_toys = AsyncMock(return_value=[
            SimpleNamespace(id=1, name='玩偶一', created_time=start),
            SimpleNamespace(id=2, name='玩偶二', created_time=start),
        ])
        monkeypatch.setattr(toy_dao, 'get_by_ids', query_toys)
        monkeypatch.setattr(redis_client, 'get', AsyncMock(return_value=None))
        monkeypatch.setattr(redis_client, 'set', AsyncMock())

        report = await ReportService().get_usage_report(db=None, user_id=1, baby_id=1)
        assert report.overview.previous_week_favorite_toy.id == 1
        assert report.overview.previous_week_favorite_toy.name == '玩偶一'
        assert report.overview.current_week_favorite_toy.id == 2
        assert report.overview.current_week_favorite_toy.name == '玩偶二'
        assert report.overview.current_week_chat_count == report.overview.previous_week_chat_count == 1
        assert report.overview.previous_week_play_count == 1
        assert report.overview.current_week_play_count == 2
        assert report.overview.previous_week_create_count == report.overview.current_week_create_count == 1
        query_scripts.assert_awaited_once_with(None, baby_id=1, start_time=start, end_time=end, limit=None)
        assert query_toys.await_args.kwargs['ids'] == [2, 1]
        assert redis_client.set.await_args.args[0] == 'fba:report:usage:1:2026-12-15'

    asyncio.run(run())


def test_report_queries_all_events_in_period(monkeypatch):
    async def run():
        start = datetime(2026, 12, 1, tzinfo=timezone.tz_info)
        rows = [{'created_time': start, 'service': 'play', 'toy_ids': [1]} for _ in range(2001)]
        query = AsyncMock(return_value=rows)
        monkeypatch.setattr(event_store, 'query_events', query)
        result = await ReportService._query_usage_rows(
            baby_id=1, start_time=start, end_time=start + timedelta(days=7),
        )
        assert query.await_args.kwargs['limit'] is None
        stats = ReportService._aggregate_daily_usage(result, start.date(), (start + timedelta(days=7)).date())
        assert stats[start.date()]['play_count'] == 2001
        assert stats[start.date()]['toy_counts'] == {1: 2001}

    asyncio.run(run())
