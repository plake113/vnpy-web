"""应用配置。

配置来源优先级：环境变量 > ``backend/.env`` > 代码默认值。
环境变量名与字段名大小写不敏感（如 ``DATABASE_URL`` -> ``database_url``）。

生产环境请通过环境变量注入配置，不要把真实凭据写入 ``.env`` 并提交。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ 目录，用于定位 .env 与默认的 sqlite 数据目录
BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """全局配置对象，通过 :func:`get_settings` 获取单例。"""

    model_config = SettingsConfigDict(
        env_file=(BASE_DIR / ".env",),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ 基础
    app_name: str = "vnpy-rebuild-api"
    app_version: str = "0.1.0"
    app_env: Literal["local", "dev", "test", "prod"] = "local"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    app_host: str = "0.0.0.0"
    app_port: int = 8000

    # ------------------------------------------------------------------ 数据库
    # 默认 PostgreSQL（与 docker-compose 的默认值一致）；本地无 PG 时可在 .env 里
    # 覆盖为 SQLite 轻量模式：sqlite+aiosqlite:///./data/app.db
    # 支持简写：postgresql:// 与 postgres:// 会被自动补全 asyncpg 驱动。
    database_url: str = (
        "postgresql+asyncpg://vnpy:vnpy_dev_password@localhost:5432/vnpy-web"
    )
    database_echo: bool = False
    database_pool_size: int = 5
    database_max_overflow: int = 10

    # ------------------------------------------------------------------ 日志
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_json: bool = False

    # ------------------------------------------------------------------ 数据目录
    #: 行情数据根目录（Parquet 数据集在仓库外，容器里挂卷到同一路径）。
    #: 布局见 README：1m 有 ts_major / symbol_year 双布局，日线单文件；ts 为 UTC 收盘时刻（v2）。
    market_root: Path = Path("D:/data/market")

    #: 回测结果根目录（只读查询已发布的结果包；不配置时相关 API 返回 503）。
    #: 运行 ``python -m app.cli.backtest run --output-root`` 时结果发布到该根目录的
    #: 直接子目录；列表 / 详情 API 只按 manifest 运行标识发现，不按客户端路径查找，
    #: 且不写回结果包。
    backtest_result_root: Path | None = None

    #: 回测任务工作流写入开关；默认关闭，仅开启后允许 POST /backtest-tasks 在
    #: BACKTEST_RESULT_ROOT 下写任务状态与新结果；原只读结果查询始终可用。
    backtest_tasks_enabled: bool = False

    #: 交易事件持久化失败记录文件（与主库独立的本地 JSON，主库不可用时仍可写）。
    #: 相对路径按进程当前工作目录解析；查看 / 重放步骤见 README。
    persistence_failure_file: Path = Path("data/trading_persistence_failures.json")

    # ------------------------------------------------------------------ 历史数据源
    # 数据源凭证只从环境变量 / .env 注入，不落库、不进日志。
    datafeed_timezone: str = "Asia/Shanghai"

    tushare_token: str = ""
    tushare_calls_per_minute: int = 180

    #: ``client`` 表示使用本机迅投客户端；其他值配合 ``xt_password`` 走 token 模式
    xt_username: str = ""
    xt_password: str = ""
    xt_listen_port: int = 58610
    #: token 模式的 VIP 地址池，逗号分隔；留空使用 SDK 默认
    xt_vip_addresses: str = ""

    # ------------------------------------------------------------------ 跨域
    # 逗号分隔的 Origin 列表
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    cors_allow_credentials: bool = True

    # ------------------------------------------------------------------ 校验
    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> str:
        return str(value).upper()

    @field_validator("backtest_result_root", mode="before")
    @classmethod
    def _normalize_backtest_result_root(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url", mode="after")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        if value.startswith("postgres://"):
            return "postgresql+asyncpg://" + value[len("postgres://") :]
        if value.startswith("postgresql://"):
            return "postgresql+asyncpg://" + value[len("postgresql://") :]
        if value.startswith("sqlite://"):
            return "sqlite+aiosqlite://" + value[len("sqlite://") :]
        return value

    # ------------------------------------------------------------------ 派生属性
    @property
    def cors_origin_list(self) -> list[str]:
        """把逗号分隔的 CORS 配置解析为列表。"""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def xt_vip_address_list(self) -> list[str]:
        """把逗号分隔的迅投研 VIP 地址解析为列表（空表示用 SDK 默认）。"""
        return [
            address.strip()
            for address in self.xt_vip_addresses.split(",")
            if address.strip()
        ]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_production(self) -> bool:
        return self.app_env == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回配置单例；测试中如需隔离可调用 ``get_settings.cache_clear()``。"""
    return Settings()
