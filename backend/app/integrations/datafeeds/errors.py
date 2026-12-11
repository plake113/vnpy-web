"""数据源适配器的错误类型。

与 ``app.integrations.gateway`` 不同，数据源面向**外部服务与外部 SDK**，
失败原因需要区分：配置错（凭证缺失）、不可用（SDK 未安装）、查询失败（超时 / 限频）。
三类都继承 :class:`AppException`，由全局处理器统一转成错误信封。

来源参考：vnpy 4.5.0 各 ``vnpy_*`` 数据源包（MIT License，© Xiaoyou Chen）。
原实现用 ``output=print`` 打印中文提示并返回空列表；Web 端改为抛异常，
由调用方（ingest 服务 / CLI / API）决定如何展示与重试。
"""

from __future__ import annotations

from app.core.exceptions import AppException

__all__ = [
    "DataFeedConfigError",
    "DataFeedError",
    "DataFeedQueryError",
    "DataFeedUnavailableError",
]


class DataFeedError(AppException):
    """数据源错误的基类（上游依赖故障）。"""

    status_code = 502
    code = "DATAFEED_ERROR"


class DataFeedConfigError(DataFeedError):
    """配置不完整或非法：缺 token、缺文件、列名不对等。"""

    status_code = 400
    code = "DATAFEED_CONFIG"


class DataFeedUnavailableError(DataFeedError):
    """数据源依赖不可用：SDK 未安装、客户端未启动。"""

    status_code = 503
    code = "DATAFEED_UNAVAILABLE"


class DataFeedQueryError(DataFeedError):
    """查询失败：网络错误、限频、返回格式异常。"""

    status_code = 502
    code = "DATAFEED_QUERY"
