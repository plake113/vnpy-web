"""回测与研究实验的命令行参数契约。解析阶段不读取配置或数据。"""

from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.services.backtest import STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE


def _parse_decimal(text: str) -> Decimal:
    stripped = text.strip()
    if not stripped:
        raise argparse.ArgumentTypeError("不能为空")
    try:
        value = Decimal(stripped)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"不是合法十进制数：{text!r}") from exc
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"必须是有限数值：{text!r}")
    return value


def _parse_positive_int(text: str) -> int:
    stripped = text.strip()
    try:
        value = int(stripped)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是整数：{text!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"必须是正整数：{text!r}")
    return value


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"不是 YYYY-MM-DD 日期：{text!r}"
        ) from exc


def _parse_path(text: str) -> Path:
    stripped = text.strip()
    if not stripped:
        raise argparse.ArgumentTypeError("路径不能为空")
    return Path(stripped)


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（独立函数便于测试参数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.backtest",
        description="回测命令行：真实日线运行、结果查看、策略列表、对比与实验执行",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser(
        "run",
        help="使用本地已登记策略运行一条真实日线回测并原子发布结果包",
    )
    _configure_run(run)

    show = subparsers.add_parser(
        "show",
        help="只读查看一个已发布结果目录的摘要与明细入口",
    )
    show.add_argument(
        "result_directory",
        type=_parse_path,
        help="由 run 子命令发布的结果目录",
    )

    subparsers.add_parser(
        "strategies",
        help="离线列出本地显式登记的策略、版本与参数要求",
    )

    compare = subparsers.add_parser(
        "compare",
        help="离线对比两个已发布结果目录（基准 A、候选 B）的输入差异、可比性与指标差值",
    )
    compare.add_argument(
        "base_directory",
        type=_parse_path,
        help="基准运行 A 的结果目录",
    )
    compare.add_argument(
        "candidate_directory",
        type=_parse_path,
        help="候选运行 B 的结果目录",
    )

    experiment = subparsers.add_parser(
        "experiment",
        help=(
            "策略研究实验（执行前参数组合与区间预览、样本内批量执行、"
            "指标排序、候选选择冻结、独立样本外回测、分段报告、失败重试历史"
            "与验证区间复用 / 调参追溯）"
        ),
    )
    experiment_subparsers = experiment.add_subparsers(
        dest="experiment_command", required=True
    )
    preview = experiment_subparsers.add_parser(
        "preview",
        help=(
            "显式选择策略版本、有限参数候选、固定运行条件与两个区间，"
            "只核对配置和参考交易日历并发布不可变预览记录"
        ),
    )
    _configure_experiment_preview(preview)

    run = experiment_subparsers.add_parser(
        "run",
        help=(
            "按已发布实验预览记录的稳定顺序执行样本内有效参数组合，"
            "为每组原子发布结果包并独立发布运行状态记录"
        ),
    )
    _configure_experiment_run(run)

    rank = experiment_subparsers.add_parser(
        "rank",
        help=(
            "只读核对已发布样本内运行记录所引用结果包的快照与运行条件，"
            "按目标指标与指定方向稳定排序并保留排除原因"
        ),
    )
    _configure_experiment_rank(rank)

    freeze = experiment_subparsers.add_parser(
        "freeze",
        help=(
            "依据已发布样本内运行记录与结果包显式选择一组合格候选并保存选择依据，"
            "原子发布不可变冻结记录（不读取样本外价格）"
        ),
    )
    _configure_experiment_freeze(freeze)

    show_freeze = experiment_subparsers.add_parser(
        "show-freeze",
        help="只读按冻结标识查回已发布候选选择与冻结记录并打印所选内容",
    )
    _configure_experiment_show_freeze(show_freeze)

    run_out_of_sample = experiment_subparsers.add_parser(
        "run-out-of-sample",
        help=(
            "仅从有效冻结记录启动独立样本外回测：独立账户与观察窗口、"
            "复用归属校验与结果包原子发布，并追加不可变样本外运行记录"
        ),
    )
    _configure_experiment_run_out_of_sample(run_out_of_sample)

    report = experiment_subparsers.add_parser(
        "report",
        help=(
            "只读关联样本内选择、冻结依据与全部样本外验证尝试，"
            "独立分段展示区间、状态、指标与单位（不访问行情库或数据库）"
        ),
    )
    _configure_experiment_report(report)

    retry = experiment_subparsers.add_parser(
        "retry",
        help=(
            "按实验阶段与原尝试定位最新失败尝试并追加独立不可变重试记录；"
            "保留原参数、条件、区间与失败原因，不覆盖原记录或已完成结果"
        ),
    )
    _configure_experiment_retry(retry)

    retry_history = experiment_subparsers.add_parser(
        "retry-history",
        help=(
            "只读按阶段与原尝试展示原尝试与完整重试链的关联、状态、"
            "运行标识、指标或失败原因（不访问行情库、数据库或执行策略）"
        ),
    )
    _configure_experiment_retry_history(retry_history)

    interval_history = experiment_subparsers.add_parser(
        "interval-history",
        help=(
            "只读按冻结标识或显式样本外区间查询验证区间复用与调参追溯，"
            "列出相关实验、冻结、样本外尝试与失败重试（不访问行情库或数据库）"
        ),
    )
    _configure_experiment_interval_history(interval_history)

    return parser


