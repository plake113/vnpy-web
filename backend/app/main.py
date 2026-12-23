"""应用入口。

本地启动::

    uvicorn app.main:app --reload

生产启动（Gunicorn + UvicornWorker 亦可）::

    uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import get_settings
from app.core.database import SessionLocal, describe_database, dispose_engine
from app.core.events import EventBus
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.middleware.request_context import RequestContextMiddleware
from app.services.backtest.task_execution import BacktestTaskBackgroundExecutor
from app.services.backtest.task_service import (
    reconcile_owned_unpublished_tasks,
    recover_abandoned_task,
)
from app.services.trading.persistence import PersistenceService
from app.services.trading.push import EventPushService
from app.services.trading.runtime import TradingRuntime

APP_DESCRIPTION = """
vnpy 重构项目后端骨架。

- 分层：api -> services -> crud -> models
- 统一错误结构与分页结构
- 请求级 request_id 与结构化日志
- 数据库结构由 schema.sql 定义（python -m app.cli.db 建库）
"""

TAGS_METADATA = [
    {"name": "health", "description": "存活 / 就绪探针"},
    {"name": "items", "description": "示例资源（占位模块，可替换为真实业务）"},
    {
        "name": "market",
        "description": "行情：K 线区间查询与行情库概览（Parquet + DuckDB，价格区间左闭右开）",
    },
    {
        "name": "backtest-strategies",
        "description": (
            "离线策略目录：分页列出已登记日线策略、用途、周期、静态窗口下限、"
            "参数声明与关联约束（不访问数据库、行情库或结果根，无写入）"
        ),
    },
    {
        "name": "backtest-tasks",
        "description": (
            "回测任务工作流：离线配置预检（返回规范化请求与实际最小观察窗口）、"
            "任务提交的配置预检 / Idempotency-Key 校验 / 写入开关与结果根门禁、"
            "唯一执行名额下的任务状态记录受理、后台线程执行、原执行者退出后的"
            "启动 / 再次接单前恢复核对、结果发布核对、启动前 / 运行中取消与迟到回调"
            "拦截、只读任务详情查询（请求受理不访问数据库或行情库；后台独立管理"
            "会话与行情读取资源；拒绝时不写入）"
        ),
    },
    {
        "name": "backtests",
        "description": (
            "回测结果只读查询：分页列表、按运行标识发现单次详情、逐日净值 / 双曲线回撤、"
            "逐日持仓、执行事件账本、平仓交易明细与双结果包离线对比"
            "（不写数据库、不重算指标、无写入入口）"
        ),
    },
    {"name": "trading", "description": "交易数据：委托、成交、持仓、账户、合约、报价"},
    {"name": "ws", "description": "实时推送：控制事件（委托 / 成交 / 持仓 / 账户 / 合约 / 报价）"},
]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：创建交易组合根，关闭时先落库再释放连接池。"""
    logger = logging.getLogger("app.main")
    settings = get_settings()

    event_bus = EventBus()
    runtime = TradingRuntime(event_bus, timezone=settings.datafeed_timezone)
    persistence = PersistenceService(
        event_bus,
        SessionLocal,
        failure_path=settings.persistence_failure_file,
    )
    push = EventPushService(event_bus)

    app.state.event_bus = event_bus
    app.state.runtime = runtime
    app.state.persistence = persistence
    app.state.push = push

    # 应用启动时核对原执行者是否仍在运行：取得唯一执行名额说明原执行者已退出，
    # 收尾遗留的 accepted / running / cancel_requested 任务；其他进程仍持锁时不接管。
    if (
        settings.backtest_tasks_enabled
        and settings.backtest_result_root is not None
    ):
        try:
            recovered = await asyncio.to_thread(
                recover_abandoned_task,
                settings.backtest_result_root,
            )
        except Exception as exc:  # noqa: BLE001 - 恢复失败不阻断服务启动
            logger.warning(
                "回测任务启动恢复失败：%s",
                type(exc).__name__,
            )
        else:
            if recovered is not None:
                logger.info(
                    "启动恢复收尾未发布回测任务 task_id=%s status=%s",
                    recovered.task_id,
                    recovered.status.value,
                )

    background_executor: BacktestTaskBackgroundExecutor | None = None
    if settings.backtest_tasks_enabled and not hasattr(
        app.state, "backtest_task_executor"
    ):
        background_executor = BacktestTaskBackgroundExecutor(settings)
        background_executor.start()
        app.state.backtest_task_executor = background_executor

    logger.info(
        "application started name=%s version=%s env=%s database=%s",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        describe_database(),
    )
    # 行情库在仓库外（`MARKET_ROOT`）：目录不存在时 API 不会报错，只会返回空数据，
    # 是部署里最难查的一类故障（容器忘挂卷就是这么表现的），所以启动时显式告警。
    if not settings.market_root.is_dir():
        logger.warning(
            "行情库目录不存在：%s —— /api/v1/market/* 将返回空数据；"
            "容器里请把宿主机的行情库挂到 MARKET_ROOT",
            settings.market_root,
        )
    else:
        logger.info("行情库：%s", settings.market_root)
    if settings.backtest_result_root is not None:
        if not settings.backtest_result_root.is_dir():
            logger.warning(
                "回测结果根目录不存在：%s —— /api/v1/backtests/* 将返回 503；"
                "请检查 BACKTEST_RESULT_ROOT 与只读挂卷",
                settings.backtest_result_root,
            )
        else:
            logger.info("回测结果根目录：%s", settings.backtest_result_root)

    async def stop_background_executor() -> None:
        # 先撤下执行器入口以立即停止接单，再等待未发布任务按取消规则收尾、
        # 已进入发布的任务完成；测试注入的执行器同样在停服时失效。
        current_executor = getattr(app.state, "backtest_task_executor", None)
        if current_executor is not None:
            delattr(app.state, "backtest_task_executor")
        if background_executor is not None:
            await asyncio.to_thread(background_executor.stop)
        if settings.backtest_result_root is not None:
            await asyncio.to_thread(
                reconcile_owned_unpublished_tasks,
                settings.backtest_result_root,
            )

    try:
        yield
    finally:
        cleanup_steps = (
            ("backtest_task_executor", stop_background_executor),
            ("persistence", persistence.stop),
            ("push", push.stop),
            ("runtime", runtime.close),
            ("engine", dispose_engine),
        )
        first_error: BaseException | None = None
        for name, step in cleanup_steps:
            try:
                await step()
            except BaseException as exc:  # noqa: BLE001 - 所有清理都必须执行
                if first_error is None:
                    first_error = exc
                logger.exception("关闭步骤失败：%s", name)
        logger.info("application stopped")
        if first_error is not None:
            raise first_error


def create_app() -> FastAPI:
    """应用工厂：便于测试中构造独立实例。"""
    settings = get_settings()
    configure_logging(settings)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=APP_DESCRIPTION,
        openapi_url=f"{settings.api_v1_prefix}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_tags=TAGS_METADATA,
        lifespan=lifespan,
    )

    # 注意：后添加的中间件在最外层。CORS 放在外层，保证预检与错误响应也带跨域头。
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=settings.cors_allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Process-Time"],
    )

    register_exception_handlers(app)
    app.include_router(api_router)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "name": settings.app_name,
            "version": settings.app_version,
            "docs": "/docs",
            "api": settings.api_v1_prefix,
        }

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    _settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=_settings.app_host,
        port=_settings.app_port,
        reload=_settings.debug,
    )
