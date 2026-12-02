# -*- coding: UTF-8 -*-
"""微信支付 V3 JSAPI provider。"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid

from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable

from wechatpayv3 import WeChatPay, WeChatPayType

from backend.common.exception import errors
from backend.common.log import log
from backend.core.conf import settings
from backend.utils.timezone import timezone


class WechatPayServiceV3:
    """微信支付 V3 JSAPI 统一服务。

    网络调用使用 ``asyncio.to_thread``，避免同步 SDK 阻塞 FastAPI 事件循环。
    私钥和支付客户端采用延迟初始化，未配置支付时不会影响应用启动。
    """

    TIME_OUT = 600

    def __init__(self) -> None:
        self.appid = settings.WECHAT_PAY_APPID.strip()
        self.mch_id = settings.WECHAT_PAY_MCH_ID.strip()
        self.api_v3_key = settings.WECHAT_PAY_API_V3_KEY.strip()
        self.cert_serial_no = settings.WECHAT_PAY_CERT_SERIAL_NO.strip()
        self.cert_dir = settings.WECHAT_PAY_CERT_DIR.strip()
        self.private_key_path = settings.WECHAT_PAY_PRIVATE_KEY_PATH.strip()
        self.notify_url = settings.WECHAT_PAY_NOTIFY_URL.strip()
        self.timeout = settings.WECHAT_PAY_TIMEOUT_SECONDS
        self._client: WeChatPay | None = None
        self._client_lock = threading.Lock()

    def _read_private_key(self) -> str:
        if not self.private_key_path:
            raise errors.ServerError(msg='微信支付未配置 WECHAT_PAY_PRIVATE_KEY_PATH')
        path = Path(self.private_key_path).expanduser()
        try:
            return path.read_text(encoding='utf-8')
        except OSError as exc:
            raise errors.ServerError(msg=f'微信支付私钥读取失败：{path}') from exc

    def _get_client(self) -> WeChatPay:
        if self._client is not None:
            return self._client

        with self._client_lock:
            if self._client is not None:
                return self._client

            self._client = WeChatPay(
                wechatpay_type=WeChatPayType.JSAPI,
                mchid=self.mch_id,
                private_key=self._read_private_key(),
                cert_serial_no=self.cert_serial_no,
                apiv3_key=self.api_v3_key,
                appid=self.appid,
                notify_url=self.notify_url,
                cert_dir=self.cert_dir,
                timeout=self.timeout,
                logger=log,
            )
            return self._client

    @staticmethod
    def _required(value: object, field_name: str) -> str:
        normalized = str(value or '').strip()
        if not normalized:
            raise errors.RequestError(msg=f'{field_name} 不能为空')
        return normalized

    @staticmethod
    def _to_fen(amount: int | float | str | Decimal) -> int:
        try:
            value = Decimal(str(amount))
        except (InvalidOperation, ValueError) as exc:
            raise errors.RequestError(msg='支付金额格式不正确') from exc
        if not value.is_finite() or value <= 0:
            raise errors.RequestError(msg='支付金额必须大于 0')
        return int((value * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    @staticmethod
    def _parse_result(*, method: str, code: int, message: str) -> dict[str, Any]:
        if code != 200:
            raise errors.GatewayError(msg=f'微信支付 {method} 调用失败：code={code}，message={message}')
        try:
            payload = json.loads(message)
        except (TypeError, json.JSONDecodeError) as exc:
            raise errors.GatewayError(msg=f'微信支付 {method} 返回了无效 JSON') from exc
        if not isinstance(payload, dict):
            raise errors.GatewayError(msg=f'微信支付 {method} 返回数据格式非法', data=payload)
        return payload

    async def _run(self, method: str, func: Callable[..., tuple[int, str]], **kwargs: Any) -> dict[str, Any]:
        try:
            code, message = await asyncio.to_thread(func, **kwargs)
        except errors.BaseExceptionError:
            raise
        except Exception as exc:
            log.error(f'微信支付 {method} 调用异常：{exc!r}')
            raise errors.GatewayError(msg=f'微信支付 {method} 调用异常：{exc}') from exc
        log.info(f'wechat [method={method}, code={code}, message={message}]')
        return self._parse_result(method=method, code=code, message=message)

    def sign_prepay_id(self, prepay_id: str) -> dict[str, str]:
        prepay_id = self._required(prepay_id, 'prepay_id')
        if not self.appid:
            raise errors.ServerError(msg='微信支付未配置 WECHAT_PAY_APPID 或 MINI_APPID')
        timestamp = str(int(timezone.now().timestamp()))
        nonce_str = uuid.uuid4().hex
        package = f'prepay_id={prepay_id}'
        pay_sign = self._get_client().sign([self.appid, timestamp, nonce_str, package])
        return {
            'timeStamp': timestamp,
            'nonceStr': nonce_str,
            'package': package,
            'signType': 'RSA',
            'paySign': pay_sign,
        }

    async def pay(
            self,
            openid: str,
            out_trade_no: str,
            total_amount: int | float | str | Decimal,
            desc: str = '支付',
            notify_url: str | None = None,
    ) -> dict[str, Any]:
        openid = self._required(openid, 'openid')
        out_trade_no = self._required(out_trade_no, 'out_trade_no')
        desc = self._required(desc, 'desc')
        amount = self._to_fen(total_amount)
        time_expire = (timezone.now() + timedelta(seconds=self.TIME_OUT)).isoformat(timespec='seconds')
        return await self._run(
            'wechat.pay',
            self._get_client().pay,
            time_expire=time_expire,
            payer={'openid': openid},
            description=desc,
            out_trade_no=out_trade_no,
            amount={'total': amount},
            pay_type=WeChatPayType.JSAPI,
            notify_url=str(notify_url or '').strip() or None,
        )

    async def query(self, out_trade_no: str) -> dict[str, Any]:
        return await self._run(
            'wechat.query',
            self._get_client().query,
            out_trade_no=self._required(out_trade_no, 'out_trade_no'),
        )

    async def refund(
            self,
            out_refund_no: str,
            out_trade_no: str,
            refund_amount: int | float | str | Decimal,
            total_amount: int | float | str | Decimal,
            notify_url: str | None = None,
    ) -> dict[str, Any]:
        refund = self._to_fen(refund_amount)
        total = self._to_fen(total_amount)
        if refund > total:
            raise errors.RequestError(msg='退款金额不能大于订单金额')
        return await self._run(
            'wechat.refund',
            self._get_client().refund,
            out_refund_no=self._required(out_refund_no, 'out_refund_no'),
            out_trade_no=self._required(out_trade_no, 'out_trade_no'),
            notify_url=str(notify_url or '').strip() or None,
            amount={'refund': refund, 'total': total, 'currency': 'CNY'},
        )

    async def query_refund(self, out_refund_no: str) -> dict[str, Any]:
        return await self._run(
            'wechat.query_refund',
            self._get_client().query_refund,
            out_refund_no=self._required(out_refund_no, 'out_refund_no'),
        )

    def callback(self, headers: dict[str, str], body: str | bytes) -> Any:
        return self._get_client().callback(headers, body)

    async def close(self) -> None:
        self._client = None


wechat_pay_service_v3 = WechatPayServiceV3()