def _configure_run(run: argparse.ArgumentParser) -> None:
    run.add_argument(
        "--strategy-id",
        default=None,
        help=(
            "已登记策略标识；必须与 --strategy-version 同时提供，"
            "完全省略时运行默认 smoke-long 版本 1"
        ),
    )
    run.add_argument(
        "--strategy-version",
        default=None,
        help="已登记策略版本；必须与 --strategy-id 同时提供",
    )
    run.add_argument(
        "--strategy-param",
        action="append",
        default=None,
        metavar="NAME=VALUE",
        help="策略专属参数（可重复）；须先显式选择策略版本",
    )
    run.add_argument(
        "--instrument-key",
        required=True,
        help="跨交易所合约键（symbol.MIC，按 ISO 10383 MIC）",
    )
    run.add_argument(
        "--start-date",
        required=True,
        type=_parse_date,
        help="起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    run.add_argument(
        "--end-date",
        required=True,
        type=_parse_date,
        help="结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    run.add_argument(
        "--initial-capital",
        required=True,
        type=_parse_decimal,
        help="正数初始资金",
    )
    run.add_argument(
        "--lookback-bars",
        required=True,
        type=_parse_positive_int,
        help="正整数回看窗口长度",
    )
    run.add_argument(
        "--risk-free-rate-annual",
        required=True,
        type=_parse_decimal,
        help="显式年化无风险利率（小数形式；0 必须显式给出）",
    )
    run.add_argument(
        "--min-trade-unit",
        required=True,
        type=_parse_positive_int,
        help="显式最小交易单位",
    )
    run.add_argument(
        "--slippage",
        required=True,
        type=_parse_decimal,
        help="显式每单位滑点",
    )
    run.add_argument(
        "--fee-per-unit",
        required=True,
        type=_parse_decimal,
        help="显式每单位费用",
    )
    run.add_argument(
        "--price-tick",
        default=None,
        type=_parse_decimal,
        help="价格最小变动；缺省时从 instruments 元数据读取",
    )
    run.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="结果根目录（每次运行在其中原子发布唯一新目录）",
    )
    run.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )


def _configure_experiment_preview(preview: argparse.ArgumentParser) -> None:
    preview.add_argument(
        "--strategy-id",
        required=True,
        help="已登记策略标识（必须显式提供，不预选策略版本）",
    )
    preview.add_argument(
        "--strategy-version",
        required=True,
        help="已登记策略版本（必须显式提供，不回退到其他版本）",
    )
    preview.add_argument(
        "--strategy-param-candidates",
        action="append",
        default=None,
        metavar="NAME=V1,V2,...",
        help=(
            "参数候选值（可重复声明不同参数；每个已声明参数均需给出，"
            "无参数策略无需提供）"
        ),
    )
    preview.add_argument(
        "--instrument-key",
        required=True,
        help="跨交易所合约键（symbol.MIC，按 ISO 10383 MIC）",
    )
    preview.add_argument(
        "--initial-capital",
        required=True,
        type=_parse_decimal,
        help="正数初始资金",
    )
    preview.add_argument(
        "--lookback-bars",
        required=True,
        type=_parse_positive_int,
        help="正整数固定回看窗口长度（逐组合校验策略最小观察窗口）",
    )
    preview.add_argument(
        "--risk-free-rate-annual",
        required=True,
        type=_parse_decimal,
        help="显式年化无风险利率（小数形式；0 必须显式给出）",
    )
    preview.add_argument(
        "--min-trade-unit",
        required=True,
        type=_parse_positive_int,
        help="显式最小交易单位",
    )
    preview.add_argument(
        "--slippage",
        required=True,
        type=_parse_decimal,
        help="显式每单位滑点",
    )
    preview.add_argument(
        "--fee-per-unit",
        required=True,
        type=_parse_decimal,
        help="显式每单位费用",
    )
    preview.add_argument(
        "--price-tick",
        default=None,
        type=_parse_decimal,
        help="价格最小变动；缺省时从 instruments 元数据读取",
    )
    preview.add_argument(
        "--in-sample-start",
        required=True,
        type=_parse_date,
        help="样本内起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--in-sample-end",
        required=True,
        type=_parse_date,
        help="样本内结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--out-of-sample-start",
        required=True,
        type=_parse_date,
        help="样本外起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--out-of-sample-end",
        required=True,
        type=_parse_date,
        help="样本外结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--target-metric",
        required=True,
        help="可比较数值指标标识（不预选目标指标）",
    )
    preview.add_argument(
        "--sort-direction",
        required=True,
        help="排序方向：asc 或 desc（不预选排序方向）",
    )
    preview.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（与结果根目录分开；每次预览原子发布唯一新实验目录）",
    )
    preview.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )


