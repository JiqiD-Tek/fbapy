"""报告生成、缓存边界和大模型降级的回归检查。"""

import asyncio
import json

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.cloud.schema.resource.report import UsageReport
from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.resource.report_service import ReportService
from backend.common.exception import errors
from backend.common.providers.doubao import doubao_provider
from backend.database.redis import redis_client
from backend.utils.timezone import timezone


def _empty_window():
    return {
        'daily_stats': {}, 'totals': ReportService._new_daily_usage(),
        'user_messages': [], 'story_topics': [], 'profile_memories': '',
    }


def test_cache_hit_still_checks_baby_ownership(monkeypatch):
    async def run():
        cached = UsageReport()
        owner = AsyncMock(return_value=SimpleNamespace(id=1, name='宝贝'))
        read = AsyncMock(return_value=cached.model_dump_json())
        build = AsyncMock()
        monkeypatch.setattr(baby_service, 'get', owner)
        monkeypatch.setattr(redis_client, 'get', read)
        monkeypatch.setattr(ReportService, '_build_usage_report', build)

        assert await ReportService().get_usage_report(db=None, user_id=2, baby_id=1) == cached
        owner.assert_awaited_once_with(db=None, user_id=2, pk=1)
        build.assert_not_awaited()
        read.reset_mock()
        owner.side_effect = errors.NotFoundError(msg='宝宝不存在')
        with pytest.raises(errors.NotFoundError):
            await ReportService().get_usage_report(db=None, user_id=3, baby_id=1)
        read.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize('cache_error', [ConnectionError('Redis unavailable'), '{invalid-json'])
def test_cache_failure_does_not_prevent_report(monkeypatch, cache_error):
    async def run():
        monkeypatch.setattr(baby_service, 'get', AsyncMock(return_value=SimpleNamespace(id=1, name='宝贝')))
        read = AsyncMock()
        if isinstance(cache_error, Exception):
            read.side_effect = cache_error
        else:
            read.return_value = cache_error
        monkeypatch.setattr(redis_client, 'get', read)
        monkeypatch.setattr(redis_client, 'set', AsyncMock(side_effect=ConnectionError('Redis unavailable')))
        expected = UsageReport()
        monkeypatch.setattr(ReportService, '_build_usage_report', AsyncMock(return_value=expected))
        assert await ReportService().get_usage_report(db=None, user_id=1, baby_id=1) == expected

    asyncio.run(run())


def test_midnight_uses_new_period_and_does_not_cache_expired_period(monkeypatch):
    async def run():
        clock = [datetime(2026, 12, 8, 23, 59, 59, tzinfo=timezone.tz_info)]
        monkeypatch.setattr(timezone, 'now', lambda: clock[0])
        monkeypatch.setattr(baby_service, 'get', AsyncMock(return_value=SimpleNamespace(id=1, name='宝贝')))
        read = AsyncMock(return_value=None)
        write = AsyncMock()
        monkeypatch.setattr(redis_client, 'get', read)
        monkeypatch.setattr(redis_client, 'set', write)

        async def build(**kwargs):
            clock[0] = datetime(2026, 12, 9, 0, 0, 1, tzinfo=timezone.tz_info)
            return UsageReport()

        build_report = AsyncMock(side_effect=build)
        monkeypatch.setattr(ReportService, '_build_usage_report', build_report)
        service = ReportService()
        await service.get_usage_report(db=None, user_id=1, baby_id=1)
        write.assert_not_awaited()
        await service.get_usage_report(db=None, user_id=1, baby_id=1)
        assert build_report.await_count == 2
        assert {call.args[0] for call in read.await_args_list} == {
            'fba:report:usage:1:2026-12-08', 'fba:report:usage:1:2026-12-09',
        }
        assert write.await_args.args[0] == 'fba:report:usage:1:2026-12-09'
        assert write.await_args.kwargs['ex'] == 86399

    asyncio.run(run())


