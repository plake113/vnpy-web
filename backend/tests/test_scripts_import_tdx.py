"""一次性导入脚本的解析测试：垃圾前缀、结束时间换算、竞价合并、区间与品种推断。

脚本不在 ``app`` 包里（一次性工具，不参与应用启动），这里按文件路径加载。
导入阶段**不做 OHLC 校验**（异常值留给导入后检查），测试也据此断言。
"""

from __future__ import annotations

import importlib.util
import struct
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from zoneinfo import ZoneInfo

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND_DIR / "scripts" / "import_tdx.py"

TZ = ZoneInfo("Asia/Shanghai")
#: 成交量是无符号 uint32；用 ``i`` 会把 > 21.47 亿股解成负数。
_RECORD = struct.Struct("<HHfffffII")


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("import_tdx_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["import_tdx_script"] = module
    spec.loader.exec_module(module)
    return module


tdx = load_script()


def tdx_date(year: int, month: int, day: int) -> int:
    return (year - 2004) * 2048 + month * 100 + day


def record(
    *,
    year: int = 2026,
    month: int = 11,
    day: int = 17,
    minute: int = 571,
    open_price: float = 101.0,
    high: float = 102.0,
    low: float = 100.5,
    close: float = 101.5,
    amount: float = 505.0,
    volume: int = 5,
) -> bytes:
    return _RECORD.pack(
        tdx_date(year, month, day),
        minute,
        open_price,
        high,
        low,
        close,
        amount,
        volume,
        0,
    )


def write_file(tmp_path: Path) -> Path:
    path = tmp_path / "sh600000.lc1"
    path.write_bytes(
        b"".join(
            [
                # 垃圾前缀：日期解出来是 2032 年
                record(year=2032, month=6, day=9, minute=570),
                record(year=2032, month=6, day=9, minute=571),
                # 09:30 集合竞价
                record(
                    minute=570,
                    open_price=100,
                    high=100,
                    low=100,
                    close=100,
                    amount=1000,
                    volume=10,
                ),
                # 正常分钟线
                record(minute=571),
                record(
                    minute=572,
                    open_price=101.5,
                    high=102,
                    low=101,
                    close=101.8,
                    amount=300,
                    volume=3,
                ),
                # 坏价格：open 为 0，导入阶段保留
                record(minute=573, open_price=0, high=102, low=101, close=101.8),
                # 非交易时段
                record(minute=180),
            ]
        )
    )
    return path


def test_iter_bars_filters_garbage_and_merges_auction(tmp_path: Path) -> None:
    path = write_file(tmp_path)

    rows = list(tdx.iter_bars(path, TZ))

    assert len(rows) == 3
    first, second, third = rows

    # 入库时间统一 UTC aware，且是**开始**时间（源数据 571 = 09:31 结束）
    assert first.ts.utcoffset() == timedelta(0)
    assert first.ts.astimezone(TZ) == datetime(2026, 11, 17, 9, 30, tzinfo=TZ)
    assert first.volume == 15  # 竞价量 10 + 首根 5
    assert first.amount == 1505
    assert first.open == 100  # 开盘价取竞价价

    assert second.ts.astimezone(TZ) == datetime(2026, 11, 17, 9, 31, tzinfo=TZ)
    assert second.volume == 3

    # 坏 OHLC 不丢弃，留给导入后检查
    assert third.ts.astimezone(TZ) == datetime(2026, 11, 17, 9, 32, tzinfo=TZ)
    assert third.open == 0


def test_iter_bars_respects_time_range(tmp_path: Path) -> None:
    path = write_file(tmp_path)

    rows = list(
        tdx.iter_bars(
            path,
            TZ,
            start=datetime(2026, 11, 17, 9, 31, tzinfo=TZ),
        )
    )

    assert [row.ts.astimezone(TZ).minute for row in rows] == [31, 32]
    # 竞价那根已被区间排除，不应并进下一根
    assert rows[0].volume == 3


def test_volume_is_unsigned(tmp_path: Path) -> None:
    """成交量字段是无符号 uint32：> 21.47 亿股必须读成正数，不能变成负值。"""
    path = tmp_path / "sh600000.lc1"
    path.write_bytes(record(minute=571, volume=3_000_000_000))

    rows = list(tdx.iter_bars(path, TZ))

    assert len(rows) == 1
    assert rows[0].volume == 3_000_000_000


def test_prices_are_exact_decimals(tmp_path: Path) -> None:
    """float32 的 10.23 落到 Decimal 后必须还是 10.23，不能带出二进制尾巴。"""
    path = tmp_path / "sh600000.lc1"
    path.write_bytes(record(minute=571, open_price=10.23, high=10.5, low=10.0, close=10.23))

    bar = next(iter(tdx.iter_bars(path, TZ)))

    assert str(bar.open) == "10.23"
    assert str(bar.close) == "10.23"


def test_discover_files_reads_exchange_prefix(tmp_path: Path) -> None:
    target = tmp_path / "sh" / "minline"
    target.mkdir(parents=True)
    (target / "sh600000.lc1").write_bytes(record())

    found = list(tdx.discover_files(tmp_path, ["sh"]))

    assert len(found) == 1
    symbol, exchange, path = found[0]
    assert symbol == "600000"
    assert exchange is tdx.Exchange.SSE
    assert path.name == "sh600000.lc1"


def test_asset_type_flag_is_required() -> None:
    """不给 --asset-type 必须直接失败：不允许从目录名或代码号段推断。"""
    with pytest.raises(SystemExit):
        tdx.build_parser().parse_args(["--root", "x", "--all"])


@pytest.mark.parametrize(
    ("asset_type", "asset_class", "instrument_type", "tick"),
    [
        ("stock", "EQUITY", "COMMON_STOCK", "0.01"),
        ("etf", "FUND", "ETF", "0.001"),
        ("lof", "FUND", "LOF", "0.001"),
        ("index", "INDEX", "EQUITY_INDEX", "0.01"),
        ("cbond", "BOND", "CONVERTIBLE_BOND", "0.001"),
    ],
)
def test_asset_type_taxonomy(
    asset_type: str, asset_class: str, instrument_type: str, tick: str
) -> None:
    """品种映射到两级分类 + tick_size：股票 0.01，场内基金 0.001。"""
    assert tdx.ASSET_TYPES[asset_type] == (asset_class, instrument_type, tick)


@pytest.mark.parametrize(
    ("exchange", "mic"),
    [
        (tdx.Exchange.SSE, "XSHG"),
        (tdx.Exchange.SZSE, "XSHE"),
        (tdx.Exchange.BSE, "XBSE"),
    ],
)
def test_mic_mapping(exchange: object, mic: str) -> None:
    """场所登记用 MIC（ISO 10383），不用厂商自造的 SSE/SZSE 字符串。"""
    assert tdx.MIC_BY_EXCHANGE[exchange] == mic  # type: ignore[index]