def _configure_experiment_run(run: argparse.ArgumentParser) -> None:
    run.add_argument(
        "--experiment-id",
        required=True,
        help="已发布实验预览记录的 32 位小写十六进制实验标识",
    )
    run.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（按实验标识发现预览记录，并原子发布唯一新运行记录目录）",
    )
    run.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（每组结果包独立原子发布，不覆盖已有结果）",
    )
    run.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )


def _configure_experiment_rank(rank: argparse.ArgumentParser) -> None:
    rank.add_argument(
        "--experiment-run-id",
        required=True,
        help="已发布实验运行记录的 32 位小写十六进制运行记录标识",
    )
    rank.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（按运行记录标识只读发现已发布运行记录）",
    )
    rank.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（只读发现运行记录引用的已发布结果包）",
    )


def _configure_experiment_freeze(freeze: argparse.ArgumentParser) -> None:
    freeze.add_argument(
        "--experiment-run-id",
        required=True,
        help="已发布实验运行记录的 32 位小写十六进制运行记录标识",
    )
    freeze.add_argument(
        "--combination-ordinal",
        "--ordinal",
        dest="combination_ordinal",
        required=True,
        type=_parse_positive_int,
        help="显式选择的候选组合序号（必须属于当前运行记录的合格候选）",
    )
    freeze.add_argument(
        "--selection-rationale",
        "--rationale",
        dest="selection_rationale",
        required=True,
        help="非空选择依据（仅作研究提示，不自动判定优劣）",
    )
    freeze.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（读取预览与运行记录，并原子发布唯一新冻结记录目录）",
    )
    freeze.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（只读核对所选候选的结果包与行情快照）",
    )


def _configure_experiment_show_freeze(show_freeze: argparse.ArgumentParser) -> None:
    show_freeze.add_argument(
        "--freeze-id",
        required=True,
        help="已发布冻结记录的 32 位小写十六进制冻结标识",
    )
    show_freeze.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（按冻结标识只读发现已发布冻结记录）",
    )


def _configure_experiment_run_out_of_sample(run_out_of_sample: argparse.ArgumentParser) -> None:
    run_out_of_sample.add_argument(
        "--freeze-id",
        required=True,
        help="已发布冻结记录的 32 位小写十六进制冻结标识",
    )
    run_out_of_sample.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（读取冻结与来源记录，并原子发布唯一新样本外运行记录目录）",
    )
    run_out_of_sample.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（样本外结果包独立原子发布，不覆盖已有结果）",
    )
    run_out_of_sample.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )


def _configure_experiment_report(report: argparse.ArgumentParser) -> None:
    report.add_argument(
        "--freeze-id",
        required=True,
        help="已发布冻结记录的 32 位小写十六进制冻结标识",
    )
    report.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（只读发现冻结、样本内运行与样本外尝试记录）",
    )
    report.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（只读发现并校验已发布结果包）",
    )


def _configure_experiment_retry(retry: argparse.ArgumentParser) -> None:
    retry.add_argument(
        "--stage",
        required=True,
        choices=(STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE),
        help="失败项所属阶段：in_sample 或 out_of_sample",
    )
    retry.add_argument(
        "--attempt-id",
        required=True,
        help=(
            "原尝试标识：样本内为 experiment_run_id，样本外为 "
            "out_of_sample_run_id，也可为最新失败重试记录标识"
        ),
    )
    retry.add_argument(
        "--combination-ordinal",
        default=None,
        type=_parse_positive_int,
        help="样本内目标组合序号（样本内必填；样本外不接受）",
    )
    retry.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（只读定位原记录与追加唯一新重试记录目录）",
    )
    retry.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（核对快照并独立发布成功重试结果包）",
    )
    retry.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )


def _configure_experiment_retry_history(retry_history: argparse.ArgumentParser) -> None:
    retry_history.add_argument(
        "--stage",
        required=True,
        choices=(STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE),
        help="原尝试所属阶段：in_sample 或 out_of_sample",
    )
    retry_history.add_argument(
        "--attempt-id",
        required=True,
        help=(
            "原尝试标识：样本内为 experiment_run_id，样本外为 "
            "out_of_sample_run_id，也可为重试记录标识"
        ),
    )
    retry_history.add_argument(
        "--combination-ordinal",
        default=None,
        type=_parse_positive_int,
        help="样本内目标组合序号（样本内必填；样本外不接受）",
    )
    retry_history.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（只读发现原尝试与全部重试记录）",
    )


def _configure_experiment_interval_history(interval_history: argparse.ArgumentParser) -> None:
    interval_history.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help=(
            "实验根目录（只读扫描全部已发布冻结、样本外运行与失败重试记录）"
        ),
    )
    interval_history.add_argument(
        "--freeze-id",
        default=None,
        help=(
            "可选：冻结标识；按该冻结所在验证区间查回同区间全部相关记录"
            "（不能与显式区间同时使用）"
        ),
    )
    interval_history.add_argument(
        "--out-of-sample-start",
        default=None,
        type=_parse_date,
        help=(
            "可选：验证区间起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD；"
            "须与结束日成对提供）"
        ),
    )
    interval_history.add_argument(
        "--out-of-sample-end",
        default=None,
        type=_parse_date,
        help=(
            "可选：验证区间结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD；"
            "须与开始日成对提供）"
        ),
    )
