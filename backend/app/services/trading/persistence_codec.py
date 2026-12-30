"""交易事件失败记录的载荷编解码。写入和重放共用同一套字段约定。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.core.events import Topics
from app.domain.accounts import AccountData
from app.domain.contracts import ContractData
from app.domain.enums import Direction, Exchange, Offset, OptionType, OrderType, Product, Status
from app.domain.orders import OrderData
from app.domain.positions import PositionData
from app.domain.quotes import QuoteData
from app.domain.trades import TradeData


def _encode_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.isoformat()
    return value.astimezone(UTC).isoformat()


def _decode_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("datetime 必须是字符串或 null")
    return datetime.fromisoformat(value)


def _require_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"字段 {key} 必须是字符串")
    return value


def _optional_str(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"字段 {key} 必须是字符串或 null")
    return value


def _require_float(payload: dict[str, Any], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"字段 {key} 必须是数值")
    return float(value)


def _optional_float(payload: dict[str, Any], key: str) -> float | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"字段 {key} 必须是数值或 null")
    return float(value)


def _require_int(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"字段 {key} 必须是整数")
    return value


def _require_bool(payload: dict[str, Any], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"字段 {key} 必须是布尔值")
    return value


def serialize_payload(topic_name: str, data: object) -> dict[str, Any]:
    """把领域事件转为最小恢复载荷（枚举为机器码，时间为 ISO 字符串）。"""
    if topic_name == Topics.ORDER.name and isinstance(data, OrderData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "order_id": data.order_id,
            "type": data.type.value,
            "direction": data.direction.value if data.direction is not None else None,
            "offset": data.offset.value,
            "price": data.price,
            "volume": data.volume,
            "traded": data.traded,
            "status": data.status.value,
            "datetime": _encode_datetime(data.datetime),
            "reference": data.reference,
        }
    if topic_name == Topics.TRADE.name and isinstance(data, TradeData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "order_id": data.order_id,
            "trade_id": data.trade_id,
            "direction": data.direction.value if data.direction is not None else None,
            "offset": data.offset.value,
            "price": data.price,
            "volume": data.volume,
            "datetime": _encode_datetime(data.datetime),
        }
    if topic_name == Topics.POSITION.name and isinstance(data, PositionData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "direction": data.direction.value,
            "volume": data.volume,
            "frozen": data.frozen,
            "price": data.price,
            "pnl": data.pnl,
            "yd_volume": data.yd_volume,
        }
    if topic_name == Topics.ACCOUNT.name and isinstance(data, AccountData):
        return {
            "gateway_name": data.gateway_name,
            "account_id": data.account_id,
            "balance": data.balance,
            "frozen": data.frozen,
        }
    if topic_name == Topics.CONTRACT.name and isinstance(data, ContractData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "name": data.name,
            "product": data.product.value,
            "size": data.size,
            "pricetick": data.pricetick,
            "min_volume": data.min_volume,
            "max_volume": data.max_volume,
            "stop_supported": data.stop_supported,
            "net_position": data.net_position,
            "history_data": data.history_data,
            "option_strike": data.option_strike,
            "option_underlying_key": data.option_underlying_key,
            "option_type": (
                data.option_type.value if data.option_type is not None else None
            ),
            "option_listed": _encode_datetime(data.option_listed),
            "option_expiry": _encode_datetime(data.option_expiry),
            "option_portfolio": data.option_portfolio,
            "option_index": data.option_index,
        }
    if topic_name == Topics.QUOTE.name and isinstance(data, QuoteData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "quote_id": data.quote_id,
            "bid_price": data.bid_price,
            "bid_volume": data.bid_volume,
            "ask_price": data.ask_price,
            "ask_volume": data.ask_volume,
            "bid_offset": data.bid_offset.value,
            "ask_offset": data.ask_offset.value,
            "status": data.status.value,
            "datetime": _encode_datetime(data.datetime),
            "reference": data.reference,
        }
    raise ValueError(f"不支持的事件主题或载荷：topic={topic_name}")


def deserialize_payload(topic_name: str, payload: dict[str, Any]) -> object:
    """从最小恢复载荷还原领域事件；字段缺失或非法时抛 ``ValueError`` / ``TypeError``。"""
    if topic_name == Topics.ORDER.name:
        direction = _optional_str(payload, "direction")
        return OrderData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            order_id=_require_str(payload, "order_id"),
            type=OrderType(_require_str(payload, "type")),
            direction=Direction(direction) if direction is not None else None,
            offset=Offset(_require_str(payload, "offset")),
            price=_require_float(payload, "price"),
            volume=_require_float(payload, "volume"),
            traded=_require_float(payload, "traded"),
            status=Status(_require_str(payload, "status")),
            datetime=_decode_datetime(payload.get("datetime")),
            reference=_require_str(payload, "reference"),
        )
    if topic_name == Topics.TRADE.name:
        direction = _optional_str(payload, "direction")
        return TradeData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            order_id=_require_str(payload, "order_id"),
            trade_id=_require_str(payload, "trade_id"),
            direction=Direction(direction) if direction is not None else None,
            offset=Offset(_require_str(payload, "offset")),
            price=_require_float(payload, "price"),
            volume=_require_float(payload, "volume"),
            datetime=_decode_datetime(payload.get("datetime")),
        )
    if topic_name == Topics.POSITION.name:
        return PositionData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            direction=Direction(_require_str(payload, "direction")),
            volume=_require_float(payload, "volume"),
            frozen=_require_float(payload, "frozen"),
            price=_require_float(payload, "price"),
            pnl=_require_float(payload, "pnl"),
            yd_volume=_require_float(payload, "yd_volume"),
        )
    if topic_name == Topics.ACCOUNT.name:
        return AccountData(
            gateway_name=_require_str(payload, "gateway_name"),
            account_id=_require_str(payload, "account_id"),
            balance=_require_float(payload, "balance"),
            frozen=_require_float(payload, "frozen"),
        )
    if topic_name == Topics.CONTRACT.name:
        option_type = _optional_str(payload, "option_type")
        return ContractData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            name=_require_str(payload, "name"),
            product=Product(_require_str(payload, "product")),
            size=_require_float(payload, "size"),
            pricetick=_require_float(payload, "pricetick"),
            min_volume=_require_float(payload, "min_volume"),
            max_volume=_optional_float(payload, "max_volume"),
            stop_supported=_require_bool(payload, "stop_supported"),
            net_position=_require_bool(payload, "net_position"),
            history_data=_require_bool(payload, "history_data"),
            option_strike=_optional_float(payload, "option_strike"),
            option_underlying_key=_optional_str(payload, "option_underlying_key"),
            option_type=OptionType(option_type) if option_type is not None else None,
            option_listed=_decode_datetime(payload.get("option_listed")),
            option_expiry=_decode_datetime(payload.get("option_expiry")),
            option_portfolio=_optional_str(payload, "option_portfolio"),
            option_index=_optional_str(payload, "option_index"),
        )
    if topic_name == Topics.QUOTE.name:
        return QuoteData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            quote_id=_require_str(payload, "quote_id"),
            bid_price=_require_float(payload, "bid_price"),
            bid_volume=_require_int(payload, "bid_volume"),
            ask_price=_require_float(payload, "ask_price"),
            ask_volume=_require_int(payload, "ask_volume"),
            bid_offset=Offset(_require_str(payload, "bid_offset")),
            ask_offset=Offset(_require_str(payload, "ask_offset")),
            status=Status(_require_str(payload, "status")),
            datetime=_decode_datetime(payload.get("datetime")),
            reference=_require_str(payload, "reference"),
        )
    raise ValueError(f"不支持的事件主题：{topic_name}")