def test_concurrent_requests_reuse_generated_report(monkeypatch):
    async def run():
        monkeypatch.setattr(ReportService, '_usage_report_lock', asyncio.Lock())
        monkeypatch.setattr(baby_service, 'get', AsyncMock(return_value=SimpleNamespace(id=1, name='宝贝')))
        cache = {}

        async def read(key):
            return cache.get(key)

        async def write(key, value, **kwargs):
            cache[key] = value

        async def build(**kwargs):
            await asyncio.sleep(0)
            return UsageReport()

        build_report = AsyncMock(side_effect=build)
        monkeypatch.setattr(redis_client, 'get', read)
        monkeypatch.setattr(redis_client, 'set', write)
        monkeypatch.setattr(ReportService, '_build_usage_report', build_report)
        service = ReportService()
        first, second = await asyncio.gather(
            service.get_usage_report(db=None, user_id=1, baby_id=1),
            service.get_usage_report(db=None, user_id=1, baby_id=1),
        )
        assert first == second
        build_report.assert_awaited_once()

    asyncio.run(run())


def test_text_limit_does_not_let_blank_records_displace_valid_samples(monkeypatch):
    start = datetime(2026, 12, 1, tzinfo=timezone.tz_info)
    monkeypatch.setattr(ReportService, 'REPORT_INPUT_LIMIT', 2)
    records = [(start + timedelta(seconds=index), text) for index, text in enumerate(['旧故事', '第二条', '最新', ' '])]
    result = ReportService._format_records(list(reversed(records)), field='topic')
    assert [item['topic'] for item in result] == ['第二条', '最新']


def test_daily_statistics_use_project_timezone_and_tolerate_invalid_playback_type():
    start = datetime(2026, 12, 8, tzinfo=timezone.tz_info)
    rows = [
        {'created_time': start.astimezone(UTC), 'service': 'play', 'payload': '{"content_type":1}'},
        {'created_time': start, 'service': 'play', 'payload': {'content_type': []}},
        {'created_time': start, 'service': 'play', 'payload': {'content_type': 6}},
    ]
    stats = ReportService._aggregate_daily_usage(rows, start.date(), (start + timedelta(days=1)).date())
    assert stats[start.date()]['play_count'] == 3
    assert stats[start.date()]['play_prefs'] == {'语言': 1, '创作': 1}


def test_empty_report_skips_llm_but_creation_count_is_activity(monkeypatch):
    async def run():
        chat = AsyncMock(return_value='{}')
        monkeypatch.setattr(doubao_provider, 'chat', chat)
        current, previous = _empty_window(), _empty_window()
        await ReportService._build_by_llm(baby_id=1, baby_name='宝贝', current=current, previous=previous)
        chat.assert_not_awaited()
        current['totals']['create_count'] = 1
        await ReportService._build_by_llm(baby_id=1, baby_name='宝贝', current=current, previous=previous)
        chat.assert_awaited_once()
        chat.side_effect = ConnectionError('Model unavailable')
        result = await ReportService._build_by_llm(baby_id=1, baby_name='宝贝', current=current, previous=previous)
        assert all(item.value == 0 for item in result[0])
        assert result[2].overview.advice

    asyncio.run(run())


@pytest.mark.parametrize('kind', ['bad_json', 'wrong_label', 'duplicate_label', 'out_of_range'])
def test_invalid_analysis_returns_safe_defaults(kind):
    payload = json.loads(json.dumps(ReportService.REPORT_OUTPUT_TEMPLATE, ensure_ascii=False))
    if kind == 'wrong_label':
        payload['current_week_radar'][0]['label'] = '未知'
    elif kind == 'duplicate_label':
        payload['current_week_radar'][0]['label'] = payload['current_week_radar'][1]['label']
    elif kind == 'out_of_range':
        payload['current_week_radar'][0]['value'] = 101
    current, previous, feedback = ReportService._parse_llm_response(
        'invalid-json' if kind == 'bad_json' else json.dumps(payload, ensure_ascii=False),
    )
    assert [item.label for item in current] == list(ReportService.RADAR_LABELS)
    assert all(item.value == 0 for item in current + previous)
    assert feedback.overview.advice


def test_valid_analysis_preserves_distinct_weekly_scores():
    payload = {
        'current_week_radar': [{'label': label, 'value': 70} for label in reversed(ReportService.RADAR_LABELS)],
        'previous_week_radar': [{'label': label, 'value': 30} for label in ReportService.RADAR_LABELS],
    }
    current, previous, _ = ReportService._parse_llm_response(json.dumps(payload, ensure_ascii=False))
    assert [item.label for item in current] == list(ReportService.RADAR_LABELS)
    assert all(item.value == 70 for item in current)
    assert all(item.value == 30 for item in previous)
