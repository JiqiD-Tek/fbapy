import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.app.cloud.model import UserQuotaRecharge
from backend.app.cloud.service.recharge_service import RechargeService
from backend.common.exception import errors


def test_polling_retries_query_errors_until_paid(monkeypatch):
    async def run():
        query = AsyncMock(side_effect=[
            errors.GatewayError(msg='暂时无法查询'),
            SimpleNamespace(status=UserQuotaRecharge.STATUS_PENDING),
            SimpleNamespace(status=UserQuotaRecharge.STATUS_PAID),
        ])
        monkeypatch.setattr(RechargeService, 'sync_recharge', query)
        monkeypatch.setattr(RechargeService, 'POLL_INTERVAL_SECONDS', 0)
        await RechargeService.poll_recharge('test-order')
        assert query.await_count == 3

    asyncio.run(run())


def test_polling_timeout_keeps_order_pending(monkeypatch):
    async def run():
        query = AsyncMock()
        monkeypatch.setattr(RechargeService, 'sync_recharge', query)
        monkeypatch.setattr(RechargeService, 'POLL_TIMEOUT_SECONDS', 0)
        await RechargeService.poll_recharge('test-order')
        query.assert_not_awaited()

    asyncio.run(run())
