"""交易领域共享枚举（业务词汇）。

来源：vnpy 4.5.0 ``vnpy/trader/constant.py``（MIT License，© Xiaoyou Chen）。
经内容梳理后，这里不按源文件机械搬运，而是作为领域层的**共享词汇模块**：

- ``Direction`` / ``Offset`` / ``Status`` / ``OrderType`` 等同时被行情、委托、
  持仓、账户与网关使用，拆散到各子领域会产生循环依赖；
- 交易场所、品种、周期等元数据也由多个子领域共用；
- 若未来某组枚举只服务单一子域，再拆出去。

与原始实现的差异：

- 使用 ``StrEnum``：``value`` 是稳定的英文机器码，供 API、数据库与前端条件判断使用；
  原实现把 gettext 翻译后的中文直接作为枚举值。中文展示名保留在 ``label`` 属性中；
- 不再依赖 ``vnpy/trader/locale``，界面文案统一交给前端 i18n；
- ``Offset.NONE`` 由空字符串 ``""`` 改为 ``"NONE"``，避免 API / 数据库出现空枚举值；
- ``Exchange`` 的成员与取值改为 **ISO 10383 MIC**（见该类文档）；``Currency``（本就是
  ISO 4217）与 ``Interval`` 的成员与取值仍与原版一致。
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "Currency",
    "Direction",
    "Exchange",
    "Interval",
    "Offset",
    "OptionType",
    "OrderType",
    "Product",
    "Status",
]


class Direction(StrEnum):
    """报单 / 成交 / 持仓方向。"""

    LONG = "LONG"
    SHORT = "SHORT"
    NET = "NET"

    @property
    def label(self) -> str:
        """中文展示名（原 vnpy 的枚举值）。"""
        return _DIRECTION_LABELS[self]


_DIRECTION_LABELS: dict[Direction, str] = {
    Direction.LONG: "多",
    Direction.SHORT: "空",
    Direction.NET: "净",
}


class Offset(StrEnum):
    """开平方向。"""

    NONE = "NONE"
    OPEN = "OPEN"
    CLOSE = "CLOSE"
    CLOSETODAY = "CLOSETODAY"
    CLOSEYESTERDAY = "CLOSEYESTERDAY"

    @property
    def label(self) -> str:
        """中文展示名（原 vnpy 的枚举值）。"""
        return _OFFSET_LABELS[self]


_OFFSET_LABELS: dict[Offset, str] = {
    Offset.NONE: "无",
    Offset.OPEN: "开",
    Offset.CLOSE: "平",
    Offset.CLOSETODAY: "平今",
    Offset.CLOSEYESTERDAY: "平昨",
}


class Status(StrEnum):
    """委托状态。"""

    SUBMITTING = "SUBMITTING"
    NOTTRADED = "NOTTRADED"
    PARTTRADED = "PARTTRADED"
    ALLTRADED = "ALLTRADED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

    @property
    def label(self) -> str:
        """中文展示名（原 vnpy 的枚举值）。"""
        return _STATUS_LABELS[self]

    @property
    def is_active(self) -> bool:
        """委托是否仍活跃（原 ``ACTIVE_STATUSES`` 集合语义）。"""
        return self in _ACTIVE_STATUSES


_STATUS_LABELS: dict[Status, str] = {
    Status.SUBMITTING: "提交中",
    Status.NOTTRADED: "未成交",
    Status.PARTTRADED: "部分成交",
    Status.ALLTRADED: "全部成交",
    Status.CANCELLED: "已撤销",
    Status.REJECTED: "拒单",
}

#: 仍可能继续成交、可撤销的状态；原来的模块级 ``ACTIVE_STATUSES`` 集合。
_ACTIVE_STATUSES: frozenset[Status] = frozenset(
    {Status.SUBMITTING, Status.NOTTRADED, Status.PARTTRADED}
)


class Product(StrEnum):
    """合约品种。"""

    EQUITY = "EQUITY"
    FUTURES = "FUTURES"
    OPTION = "OPTION"
    INDEX = "INDEX"
    FOREX = "FOREX"
    SPOT = "SPOT"
    ETF = "ETF"
    BOND = "BOND"
    WARRANT = "WARRANT"
    SPREAD = "SPREAD"
    FUND = "FUND"
    CFD = "CFD"
    SWAP = "SWAP"

    @property
    def label(self) -> str:
        """中文展示名（原 vnpy 的枚举值）。"""
        return _PRODUCT_LABELS[self]


_PRODUCT_LABELS: dict[Product, str] = {
    Product.EQUITY: "股票",
    Product.FUTURES: "期货",
    Product.OPTION: "期权",
    Product.INDEX: "指数",
    Product.FOREX: "外汇",
    Product.SPOT: "现货",
    Product.ETF: "ETF",
    Product.BOND: "债券",
    Product.WARRANT: "权证",
    Product.SPREAD: "价差",
    Product.FUND: "基金",
    Product.CFD: "CFD",
    Product.SWAP: "互换",
}


class OrderType(StrEnum):
    """委托类型。"""

    LIMIT = "LIMIT"
    MARKET = "MARKET"
    STOP = "STOP"
    FAK = "FAK"
    FOK = "FOK"
    RFQ = "RFQ"
    ETF = "ETF"

    @property
    def label(self) -> str:
        """中文展示名（原 vnpy 的枚举值）。"""
        return _ORDER_TYPE_LABELS[self]


_ORDER_TYPE_LABELS: dict[OrderType, str] = {
    OrderType.LIMIT: "限价",
    OrderType.MARKET: "市价",
    OrderType.STOP: "STOP",
    OrderType.FAK: "FAK",
    OrderType.FOK: "FOK",
    OrderType.RFQ: "询价",
    OrderType.ETF: "ETF",
}


class OptionType(StrEnum):
    """期权类型。"""

    CALL = "CALL"
    PUT = "PUT"

    @property
    def label(self) -> str:
        """中文展示名（原 vnpy 的枚举值）。"""
        return _OPTION_TYPE_LABELS[self]


_OPTION_TYPE_LABELS: dict[OptionType, str] = {
    OptionType.CALL: "看涨期权",
    OptionType.PUT: "看跌期权",
}


class Exchange(StrEnum):
    """交易场所，取值是 **ISO 10383 的 MIC**（Market Identifier Code）。

    成员名与 ``value`` 完全相同（都是 4 位 MIC），这样 ``instrument_key`` 里的场所段
    天然是标准码，跨数据源、跨券商、跨语言都能直接对齐，不需要维护厂商缩写表。

    与 vnpy 的差异：原实现的成员与取值是厂商缩写（``SSE`` / ``SZSE`` / ``SHFE`` …），
    其中若干与 ISO 清单冲突（北交所 ``BSE`` 撞布加勒斯特现货市场 ``XBSE``、
    上金所 ``SGE`` 撞上期所的 ``XSGE``），因此整体改为 MIC。ISO 清单里查无对应码、
    本质又不是场所的成员（``SMART`` / ``ISLAND`` / ``EDGEA`` / ``IBKRATS`` /
    ``IDEALPRO`` 这类券商路由目的地，``GLOBEX`` 这类电子平台，以及 ``CFE`` /
    ``DME`` / ``TOCOM`` / ``ICE`` / ``EUNX``）已删除：接入真实网关时按该网关实际
    对接的市场补回对应的 MIC；多市场运营者（如泛欧）用它每个市场的 MIC。

    特例：

    - ``XOFF``：场外交易（上市工具），替代原 ``OTC``；
    - ``XXXX``：无市场（本地生成数据 / 尚未确定场所），替代原 ``LOCAL`` / ``GLOBAL``。

    期货交易所的码与直觉不同，以 ISO 官方清单为准：上期所 ``XSGE``（不是 ``XSHF``）、
    上金所 ``SGEX``、广期所 ``GFEX``、中金所 ``CCFX``；北交所 ``BJSE``（``XBSE``
    是布加勒斯特的现货市场）。
    """

    # 中国内地：证券交易所
    XSHG = "XSHG"  # 上海证券交易所（原 SSE）
    XSHE = "XSHE"  # 深圳证券交易所（原 SZSE）
    BJSE = "BJSE"  # 北京证券交易所（原 BSE；XBSE 属于布加勒斯特）
    XSSC = "XSSC"  # 上交所 沪港通（原 SHHK）
    XSEC = "XSEC"  # 深交所 深港通（原 SZHK）

    # 中国内地：期货 / 衍生品
    CCFX = "CCFX"  # 中国金融期货交易所（原 CFFEX）
    XSGE = "XSGE"  # 上海期货交易所（原 SHFE；不是 XSHF）
    XZCE = "XZCE"  # 郑州商品交易所（原 CZCE）
    XDCE = "XDCE"  # 大连商品交易所（原 DCE）
    XINE = "XINE"  # 上海国际能源交易中心（原 INE，SHFE 的分段）
    GFEX = "GFEX"  # 广州期货交易所（原 GFEX，本身不带 X 前缀）
    SGEX = "SGEX"  # 上海黄金交易所（原 SGE；XSGE 是上期所）
    CSSX = "CSSX"  # 无锡不锈钢电子交易中心（原 WXE）

    # 中国内地：场外 / 债券
    XCFE = "XCFE"  # 中国外汇交易中心，含 X-Bond（原 CFETS / XBOND）

    # 北美：股票
    XNYS = "XNYS"  # 纽约证券交易所（原 NYSE）
    XNAS = "XNAS"  # 纳斯达克（原 NASDAQ）
    ARCX = "ARCX"  # 纽交所 Arca（原 ARCA）
    XASE = "XASE"  # 纽交所美国板（原 AMEX）
    BATS = "BATS"  # Cboe BZX 股票（原 BATS）
    IEXG = "IEXG"  # 投资者交易所（原 IEX）

    # 北美：期货 / 期权
    XCME = "XCME"  # 芝加哥商业交易所（原 CME / GLOBEX）
    XCBT = "XCBT"  # 芝加哥期货交易所（原 CBOT）
    XNYM = "XNYM"  # 纽约商业交易所（原 NYMEX）
    XCEC = "XCEC"  # 商品交易中心 / COMEX（原 COMEX）
    XCBO = "XCBO"  # Cboe 期权（原 CBOE / CFE）
    XTSE = "XTSE"  # 多伦多证券交易所（原 TSE）

    # 欧洲
    XEUR = "XEUR"  # 欧洲期货交易所 Eurex（原 EUREX，原值 EUX 不是 MIC）
    XLME = "XLME"  # 伦敦金属交易所（原 LME）
    IFEU = "IFEU"  # ICE 期货欧洲（原 ICE）
    IFUS = "IFUS"  # ICE 期货美国（ICE 无单一 MIC，拆成欧洲 / 美国两个）

    # 亚太
    XHKG = "XHKG"  # 香港交易所（原 SEHK）
    XHKF = "XHKF"  # 香港期货交易所（原 HKFE）
    XSES = "XSES"  # 新加坡交易所（原 SGX）
    XKLS = "XKLS"  # 马来西亚交易所衍生品（原 BMD）
    APEX = "APEX"  # 亚太交易所（原 APEX）
    XKRX = "XKRX"  # 韩国交易所（原 KRX）

    # 特殊用途
    XOFF = "XOFF"  # 场外交易（上市工具）（原 OTC）
    XXXX = "XXXX"  # 无市场：本地生成 / 尚未确定场所（原 LOCAL / GLOBAL）



class Currency(StrEnum):
    """币种。"""

    USD = "USD"
    HKD = "HKD"
    CNY = "CNY"
    CAD = "CAD"


class Interval(StrEnum):
    """K 线周期。"""

    MINUTE = "1m"
    HOUR = "1h"
    DAILY = "d"
    WEEKLY = "w"
    TICK = "tick"
