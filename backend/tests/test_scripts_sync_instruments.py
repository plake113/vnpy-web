"""交易所元数据同步脚本的解析测试。

只测纯函数（HTML 去壳、日期解析），不测网络——接口属于交易所前端的「事实标准」，
联网测试会把 CI 变成对第三方站点的可用性检查。
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND_DIR / "scripts" / "sync_instruments.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_instruments_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_instruments_script"] = module
    spec.loader.exec_module(module)
    return module


sync = load_script()


def test_clean_name_strips_anchor_markup() -> None:
    """深交所的简称是 ``<a ...><u>平安银行</u></a>``，要取出纯文本。"""
    raw = "<a href='http://www.szse.cn/x?code=000001' target='_blank'><u>平安银行</u></a>"
    assert sync._clean_name(raw) == "平安银行"


def test_clean_name_collapses_whitespace() -> None:
    """深交所有「万  科Ａ」这种双空格的简称。"""
    assert sync._clean_name("万  科Ａ") == "万 科Ａ"


def test_parse_date_handles_both_formats() -> None:
    assert sync._parse_date("19991110") == date(1999, 11, 10)
    assert sync._parse_date("1991-04-03") == date(1991, 4, 3)


def test_parse_date_handles_missing() -> None:
    """交易所用 ``-`` 表示无此字段，不能解析成 1900 年之类。"""
    assert sync._parse_date("-") is None
    assert sync._parse_date("") is None
    assert sync._parse_date(None) is None
    assert sync._parse_date("not-a-date") is None


def test_sse_fund_pair_regex() -> None:
    """上交所基金走 suggest 静态文件，格式是 ``val:"501001",val2:"财通精选混合LOF"``。"""
    text = '_t.push({val:"501001",val2:"财通精选混合LOF",val3:"ctjxhhLOF"});'
    assert sync._SSE_FUND_PAIR.findall(text) == [("501001", "财通精选混合LOF")]
